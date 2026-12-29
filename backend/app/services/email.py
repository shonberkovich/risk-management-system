"""Core service for sending and managing the internal email system
(TODO_SPEC.md, "משימה 3": send + fan-out to recipient folders + thread
linkage + folder/read-state management). Plain functions taking a SQLAlchemy
`Session` — no FastAPI dependencies here (same service-layer convention as
`notifications.py`/`retention.py`); Task 5's router is responsible for auth
and turning `ValueError`s raised here into HTTP error responses.

Thread model recap (see `models.Email`'s docstring for the full rationale):
`Email.thread_id` is a self-referencing FK that always points at the
thread's *root* email — never at an intermediate reply. The root itself has
`thread_id = NULL`. That means resolving `EmailCreate.in_reply_to` (which
names the specific message being replied to, not necessarily the root) takes
one lookup: if the referenced email already has a `thread_id`, that's the
root; otherwise the referenced email *is* the root. This is what
`_resolve_thread_root_id` below does, and it's why replying to a reply still
lands in the same thread as replying to the root.

Rules engine hook (TODO_SPEC.md "משימה 17"): `_fan_out_recipients` below is
where a recipient's own Email_Rules are evaluated and applied, right after
that recipient's Email_Recipients row is created and before it's ever
committed — see `services/email_rules.py`'s module docstring for the full
design.

Out-of-office auto-responder hook (TODO_SPEC.md "משימה 18"): `_fan_out_recipients`
also calls `_maybe_send_auto_reply` for each TO/CC/BCC recipient, right next to
(in addition to, not instead of) the Task 17 rules-engine call above — see
`_maybe_send_auto_reply`'s own docstring for the out-of-office check, the
loop-prevention guard, and the once-per-day-per-sender rate limit.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import bleach
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import models
from app.schemas import EmailCreate, EmailScheduleCreate, EntityLinkedEmailOut
from app.services import email_rules, sse_manager, storage

# TODO_SPEC.md "משימה 10" step 2 — XSS defense for Email.body_html. A small, fixed
# subset of formatting tags (mirrors what EmailComposeModal.tsx's own
# plainTextToHtml actually emits today — <p>/<br/> — plus a few more a future rich-
# text editor is likely to add: bold/italic/underline/lists/links/quotes) and, for
# <a>, only the href attribute. Everything else — script, style, iframe, event
# handlers (onclick/onerror/...), inline style attributes, javascript:/data: hrefs —
# is stripped outright by bleach.clean(strip=True), not merely HTML-escaped. Note
# `strip=True` removes the *tag* but keeps a disallowed element's inner text as
# plain inert content (e.g. "<script>alert(1)</script>" -> "alert(1)", visible but
# non-executable) rather than deleting the text too — that's bleach's documented
# behavior and is fine here: the point is "can never execute", not "must vanish".
ALLOWED_BODY_TAGS = ["p", "br", "b", "i", "u", "strong", "em", "ul", "ol", "li", "a", "blockquote"]
ALLOWED_BODY_ATTRIBUTES = {"a": ["href"]}
ALLOWED_BODY_PROTOCOLS = ["http", "https", "mailto"]


def sanitize_body_html(html: str) -> str:
    """The one sanitization call site every write *and* read of body_html funnels
    through — see this module's docstring intro and routers/emails.py's
    `_to_email_out` for why it's applied on both sides ("never trust one layer"):
    `send_email` below sanitizes before the very first write, so newly-sent mail can
    never contain unsafe markup in the database at all; the router re-sanitizes on
    the way *out* of every read too, as defense-in-depth for the handful of rows
    Tasks 3/5/6/7/8 already wrote (seed/test fixtures) before this function existed.
    Deliberately not a one-off backfill migration script instead: those rows are
    few, this call is cheap, and re-sanitizing on every read is self-healing forever
    after — including for any future write path that might bypass send_email —
    rather than a point-in-time fix that stale code could still undo."""
    return bleach.clean(
        html,
        tags=ALLOWED_BODY_TAGS,
        attributes=ALLOWED_BODY_ATTRIBUTES,
        protocols=ALLOWED_BODY_PROTOCOLS,
        strip=True,
    )


# recipient_type used for the sender's own folder=SENT copy of an email they sent.
# EmailRecipient.recipient_type is otherwise only ever TO/CC/BCC (mirroring who the
# message was actually addressed to); there's no dedicated "sender" value in that
# set, and EmailRecipientOut's Literal only allows TO/CC/BCC. Reusing "TO" is a
# harmless fiction — it never has to be distinguished from a real TO recipient,
# because a sender's copy is identified by folder="SENT", not by recipient_type.
SENDER_COPY_RECIPIENT_TYPE = "TO"


def _resolve_thread_root_id(db: Session, in_reply_to: int) -> int:
    """`in_reply_to` is the email_id of the message being replied to (not
    necessarily the thread root — see module docstring). Returns the id of the
    thread's actual root: the referenced email's own `thread_id` if it has one
    (i.e. it was itself a reply), else the referenced email's own `email_id`
    (i.e. it was itself the root)."""
    parent = db.get(models.Email, in_reply_to)
    if parent is None:
        raise ValueError(f"in_reply_to references a nonexistent email_id: {in_reply_to}")
    return parent.thread_id if parent.thread_id is not None else parent.email_id


def _fan_out_recipients(
    db: Session, email: models.Email, to: list[int], cc: list[int], bcc: list[int], sender_id: int
) -> None:
    """Creates one Email_Recipients row per (recipient_type, user_id) plus the
    sender's own folder=SENT copy — the exact fan-out `send_email` always did
    inline, factored out (Task 13) so `process_due_scheduled_emails` can reuse
    it verbatim: a scheduled email that finally sends must end up with the
    same Email_Recipients shape as one sent immediately, not a parallel
    implementation that could drift from it.

    TODO_SPEC.md "משימה 17" step 2: right after each TO/CC/BCC recipient's own
    row is created (never for the sender's own SENT copy below — a rule is
    about *incoming* mail, not a reflection of your own outgoing message),
    that recipient's own active rules are evaluated and applied in-place
    against the same row and the same session/transaction — see
    `services/email_rules.evaluate_rules_for_recipient`'s docstring for why
    this lives in the shared fan-out helper (so both send_email and a
    scheduled send that finally fires get identical rules treatment) and for
    the performance characteristics (one query per recipient, no per-rule
    N+1).

    TODO_SPEC.md "משימה 18" step 3: right after that same rules-engine call,
    `_maybe_send_auto_reply` gets the same per-recipient look — see its own
    docstring for the out-of-office check, loop guard, and rate limit."""
    addressed: set[int] = set()
    for recipient_type, user_ids in (("TO", to), ("CC", cc), ("BCC", bcc)):
        for user_id in user_ids:
            # One mailbox copy per person. Someone listed twice (in To and CC, or twice
            # in one field) keeps the most prominent role, To > CC > BCC. Two rows would
            # list the email twice in their inbox and double-count it as unread.
            if user_id in addressed:
                continue
            addressed.add(user_id)
            recipient_row = models.EmailRecipient(
                email_id=email.email_id,
                user_id=user_id,
                recipient_type=recipient_type,
                folder="INBOX",
                is_read=False,
            )
            db.add(recipient_row)
            email_rules.evaluate_rules_for_recipient(db, user_id, email, recipient_row)
            _maybe_send_auto_reply(db, user_id, email, sender_id)

    # The sender's own copy: it's their outgoing mail, not something unread waiting
    # for them, so is_read=True and it lives in SENT rather than INBOX.
    db.add(models.EmailRecipient(
        email_id=email.email_id,
        user_id=sender_id,
        recipient_type=SENDER_COPY_RECIPIENT_TYPE,
        folder="SENT",
        is_read=True,
    ))


# ---------------------------------------------------------------------------
# Out-of-office / auto-responder (TODO_SPEC.md "משימה 18")
# ---------------------------------------------------------------------------


_DEFAULT_AUTO_REPLY_BODY = "<p>הודעה אוטומטית: הנמען נמצא מחוץ למשרד כעת.</p>"


def _auto_reply_subject(original_subject: str) -> str:
    """Prefixes `original_subject` with "Re: " for an auto-reply, without piling on
    a second "Re: Re: ..." if the original subject was already a reply (a
    case-insensitive, leading-whitespace-tolerant match — same casual-matching
    posture as email_rules._condition_matches's "contains"/"equals" comparisons)."""
    if re.match(r"^\s*re:\s*", original_subject, flags=re.IGNORECASE):
        return original_subject
    return f"Re: {original_subject}"


def _local_midnight_as_naive_utc(day: date) -> datetime:
    """00:00 server-local time on `day`, as a naive-UTC datetime (models.py convention)."""
    return datetime.combine(day, datetime.min.time()).astimezone(timezone.utc).replace(tzinfo=None)


def _has_auto_replied_today(db: Session, out_of_office_user_id: int, original_sender_id: int) -> bool:
    """TODO_SPEC.md "משימה 18" step 4's explicit rate limit: has
    `out_of_office_user_id` already sent `original_sender_id` an auto-reply today?
    Bounds the query by `Email.created_at` (naive-UTC, see models.py's `_utcnow`
    docstring) between today's start and tomorrow's start, rather than a
    DB-specific `DATE(created_at) = ...`/`CAST(... AS DATE)` function — so the exact
    same query runs unmodified against both this repo's SQLite test engine and the
    real SQL Server LocalDB (see conftest.py's module docstring on why tests run
    against SQLite at all).

    "Today" is the server's *local* calendar day — the same `date.today()` the
    auto_reply_start/end window check in `_maybe_send_auto_reply` uses — so its
    midnight-to-midnight bounds are converted to naive UTC before comparing against
    `created_at`. Comparing local-midnight bounds directly against UTC timestamps
    missed every auto-reply sent between local midnight and the UTC date change
    (00:00-03:00 in Israel), letting a second one through."""
    today = date.today()
    start_of_today = _local_midnight_as_naive_utc(today)
    start_of_tomorrow = _local_midnight_as_naive_utc(today + timedelta(days=1))
    existing = db.scalar(
        select(models.Email.email_id)
        .join(models.EmailRecipient, models.EmailRecipient.email_id == models.Email.email_id)
        .where(
            models.Email.sender_id == out_of_office_user_id,
            models.Email.status == "AUTO_REPLY",
            models.EmailRecipient.user_id == original_sender_id,
            models.Email.created_at >= start_of_today,
            models.Email.created_at < start_of_tomorrow,
        )
    )
    return existing is not None


def _maybe_send_auto_reply(db: Session, recipient_user_id: int, email: models.Email, sender_id: int) -> None:
    """TODO_SPEC.md "משימה 18" steps 3/4 — called once per TO/CC/BCC recipient from
    `_fan_out_recipients`, right next to (never for) the Task 17 rules-engine call
    (an out-of-office reply, like a rule, only ever fires for genuinely incoming
    mail — never for the sender's own SENT copy, which isn't looped over the same
    way; see `_fan_out_recipients`'s docstring). No-op unless `recipient_user_id`'s
    own `User` row has `auto_reply_enabled=True` and today's date falls within the
    inclusive `[auto_reply_start, auto_reply_end]` window — either bound missing
    means "never in range", never "always in range" (see models.User's docstring).

    Loop prevention, guard (a): refuses to generate a further auto-reply to a
    message that is *itself* an auto-reply (`email.status == "AUTO_REPLY"` — see
    models.Email's docstring). Checked first, before even loading the recipient's
    settings, so a reply chain between two out-of-office users can produce at most
    one auto-reply total, never bounce back and forth indefinitely. Also skips a
    user "replying" to their own outgoing message (`recipient_user_id == sender_id`,
    e.g. a self-addressed email) — never a useful auto-reply, even though guard (a)
    alone would already stop it from cascading further.

    Loop prevention, guard (b) / step 4's explicit rate limit: at most one
    auto-reply per (out-of-office user, original sender) pair per calendar day,
    enforced by `_has_auto_replied_today` below.

    Sends via `send_email` itself (this task's own instruction), threaded onto the
    original message via `in_reply_to` so the auto-reply lands in the same thread,
    with `status="AUTO_REPLY"` so guard (a) above recognizes it on any further hop.
    That nested `send_email` call commits the single shared `Session` as a side
    effect (see `send_email`'s docstring) — harmless here: it only ever
    flushes/commits work this same outer `send_email` / `process_due_scheduled_emails`
    call was already about to commit itself, never a partial or inconsistent state."""
    if email.status == "AUTO_REPLY":
        return
    if recipient_user_id == sender_id:
        return

    recipient = db.get(models.User, recipient_user_id)
    if recipient is None or not recipient.auto_reply_enabled:
        return
    if recipient.auto_reply_start is None or recipient.auto_reply_end is None:
        return
    today = date.today()
    if not (recipient.auto_reply_start <= today <= recipient.auto_reply_end):
        return

    if _has_auto_replied_today(db, recipient_user_id, sender_id):
        return

    reply_body = recipient.auto_reply_body if recipient.auto_reply_body else _DEFAULT_AUTO_REPLY_BODY
    reply_in = EmailCreate(
        to=[sender_id],
        subject=_auto_reply_subject(email.subject),
        body_html=reply_body,
        in_reply_to=email.email_id,
    )
    send_email(db, recipient_user_id, reply_in, status="AUTO_REPLY")


def _broadcast_new_email_event(email: models.Email, recipient_ids: set[int]) -> None:
    """Real-time nudge (TODO_SPEC.md "משימה 4"): push a `new_email` event to every
    addressed recipient's open SSE connection(s), if any — see
    sse_manager.ConnectionManager's docstring for why this is a safe no-op for a
    recipient with no tab currently open. Deliberately excludes the sender (their
    own SENT copy isn't "new mail" for them) and keeps the payload minimal — just
    enough for the frontend to show a toast and invalidate its mailbox query,
    not the full email body. `thread_id` falls back to the email's own id so the
    frontend always has a thread to navigate to, matching how a fresh root has
    `thread_id = NULL` on the model (see models.Email's docstring). Shared by
    `send_email` and `process_due_scheduled_emails` (Task 13) so a scheduled
    email that finally sends triggers the exact same live nudge an
    immediately-sent one does."""
    event = {
        "type": "new_email",
        "email_id": email.email_id,
        "thread_id": email.thread_id if email.thread_id is not None else email.email_id,
        "subject": email.subject,
        "sender_id": email.sender_id,
        "created_at": email.created_at.isoformat(),
    }
    for user_id in recipient_ids:
        sse_manager.broadcast(user_id, event)


def send_email(
    db: Session, sender_id: int, email_in: EmailCreate, status: str = "SENT", is_system_email: bool = False
) -> models.Email:
    """Creates the Email row, resolves thread linkage, and fans the message out
    to every recipient's INBOX plus the sender's own SENT copy. Commits and
    returns the persisted, refreshed Email.

    `status` defaults to "SENT" for every normal caller (routers/emails.py's
    POST /api/emails never passes it). TODO_SPEC.md "משימה 18" step 3's
    `_maybe_send_auto_reply` is the one caller that passes `status="AUTO_REPLY"` —
    see models.Email's docstring for what that value means and models.py's own
    "status is a plain free-text column" convention (schemas.py's status comment)
    for why adding it needed no new column or schema change.

    `is_system_email` (TODO_SPEC.md "משימה 20" step 2/3) defaults False for every
    normal caller. `services/notifications.py`'s dispatch->internal-email bridge
    is the one caller that passes `is_system_email=True`, when it turns an already
    routed/"sent" (simulated) notification into a real internal Email for an
    internal recipient — see that module's docstring and models.Email.
    is_system_email's docstring. Deliberately routed through this exact function
    (not a parallel write path) so a system-generated email gets the exact same
    fan-out/EmailRecipient/RBAC treatment as any other email — see this module's
    docstring and `_fan_out_recipients`."""
    thread_id = (
        _resolve_thread_root_id(db, email_in.in_reply_to)
        if email_in.in_reply_to is not None
        else None
    )

    email = models.Email(
        sender_id=sender_id,
        subject=email_in.subject,
        body_html=sanitize_body_html(email_in.body_html),
        thread_id=thread_id,
        status=status,
        read_receipt_requested=email_in.read_receipt_requested,
        is_system_email=is_system_email,
    )
    db.add(email)
    db.flush()  # assigns email.email_id so the recipient rows below can reference it

    _fan_out_recipients(db, email, email_in.to, email_in.cc, email_in.bcc, sender_id)

    db.commit()
    db.refresh(email)

    # Contextual auto-linking (TODO_SPEC.md "משימה 11" step 5, optional) — best
    # effort, never blocks the send itself (see autodetect_entity_links's
    # docstring for why a failed/no-match scan is silent, not an error).
    autodetect_entity_links(db, email)

    recipient_ids = {*email_in.to, *email_in.cc, *email_in.bcc}
    _broadcast_new_email_event(email, recipient_ids)

    return email


# ---------------------------------------------------------------------------
# Scheduled send (TODO_SPEC.md "משימה 13", server-side half)
# ---------------------------------------------------------------------------


def _to_naive_utc(dt: datetime) -> datetime:
    """Normalizes a possibly tz-aware `datetime` to this repo's naive-always-UTC
    storage convention (see models.py's `_utcnow` docstring). A tz-naive input
    is trusted to already be UTC (schemas.EmailScheduleCreate's own validator
    treats a naive `scheduled_for` as UTC when checking "is this in the
    future" too, so this stays consistent with what was actually validated)."""
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo is not None else dt


def serialize_scheduled_recipients(to: list[int], cc: list[int], bcc: list[int]) -> str:
    """JSON-encodes the intended to/cc/bcc user_id lists for `Email.
    scheduled_recipients` — see models.Email's docstring for why this is a
    JSON text column rather than Email_Recipients rows until the message
    actually sends."""
    return json.dumps({"to": to, "cc": cc, "bcc": bcc})


def deserialize_scheduled_recipients(raw: str | None) -> dict[str, list[int]]:
    """Inverse of `serialize_scheduled_recipients`. `raw=None`/empty decodes to
    all-empty lists rather than raising — defensive for any row that
    somehow predates this column (there shouldn't be any, since it's only
    ever set by `schedule_email`, but a missing/malformed value degrading to
    "no recipients" is safer than a 500 here)."""
    if not raw:
        return {"to": [], "cc": [], "bcc": []}
    data = json.loads(raw)
    return {"to": data.get("to", []), "cc": data.get("cc", []), "bcc": data.get("bcc", [])}


def schedule_email(db: Session, sender_id: int, email_in: EmailScheduleCreate) -> models.Email:
    """TODO_SPEC.md task 13 step 3 (POST /api/emails/schedule). Creates the
    Email row immediately, with `status="SCHEDULED"`, so it shows up in the
    sender's own "scheduled" list (GET /api/emails/scheduled) right away and
    can be cancelled — but deliberately does *not* create any
    Email_Recipients rows yet: a not-yet-sent scheduled email must be
    invisible to its recipients until it actually sends (this task's own
    spec wording), and a recipient's mailbox view is entirely driven by
    their own Email_Recipients row for a given email_id (see
    EmailRecipient's/Email's docstrings). The intended to/cc/bcc are instead
    JSON-serialized into `scheduled_recipients`; `process_due_scheduled_emails`
    is what turns them into real Email_Recipients rows once `scheduled_for`
    arrives. This design needs no new table, no change to Email_Recipients'
    folder CHECK constraint, and no special-casing in
    `list_emails_for_user`/the inbox query at all — the row simply doesn't
    exist yet from any recipient's point of view."""
    thread_id = (
        _resolve_thread_root_id(db, email_in.in_reply_to)
        if email_in.in_reply_to is not None
        else None
    )

    email = models.Email(
        sender_id=sender_id,
        subject=email_in.subject,
        body_html=sanitize_body_html(email_in.body_html),
        thread_id=thread_id,
        status="SCHEDULED",
        scheduled_for=_to_naive_utc(email_in.scheduled_for),
        scheduled_recipients=serialize_scheduled_recipients(email_in.to, email_in.cc, email_in.bcc),
    )
    db.add(email)
    db.commit()
    db.refresh(email)
    return email


def list_scheduled_emails_for_user(db: Session, user_id: int) -> list[models.Email]:
    """Every still-pending scheduled email `user_id` themselves sent (Task 13
    step 6's "somewhere the user can see/manage their scheduled-but-not-yet-
    sent emails") — scoped to `sender_id`, not Email_Recipients, since a
    scheduled email has no Email_Recipients rows at all yet (see
    schedule_email's docstring)."""
    return list(db.scalars(
        select(models.Email)
        .where(models.Email.sender_id == user_id, models.Email.status == "SCHEDULED")
        .order_by(models.Email.scheduled_for)
    ).all())


def cancel_scheduled_email(db: Session, email_id: int, user_id: int) -> None:
    """TODO_SPEC.md task 13 step 5 (DELETE /api/emails/cancel-schedule/{id}).
    Deletes the Email row outright rather than moving it to some DRAFT-like
    state — this codebase has no drafts feature at all today (see models.
    Email's docstring: status is only ever SENT/SCHEDULED), so inventing a
    whole draft status and UI just for this one cancel path would be a
    bigger, less honest change than deleting an unsent message that was
    never delivered to anyone (no Email_Recipients rows exist for it yet —
    see schedule_email — so there's nothing else to clean up; any staged
    Email_Attachments rows cascade-delete with it, same
    ondelete="CASCADE" as every other Email child table).

    Raises ValueError for the router to translate into the right HTTP status:
      - "not found" — no such email, or the caller isn't its sender (404,
        same not-yours-vs-doesn't-exist non-disclosure convention as
        routers/emails.py's `_require_recipient_row`)
      - "not cancellable" — the email isn't SCHEDULED anymore, or its
        scheduled_for has already passed (the poller may already be about to
        process it, or already has) (409)."""
    email = db.get(models.Email, email_id)
    if email is None or email.sender_id != user_id:
        raise ValueError("not found")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if email.status != "SCHEDULED" or email.scheduled_for is None or email.scheduled_for <= now:
        raise ValueError("not cancellable")
    db.delete(email)
    db.commit()


def process_due_scheduled_emails(db: Session, now: datetime | None = None) -> list[models.Email]:
    """TODO_SPEC.md task 13 step 4 — the actual "flip a due SCHEDULED email to
    sent" logic. Deliberately a plain, synchronous function taking a Session
    (no asyncio, no sleep/poll loop in here at all) so a test can call it
    directly against an in-memory DB and assert on the result without any
    real wall-clock wait — `services/scheduler.py` is the thin
    asyncio-sleep-and-call-this-in-a-loop wrapper actually used in
    production; this function is the only place the "is it due, and what
    happens when it is" logic lives, so testing it here also covers the
    production path exactly.

    `now` defaults to the real current UTC time; tests pass a fixed value
    instead so "is this email due" is deterministic. For every Email row
    still `status == "SCHEDULED"` whose `scheduled_for` is at or before
    `now`: parses `scheduled_recipients`, fans the recipients out via the
    same `_fan_out_recipients` helper `send_email` uses (so a scheduled email
    that finally sends is indistinguishable, Email_Recipients-shape-wise,
    from one sent immediately), flips `status` to `SENT`, runs the same
    autodetect_entity_links + SSE new_email broadcast a normal send does, and
    commits. Processes one row at a time (not one big transaction) so a
    problem with a single due email can't block every other due email in the
    same poll tick."""
    if now is None:
        now = datetime.now(timezone.utc).replace(tzinfo=None)

    due = db.scalars(
        select(models.Email).where(
            models.Email.status == "SCHEDULED",
            models.Email.scheduled_for.is_not(None),
            models.Email.scheduled_for <= now,
        )
    ).all()

    processed: list[models.Email] = []
    for email in due:
        recipients = deserialize_scheduled_recipients(email.scheduled_recipients)
        _fan_out_recipients(db, email, recipients["to"], recipients["cc"], recipients["bcc"], email.sender_id)
        email.status = "SENT"
        db.add(email)
        db.commit()
        db.refresh(email)

        autodetect_entity_links(db, email)

        recipient_ids = {*recipients["to"], *recipients["cc"], *recipients["bcc"]}
        _broadcast_new_email_event(email, recipient_ids)

        processed.append(email)

    return processed


def add_attachments(
    db: Session, email: models.Email, files: list[tuple[str, bytes]]
) -> list[models.EmailAttachment]:
    """Persists each (filename, file_bytes) pair via storage.upload_file under
    entity_type="EMAIL" (-> media_storage/emails/<email_id>/<prefix>_<filename>, TODO_SPEC.md
    "משימה 6" step 1) and creates the matching EmailAttachment row. Deliberately a
    separate call from send_email rather than folded into it: routers/emails.py's
    POST /api/emails/{id}/attachments is a second step against an *already-created*
    email (the email needs its own id first — see that router's module docstring)
    rather than something bundled into the original multipart-free POST /api/emails
    JSON body. storage.py stays the only thing that actually touches disk; this is
    just the DB-row bookkeeping around it, same division of labor send_email keeps
    with EmailRecipient rows."""
    attachments = []
    for filename, file_bytes in files:
        upload_result = storage.upload_file(file_bytes, filename, "EMAIL", email.email_id, db)
        attachment = models.EmailAttachment(
            email_id=email.email_id,
            file_path=upload_result.storage_key,
            file_name=storage.safe_filename(filename),
            file_size=upload_result.size_bytes,
            content_type=upload_result.content_type,
        )
        db.add(attachment)
        attachments.append(attachment)

    db.commit()
    for attachment in attachments:
        db.refresh(attachment)
    return attachments


def get_thread(db: Session, thread_root_id: int) -> list[models.Email]:
    """All messages belonging to the thread rooted at `thread_root_id` (the root
    itself plus every reply whose thread_id points at it), oldest first. Matches
    the flat query documented on `models.Email`: no parent-chain walk needed
    since every reply's thread_id already points straight at the root."""
    return list(db.scalars(
        select(models.Email)
        .where((models.Email.email_id == thread_root_id) | (models.Email.thread_id == thread_root_id))
        .order_by(models.Email.created_at, models.Email.email_id)
    ).all())


def _get_recipient_row(db: Session, email_id: int, user_id: int) -> models.EmailRecipient:
    """Looks up the Email_Recipients row for (email_id, user_id) — the natural key
    a router acting "on behalf of the current user" identifies a mailbox copy by,
    rather than the surrogate EmailRecipient.id (which callers outside this module
    never need to know). Raises ValueError if the user has no copy of that email
    (e.g. it wasn't addressed to them), so Task 5's router can turn that into a
    404/403 as appropriate."""
    row = db.scalars(
        select(models.EmailRecipient).where(
            models.EmailRecipient.email_id == email_id,
            models.EmailRecipient.user_id == user_id,
        )
    ).first()
    if row is None:
        raise ValueError(f"No Email_Recipients row for email_id={email_id}, user_id={user_id}")
    return row


def move_to_folder(db: Session, email_id: int, user_id: int, folder: str) -> models.EmailRecipient:
    """Moves `user_id`'s copy of `email_id` to `folder` (INBOX/ARCHIVE/TRASH/SPAM/
    SENT — see schemas.EmailFolder)."""
    row = _get_recipient_row(db, email_id, user_id)
    row.folder = folder
    db.commit()
    db.refresh(row)
    return row


def archive_email(db: Session, email_id: int, user_id: int) -> models.EmailRecipient:
    """Thin wrapper: move_to_folder(..., folder="ARCHIVE")."""
    return move_to_folder(db, email_id, user_id, "ARCHIVE")


def trash_email(db: Session, email_id: int, user_id: int) -> models.EmailRecipient:
    """Thin wrapper: move_to_folder(..., folder="TRASH")."""
    return move_to_folder(db, email_id, user_id, "TRASH")


def mark_as_read(db: Session, email_id: int, user_id: int, is_read: bool) -> models.EmailRecipient:
    """Sets `user_id`'s copy of `email_id` read/unread. `is_read` is required
    (not just "mark read") — mirrors schemas.MarkAsRead, which supports marking a
    message unread again too.

    TODO_SPEC.md "משימה 19" step 1: `read_at` is stamped the *first* time this
    row transitions to `is_read=True` — `row.read_at is None` is exactly that
    "never read before" condition, since it starts NULL and is never reset once
    set. Toggling back to unread (`is_read=False`) intentionally leaves
    `read_at` untouched: a read receipt records the first open, matching real
    email clients — the sender should still know it *was* opened at that
    original time even if the recipient later marks it unread again."""
    row = _get_recipient_row(db, email_id, user_id)
    row.is_read = is_read
    if is_read and row.read_at is None:
        row.read_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    db.refresh(row)
    return row


def get_tracking(db: Session, email_id: int, sender_id: int) -> list[models.EmailRecipient]:
    """TODO_SPEC.md "משימה 19" step 3 — per-recipient read status for a message
    `sender_id` sent: who has read it and when, who hasn't yet. Sender-only by
    construction (raises the same bare `ValueError` every other sender-scoped
    service function in this module raises — e.g. `cancel_scheduled_email` —
    for the router to turn into a 404, same non-disclosure convention as
    `_get_recipient_row`/module docstring: "not yours or doesn't exist" must
    look identical to a caller outside the email's mailbox).

    Excludes the sender's own folder="SENT" copy — that row is always
    is_read=True/read_at=None (see `_fan_out_recipients`) and isn't a
    "recipient" for tracking purposes; showing it in the breakdown would just
    be noise (the sender obviously "read" their own outgoing message).
    Filtered on `folder != "SENT"` rather than `user_id != sender_id`: a
    sender who addressed themselves as a real TO/CC/BCC recipient gets a
    second, genuine folder="INBOX" row for that (see `SENDER_COPY_RECIPIENT_TYPE`'s
    docstring — recipient_type alone can't tell the two rows apart, since the
    auto-generated SENT copy reuses "TO"), and that row *should* still show up
    here. Returns every real TO/CC/BCC recipient's row regardless of
    `read_at`, sender's call on how to render "not yet opened" (a NULL
    read_at) vs. "opened at <read_at>"."""
    email = db.get(models.Email, email_id)
    if email is None or email.sender_id != sender_id:
        raise ValueError("not found")
    return [r for r in email.recipients if r.folder != "SENT"]


def list_emails_for_user(
    db: Session,
    user_id: int,
    folder: str,
    skip: int = 0,
    limit: int = 50,
    q: str | None = None,
    label_id: int | None = None,
) -> list[models.EmailRecipient]:
    """Folder-scoped, paginated listing of `user_id`'s mailbox copies (newest
    email first) — owns the query GET /api/emails (Task 5) needs, so the router
    doesn't have to duplicate it.

    `q` (TODO_SPEC.md "משימה 10" step 4) is an optional free-text filter over
    subject, body_html, and the sender's full_name — a plain `LIKE '%q%'` on each
    column, OR'd together, same shape as the only other free-text search already in
    this codebase (routers/incidents.py's `Incident.description.like(...)`); this
    repo has no full-text-search extension configured, so a fancier ranked/indexed
    search is out of scope here. Matches against the *stored* body_html (i.e.
    against post-sanitization markup, tags included) — acceptable for a simple demo
    search box; a reader wanting to search rendered text only would need to strip
    tags first, which isn't worth the extra complexity for this task.

    `label_id` (TODO_SPEC.md "משימה 16" step 5) narrows the same already
    folder/user-scoped query further, exactly like `q` does — it composes with
    `folder` and `q`, never replaces them (the router's own docstring/tests spell
    out "show me INBOX emails tagged urgent" as the motivating example). Every
    row in this table is one specific message's mailbox copy, but Email_Labels
    always keys off a *thread's root* email_id (see models.EmailLabel's
    docstring) — so matching requires resolving each row's own message to its
    thread root first (`COALESCE(Email.thread_id, Email.email_id)`) before
    joining Email_Labels on it, rather than comparing Email_Labels.email_id
    against Email.email_id directly (which would silently miss every reply in
    a tagged thread). The router validates `label_id` actually belongs to
    `user_id` before calling this (labels are private per Task 16 step 1), so
    no such check is repeated here."""
    query = (
        select(models.EmailRecipient)
        .join(models.Email, models.EmailRecipient.email_id == models.Email.email_id)
        .join(models.User, models.Email.sender_id == models.User.user_id)
        .where(
            models.EmailRecipient.user_id == user_id,
            models.EmailRecipient.folder == folder,
        )
    )
    if q:
        like = f"%{q}%"
        query = query.where(
            models.Email.subject.like(like)
            | models.Email.body_html.like(like)
            | models.User.full_name.like(like)
        )
    if label_id is not None:
        thread_root_expr = func.coalesce(models.Email.thread_id, models.Email.email_id)
        query = query.join(
            models.EmailLabel,
            models.EmailLabel.email_id == thread_root_expr,
        ).where(models.EmailLabel.label_id == label_id)
    return list(db.scalars(
        query
        .order_by(models.Email.created_at.desc(), models.Email.email_id.desc())
        .offset(skip)
        .limit(limit)
    ).all())


# ---------------------------------------------------------------------------
# Contextual entity linking (TODO_SPEC.md "משימה 11")
# ---------------------------------------------------------------------------


def link_email_to_entity(
    db: Session,
    thread_root_id: int,
    entity_type: str,
    entity_id: int,
    linked_by: int,
    auto_linked: bool = False,
) -> models.EntityEmail:
    """Creates (or, if the same thread is already linked to the same entity,
    returns the existing row for) an Entity_Emails link. `thread_root_id`
    must already be resolved to the thread's root email_id by the caller
    (see models.EntityEmail's docstring for why every link is keyed on the
    root, never an individual reply's id) — this function does not itself
    walk thread_id, so the two call sites (routers/emails.py's manual link
    endpoint, and autodetect_entity_links below) each resolve it exactly
    once rather than this function silently re-deriving it twice.

    Idempotent by design against the model's (email_id, entity_type,
    entity_id) uniqueness constraint: re-linking an already-linked
    (thread, entity) pair returns the existing row instead of raising or
    inserting a duplicate — both a user re-clicking "link" and
    autodetect_entity_links re-scanning a later reply in an
    already-linked thread should be harmless no-ops."""
    existing = db.scalar(
        select(models.EntityEmail).where(
            models.EntityEmail.email_id == thread_root_id,
            models.EntityEmail.entity_type == entity_type,
            models.EntityEmail.entity_id == entity_id,
        )
    )
    if existing is not None:
        return existing

    link = models.EntityEmail(
        email_id=thread_root_id,
        entity_type=entity_type,
        entity_id=entity_id,
        linked_by=linked_by,
        auto_linked=auto_linked,
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    return link


def list_linked_threads_for_entity(
    db: Session, entity_type: str, entity_id: int, viewer_id: int
) -> list[models.EntityEmail]:
    """Every Entity_Emails link for (entity_type, entity_id) whose thread the
    *current viewer* actually has mailbox access to — reuses the same
    Email_Recipients-row-per-(email, user) scoping every other emails.py
    endpoint relies on (see routers/emails.py's module docstring), so
    linking a thread to an entity is never itself a way to read mail the
    viewer wasn't addressed on. "Has access" means an Email_Recipients row
    for *any* message in the thread (root or any reply) — a viewer who was
    only CC'd on a later reply, not the original root message, still counts
    as a thread participant, same as GET /api/emails/{id}'s own
    per-viewer thread-membership filter.

    The extra query-per-link below (get_thread, then an access check) is
    O(number of links on this entity) — fine at this demo's scale (a
    handful of links per entity, a handful of messages per thread); a
    single joined query would be the next optimization if that stopped
    being true."""
    links = db.scalars(
        select(models.EntityEmail)
        .where(models.EntityEmail.entity_type == entity_type, models.EntityEmail.entity_id == entity_id)
        .order_by(models.EntityEmail.linked_at.desc())
    ).all()

    visible: list[models.EntityEmail] = []
    for link in links:
        thread_email_ids = [m.email_id for m in get_thread(db, link.email_id)]
        has_access = db.scalar(
            select(models.EmailRecipient.id).where(
                models.EmailRecipient.user_id == viewer_id,
                models.EmailRecipient.email_id.in_(thread_email_ids),
            )
        )
        if has_access is not None:
            visible.append(link)
    return visible


def to_entity_linked_email_out(link: models.EntityEmail) -> EntityLinkedEmailOut:
    """Builds the EntityLinkedEmailOut the entity-scoped GET endpoints return
    (routers/incidents.py, routers/claims.py, routers/properties.py) from an
    EntityEmail row — shared here rather than duplicated in all three
    routers, same "one conversion helper" convention as _to_email_out in
    routers/emails.py."""
    return EntityLinkedEmailOut(
        email_id=link.email.email_id,
        subject=link.email.subject,
        created_at=link.email.created_at,
        sender=link.email.sender,
        linked_by=link.linked_by_user,
        linked_at=link.linked_at,
        auto_linked=link.auto_linked,
    )


# Entity code formats actually used in this repo (TODO_SPEC.md "משימה 11" step
# 5's own example is "INC-2026-001"-shaped):
#   - Incidents.incident_code: "INC-{year}-{seq:03d}"  (routers/incidents.py:_next_incident_code)
#   - Claims.claim_number:     "CLM-{year}-{seq:03d}"  (routers/claims.py:_next_claim_number;
#     seed.py's demo rows use 2-digit sequences like "CLM-2025-01" — \d+ matches either)
#   - Properties.property_code: "PRP-{seq:03d}"        (seed.py, no year segment)
# All three are simple, fixed, unambiguous prefixes, so one plain regex per
# shape reliably finds candidate tokens in free-text subjects without false
# positives against ordinary Hebrew/English subject lines.
_INCIDENT_OR_CLAIM_CODE_RE = re.compile(r"\b(?:INC|CLM)-\d{4}-\d+\b")
_PROPERTY_CODE_RE = re.compile(r"\bPRP-\d+\b")


def autodetect_entity_links(db: Session, email: models.Email) -> list[models.EntityEmail]:
    """TODO_SPEC.md "משימה 11" step 5 (optional): if `email.subject` contains
    an entity-code-shaped token matching this repo's actual code formats
    (see the regexes above), auto-creates an Entity_Emails link
    (auto_linked=True) to the matching entity, credited to the email's own
    sender. Plain regex against a fixed, unambiguous format — not a fuzzy
    match: a token that doesn't resolve to an existing row (typo, made-up
    code, or a code for an entity that doesn't exist) is silently skipped
    rather than erroring, since this is a best-effort convenience on top of
    the manual link endpoint (step 2/3), never a replacement for it and
    never allowed to block the send it's attached to.

    Called from send_email for every newly sent message. Safe to call again
    for the same email (link_email_to_entity is idempotent), so a future
    caller (e.g. re-scanning after an edit, if that's ever added) wouldn't
    create duplicate links either."""
    created: list[models.EntityEmail] = []
    root_id = email.thread_id if email.thread_id is not None else email.email_id

    for code in _INCIDENT_OR_CLAIM_CODE_RE.findall(email.subject):
        if code.startswith("INC-"):
            entity_type, model, field = "INCIDENT", models.Incident, "incident_code"
        else:
            entity_type, model, field = "CLAIM", models.Claim, "claim_number"

        entity = db.scalar(select(model).where(getattr(model, field) == code))
        if entity is None:
            continue
        entity_id = entity.incident_id if entity_type == "INCIDENT" else entity.claim_id
        created.append(link_email_to_entity(db, root_id, entity_type, entity_id, linked_by=email.sender_id, auto_linked=True))

    for code in _PROPERTY_CODE_RE.findall(email.subject):
        prop = db.scalar(select(models.Property).where(models.Property.property_code == code))
        if prop is None:
            continue
        created.append(
            link_email_to_entity(db, root_id, "PROPERTY", prop.property_id, linked_by=email.sender_id, auto_linked=True)
        )

    return created


# ---------------------------------------------------------------------------
# Custom Folders / Labels (TODO_SPEC.md "משימה 16")
# ---------------------------------------------------------------------------


def create_label(db: Session, user_id: int, name: str, color: str) -> models.Label:
    """POST /api/folders (Task 16 steps 1/3) — creates a new label owned by
    `user_id`. No uniqueness constraint on (user_id, name): the spec doesn't ask
    for one, and two differently-colored labels with the same name is a harmless
    user choice, not a data-integrity problem."""
    label = models.Label(user_id=user_id, name=name, color=color)
    db.add(label)
    db.commit()
    db.refresh(label)
    return label


def list_labels_for_user(db: Session, user_id: int) -> list[models.Label]:
    """GET /api/folders (Task 16 step 1) — only `user_id`'s own labels; see
    models.Label's docstring for why this is per-user, never global."""
    return list(db.scalars(
        select(models.Label).where(models.Label.user_id == user_id).order_by(models.Label.name)
    ).all())


def delete_label(db: Session, label_id: int, user_id: int) -> None:
    """DELETE /api/folders/{id} (Task 16 step 1). Raises ValueError for the
    router to translate into a 404 — same not-yours-vs-doesn't-exist
    non-disclosure convention as `cancel_scheduled_email`/
    `_require_recipient_row`. Any Email_Labels rows tagging this label cascade-
    delete with it (ondelete="CASCADE" on EmailLabel.label_id)."""
    label = db.get(models.Label, label_id)
    if label is None or label.user_id != user_id:
        raise ValueError("not found")
    db.delete(label)
    db.commit()


def add_label_to_email(db: Session, thread_root_id: int, label_id: int) -> models.EmailLabel:
    """Creates (or, if the same thread already carries the same label, returns
    the existing row for — idempotent against the model's (email_id, label_id)
    uniqueness constraint, same pattern as `link_email_to_entity`) an
    Email_Labels row. `thread_root_id` must already be resolved to the thread's
    root email_id by the caller (see models.EmailLabel's docstring for why —
    same division of responsibility `link_email_to_entity` uses for
    Entity_Emails)."""
    existing = db.scalar(
        select(models.EmailLabel).where(
            models.EmailLabel.email_id == thread_root_id,
            models.EmailLabel.label_id == label_id,
        )
    )
    if existing is not None:
        return existing

    link = models.EmailLabel(email_id=thread_root_id, label_id=label_id)
    db.add(link)
    db.commit()
    db.refresh(link)
    return link


def remove_label_from_email(db: Session, thread_root_id: int, label_id: int) -> None:
    """DELETE /api/emails/{id}/tags/{label_id} (Task 16 step 4). A no-op (not an
    error) if the thread wasn't tagged with this label to begin with — removing
    an already-absent tag is a harmless idempotent request, same posture as
    every other detach-style operation in this module."""
    link = db.scalar(
        select(models.EmailLabel).where(
            models.EmailLabel.email_id == thread_root_id,
            models.EmailLabel.label_id == label_id,
        )
    )
    if link is not None:
        db.delete(link)
        db.commit()


def get_labels_for_email(db: Session, thread_root_id: int) -> list[models.Label]:
    """Every Label tagged on the thread rooted at `thread_root_id` — used by
    routers/emails.py to populate EmailOut.labels/EmailListItemOut.labels. One
    query per email/list-row is O(number of messages shown) — fine at this
    demo's scale, same admitted trade-off as `list_linked_threads_for_entity`
    above; a single joined query would be the next optimization if that
    stopped being true."""
    return list(db.scalars(
        select(models.Label)
        .join(models.EmailLabel, models.EmailLabel.label_id == models.Label.id)
        .where(models.EmailLabel.email_id == thread_root_id)
        .order_by(models.Label.name)
    ).all())
