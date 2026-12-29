"""Cross-channel alert notification engine: who should be told about an alert, over
which channel, and what became of each notification. No LLM calls.

Alerts are either threshold-crossing ones (kpi.calculate_alerts), sent manually via
POST /api/notifications/dispatch, or a single CRITICAL-incident alert
(build_critical_incident_alert), sent automatically when such an incident is reported.

Channels:
- EMAIL is really delivered, but only inside the app: each notification becomes an
  internal message in a real user's Emails inbox (services/email.send_email), sent by
  a fixed "system" user that can never log in. Nothing goes to outside addresses.
- SMS/PUSH are simulated (logged only): there is no provider account in this demo.

EMAIL routing resolves each Notification_Recipients row to people: the active user
whose Users.email equals the row's email or, when there is none (e.g. a generic
"risk.manager@..." address), every active user holding the row's role. Each person
gets one email per alert however many rows resolve to them.

`delivery` says where a notification can go, `status` what happened when it was sent:
    inbox       -> "delivered", or "failed" if creating the internal email failed
    unreachable -> "undeliverable" (an EMAIL recipient that resolves to nobody)
    simulated   -> "simulated"
Every sent record is also written to Notification_Log. A manual dispatch skips
notifications already delivered/simulated within RESEND_WINDOW unless forced.
"""
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models
from app.schemas import EmailCreate
from app.services import email as email_service
from app.services.kpi import calculate_alerts

logger = logging.getLogger("rmis.notifications")

# The fixed sender of every system-generated internal email. Matched by email against Users (not by a
# hardcoded id), so it's found whether it came from app/seed.py's demo data or was
# lazily created by `_get_or_create_system_user` below on a DB that was never
# reseeded after this feature landed (mirrors `_load_recipients`'s own
# DEFAULT_RECIPIENTS fallback posture: never assume a fresh/test DB was seeded).
SYSTEM_USER_EMAIL = "system@rmis.local"
SYSTEM_USER_NAME = "מערכת RMIS"
# Not a schemas.UserRole (nobody can be assigned it or log in as it) — it only marks
# this one sender row. Allowed by the Users.role CHECK constraint (sql/schema.sql),
# and filtered out of the user listings in routers/users.py.
SYSTEM_USER_ROLE = "SYSTEM"

SEVERITY_RANK = {"critical": 0, "warning": 1}
CHANNELS = ("EMAIL", "SMS", "PUSH")

# How long an already-sent alert is not sent again to the same target.
RESEND_WINDOW = timedelta(hours=24)
# Log statuses that count as "already sent"; failed/undeliverable ones are retried.
SENT_STATUSES = ("delivered", "simulated")


@dataclass
class Recipient:
    """A notification target. Backed by the Notification_Recipients table
    (models.NotificationRecipient) since TODO_SPEC.md §1 — this dataclass is the
    in-memory shape build_notifications routes against, kept separate from the ORM
    model so the routing logic below doesn't care whether a Recipient came from the
    DB or (as a fallback, see _load_recipients) DEFAULT_RECIPIENTS."""
    role: str
    display_name: str
    email: str
    phone: str
    channels: tuple[str, ...]  # subset of CHANNELS this recipient can be reached on
    min_severity: str = "warning"  # lowest alert severity this recipient wants to hear about


# Fallback routing, used only if Notification_Recipients has no active rows (e.g. a
# fresh DB before seeding, or a unit test that doesn't seed one). Mirrors what used to
# be the only routing config before it moved to the DB: the risk manager is
# operationally closest to the data and wants every alert on the widest set of
# channels; the CFO only cares about alerts with real balance-sheet consequences, so
# is only paged on "critical" and only by the faster/more interruptive channels
# (EMAIL + SMS, no push app assumed for a CFO).
DEFAULT_RECIPIENTS: list[Recipient] = [
    Recipient(
        role="RISK_MANAGER",
        display_name="מנהל הסיכונים",
        email="risk.manager@example-rmis.local",
        phone="+972-50-000-0001",
        channels=("EMAIL", "PUSH"),
        min_severity="warning",
    ),
    Recipient(
        role="CFO",
        display_name="סמנכ\"ל הכספים (CFO)",
        email="cfo@example-rmis.local",
        phone="+972-50-000-0002",
        channels=("EMAIL", "SMS"),
        min_severity="critical",
    ),
]


def _load_recipients(db: Session) -> list[Recipient]:
    """Active rows from Notification_Recipients, converted to Recipient dataclasses
    (channels parsed from the stored "EMAIL,PUSH"-style comma-separated string).
    Falls back to DEFAULT_RECIPIENTS if the table has no active rows, so an unseeded
    DB (or a test using an in-memory one) still routes alerts somewhere sensible."""
    rows = db.scalars(
        select(models.NotificationRecipient).where(models.NotificationRecipient.is_active == True)  # noqa: E712
    ).all()
    if not rows:
        return DEFAULT_RECIPIENTS
    return [
        Recipient(
            role=row.role,
            display_name=row.display_name,
            email=row.email,
            phone=row.phone,
            channels=tuple(c.strip() for c in row.channels.split(",") if c.strip()),
            min_severity=row.min_severity,
        )
        for row in rows
    ]


def _load_active_users(db: Session) -> Sequence[models.User]:
    """Everyone an EMAIL notification can reach (the system sender is not a person)."""
    return db.scalars(
        select(models.User)
        .where(models.User.is_active == True, models.User.role != SYSTEM_USER_ROLE)  # noqa: E712
        .order_by(models.User.user_id)
    ).all()


def _resolve_users(recipient: Recipient, users: Sequence[models.User]) -> list[models.User]:
    """The user with the recipient's email, else every user with its role. Compared
    case-insensitively: older recipient rows hold lowercase roles."""
    email = recipient.email.strip().lower()
    by_email = [u for u in users if u.email.lower() == email]
    return by_email or [u for u in users if u.role.upper() == recipient.role.upper()]


def _route_alerts(
    alerts: list[dict], recipients: list[Recipient], users: Sequence[models.User] = ()
) -> list[dict]:
    """Fans alerts out to every recipient subscribed at that severity: one record per
    resolved user for EMAIL, one per recipient for SMS/PUSH. Not yet sent, just routed.
    `users` are the candidates for EMAIL resolution (see _load_active_users)."""
    resolved = [(r, _resolve_users(r, users) if "EMAIL" in r.channels else []) for r in recipients]

    notifications: list[dict] = []
    for alert in alerts:
        emailed: set[int] = set()  # users already getting this alert by EMAIL
        for recipient, people in resolved:
            if SEVERITY_RANK[alert["severity"]] > SEVERITY_RANK[recipient.min_severity]:
                continue  # alert too low-severity for this recipient's subscription
            for channel in recipient.channels:
                # (name, contact, user_id, delivery) of everyone this channel leads to
                if channel != "EMAIL":
                    targets = [(recipient.display_name, recipient.phone, None, "simulated")]
                elif people:
                    targets = [(u.full_name, u.email, u.user_id, "inbox") for u in people if u.user_id not in emailed]
                    emailed.update(u.user_id for u in people)
                else:
                    targets = [(recipient.display_name, recipient.email, None, "unreachable")]
                for name, contact, user_id, delivery in targets:
                    notifications.append({
                        "recipient_role": recipient.role.upper(),
                        "recipient_name": name,
                        "channel": channel,
                        "contact": contact,
                        "user_id": user_id,
                        "delivery": delivery,
                        "last_sent_at": None,
                        "alert_type": alert["alert_type"],
                        "severity": alert["severity"],
                        "title": alert["title"],
                        "message": alert["message"],
                        "property_ids": alert["property_ids"],
                        "value": alert["value"],
                        "threshold": alert["threshold"],
                    })

    notifications.sort(key=lambda n: SEVERITY_RANK[n["severity"]])
    return notifications


def _send_key(alert_type, property_ids, value, severity, channel, contact) -> tuple:
    """Identity of "this alert to this target". The value is rounded to the scale of
    Notification_Log.value, so a stored row equals the alert it came from."""
    return (
        alert_type, tuple(sorted(int(pid) for pid in property_ids)), round(float(value), 4),
        severity, channel, contact.strip().lower(),
    )


def _recently_sent(db: Session) -> dict[tuple, datetime]:
    """_send_key -> latest sent_at, for everything sent within RESEND_WINDOW."""
    log = models.NotificationLog
    rows = db.execute(
        select(log.alert_type, log.property_ids, log.value, log.severity, log.channel, log.contact, log.sent_at)
        .where(log.sent_at >= models.utcnow() - RESEND_WINDOW, log.status.in_(SENT_STATUSES))
        .order_by(log.sent_at)
    ).all()
    return {
        _send_key(r.alert_type, [p for p in r.property_ids.split(",") if p.strip()],
                  r.value, r.severity, r.channel, r.contact): r.sent_at
        for r in rows
    }


def build_notifications(
    db: Session,
    recipients: list[Recipient] | None = None,
    geo_exposure_threshold_ratio: float | None = None,
    incident_concentration_threshold: int | None = None,
) -> list[dict]:
    """Runs kpi.calculate_alerts (optionally with overridden thresholds) and routes each
    alert, without sending. `last_sent_at` is set on records already sent to the same
    target within RESEND_WINDOW.

    recipients defaults to the active Notification_Recipients rows (via
    _load_recipients); pass a custom list to test different routing configurations
    without touching the DB."""
    recipients = _load_recipients(db) if recipients is None else recipients
    alerts = calculate_alerts(db, geo_exposure_threshold_ratio, incident_concentration_threshold)
    notifications = _route_alerts(alerts, recipients, _load_active_users(db))
    if notifications:
        sent = _recently_sent(db)
        for n in notifications:
            if n["delivery"] == "unreachable":
                continue  # never reached anyone, whatever an old "simulated" log row says
            n["last_sent_at"] = sent.get(_send_key(
                n["alert_type"], n["property_ids"], n["value"], n["severity"], n["channel"], n["contact"]
            ))
    return notifications


def _get_or_create_system_user(db: Session) -> models.User:
    """Looks up the fixed system sender by `SYSTEM_USER_EMAIL`, creating it if this
    DB was never reseeded since it was introduced (app/seed.py inserts this same row).
    `password_hash=None`/`is_active=False` so this row can never actually log in
    (services.auth.verify_password treats a NULL hash as "never matches") — it
    exists only to be `Email.sender_id` for system-generated mail, never a real
    session."""
    user = db.scalar(select(models.User).where(models.User.email == SYSTEM_USER_EMAIL))
    if user is not None:
        return user
    user = models.User(
        full_name=SYSTEM_USER_NAME,
        email=SYSTEM_USER_EMAIL,
        role=SYSTEM_USER_ROLE,
        password_hash=None,
        is_active=False,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _deliver_to_inbox(db: Session, n: dict) -> str:
    """Creates the internal email for one "inbox" notification and returns its status.
    A failure is contained here, so it can't take the other notifications down."""
    try:
        sender = _get_or_create_system_user(db)
        email_service.send_email(
            db,
            sender.user_id,
            EmailCreate(to=[n["user_id"]], subject=n["title"], body_html=f"<p>{escape(n['message'])}</p>"),
            is_system_email=True,
        )
    except Exception:
        db.rollback()
        logger.exception("Internal alert email to user %s failed", n["user_id"])
        return "failed"
    return "delivered"


def _send_and_log(db: Session, notifications: list[dict]) -> list[dict]:
    """Sends each routed record (see module docstring for what that means per channel),
    sets its `status`, and writes it to Notification_Log."""
    sent_at = models.utcnow()
    for n in notifications:
        if n["delivery"] == "inbox":
            n["status"] = _deliver_to_inbox(db, n)
        else:
            n["status"] = "undeliverable" if n["delivery"] == "unreachable" else "simulated"
        if n["status"] in SENT_STATUSES:
            n["last_sent_at"] = sent_at

        level = logging.WARNING if n["severity"] == "critical" else logging.INFO
        logger.log(
            level,
            "[%s %s] to %s (%s) via %s: %s — %s",
            n["status"].upper(), n["severity"], n["recipient_name"], n["contact"], n["channel"], n["title"], n["message"],
        )

    # Added only after all sending: a failed email's rollback would discard pending rows.
    db.add_all([
        models.NotificationLog(
            alert_type=n["alert_type"],
            severity=n["severity"],
            recipient_role=n["recipient_role"],
            recipient_name=n["recipient_name"],
            channel=n["channel"],
            contact=n["contact"],
            title=n["title"],
            message=n["message"],
            property_ids=",".join(str(pid) for pid in n["property_ids"]),
            value=n["value"],
            threshold=n["threshold"],
            status=n["status"],
            sent_at=sent_at,
        )
        for n in notifications
    ])
    if notifications:
        db.commit()
    return notifications


def dispatch_notifications(
    db: Session,
    recipients: list[Recipient] | None = None,
    geo_exposure_threshold_ratio: float | None = None,
    incident_concentration_threshold: int | None = None,
    force: bool = False,
) -> list[dict]:
    """build_notifications, then send. Records already sent within RESEND_WINDOW are
    skipped unless `force`; returns only what was actually sent."""
    notifications = build_notifications(
        db, recipients, geo_exposure_threshold_ratio, incident_concentration_threshold
    )
    if not force:
        notifications = [n for n in notifications if n["last_sent_at"] is None]
    return _send_and_log(db, notifications)


def build_critical_incident_alert(incident: models.Incident) -> dict:
    """A single alert dict (same shape as kpi.calculate_alerts' entries) for one
    newly-submitted CRITICAL-severity incident — TODO_SPEC.md §2, "אוטומציית שטח
    (ERP & Alerts)": alongside the auto-opened ERP maintenance ticket/mitigation task
    (routers/incidents.py::_trigger_critical_incident_ticket), a CRITICAL incident
    should also page the on-call recipients immediately, not wait for the next
    aggregate-threshold dispatch (geographic_exposure/incident_concentration)."""
    return {
        "alert_type": "critical_incident",
        "severity": "critical",
        "title": f'אירוע קריטי דווח: {incident.incident_code}',
        "message": f'אירוע {incident.hazard_type} בחומרה CRITICAL דווח בנכס #{incident.property_id} '
                   f'(קוד אירוע {incident.incident_code}). נדרש טיפול מיידי.',
        "property_ids": [incident.property_id],
        "value": 1.0,
        "threshold": 1.0,
    }


def dispatch_critical_incident_alert(
    db: Session,
    incident: models.Incident,
    recipients: list[Recipient] | None = None,
) -> list[dict]:
    """Routes and sends one critical_incident alert to the active
    Notification_Recipients. Never deduplicated: every incident is its own event.
    Caller (routers/incidents.py::_trigger_critical_incident_ticket) is responsible for
    checking settings.notifications_enabled first and for the incident already being
    committed (has a property_id/incident_code)."""
    recipients = _load_recipients(db) if recipients is None else recipients
    notifications = _route_alerts([build_critical_incident_alert(incident)], recipients, _load_active_users(db))
    return _send_and_log(db, notifications)
