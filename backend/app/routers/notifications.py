from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import settings
from app.database import get_db
from app.dependencies.permissions import require_roles
from app.services import notifications

router = APIRouter(prefix="/api/notifications", tags=["notifications"])

# Same finance+risk-facing role set as the ERP/economics endpoints: alert routing
# includes CFO-relevant thresholds (e.g. geographic exposure), not just operational
# risk data, and triggering a dispatch is closer to an admin action than
# a field-worker concern.
_NOTIFICATIONS_ROLES = ("RISK_MANAGER", "CFO", "ADMIN")

# Managing *who* gets paged (Notification_Recipients) is an administrative action,
# narrower than previewing/dispatching alerts — ADMIN only, same reasoning as
# routers/users.py write endpoints.
_RECIPIENTS_WRITE_ROLES = ("ADMIN",)


def _check_enabled() -> None:
    """Same graceful-degradation convention as routers/ai.py (missing ANTHROPIC_API_KEY)
    and /api/auth/sso/{provider}/login (sso_enabled=False): a clean 503, not a silent
    no-op or a 500."""
    if not settings.notifications_enabled:
        raise HTTPException(status_code=503, detail="שירות ההתראות מושבת בהגדרות המערכת")


@router.get("/preview", response_model=list[schemas.NotificationOut])
def preview_notifications(
    db: Session = Depends(get_db),
    _user: models.User = Depends(require_roles(*_NOTIFICATIONS_ROLES)),
):
    """Who would get the current threshold-crossing alerts, over which channel, whether
    each can be reached (`delivery`), and when it last went to them (`last_sent_at`).
    Sends nothing — see services/notifications.build_notifications."""
    _check_enabled()
    return notifications.build_notifications(db)


@router.post("/dispatch", response_model=list[schemas.NotificationOut])
def dispatch_notifications(
    force: bool = Query(False, description="Send even what was already sent in the last 24 hours"),
    db: Session = Depends(get_db),
    _user: models.User = Depends(require_roles(*_NOTIFICATIONS_ROLES)),
):
    """Sends the current threshold-crossing alerts: EMAIL to the recipients' internal
    inboxes, SMS/PUSH simulated (see services/notifications.py). Alerts already sent to
    the same target in the last 24 hours are skipped unless `force`; the response holds
    only what was sent now, so it can be empty."""
    _check_enabled()
    return notifications.dispatch_notifications(db, force=force)


def _log_to_out(log: models.NotificationLog) -> schemas.NotificationLogOut:
    return schemas.NotificationLogOut(
        log_id=log.log_id,
        alert_type=log.alert_type,
        severity=log.severity,
        recipient_role=log.recipient_role.upper(),  # older rows are lowercase
        recipient_name=log.recipient_name,
        channel=log.channel,
        contact=log.contact,
        title=log.title,
        message=log.message,
        property_ids=[int(pid) for pid in log.property_ids.split(",") if pid.strip()],
        value=float(log.value),
        threshold=float(log.threshold),
        status=log.status,
        sent_at=log.sent_at,
    )


@router.get("/log", response_model=list[schemas.NotificationLogOut])
def list_notification_log(
    limit: int = Query(200, ge=1, le=1000),  # a negative TOP was a SQL Server error (500)
    db: Session = Depends(get_db),
    _user: models.User = Depends(require_roles(*_NOTIFICATIONS_ROLES)),
):
    """Audit trail of notifications actually dispatched (Notification_Log), most
    recent first — see services/notifications.dispatch_notifications, which is the
    only writer. Same read role set as preview/dispatch; this table has no write
    endpoints of its own since app code is its only intended writer."""
    rows = db.scalars(
        select(models.NotificationLog)
        .order_by(models.NotificationLog.sent_at.desc(), models.NotificationLog.log_id.desc())
        .limit(limit)
    ).all()
    return [_log_to_out(r) for r in rows]


def _recipient_to_out(recipient: models.NotificationRecipient) -> schemas.NotificationRecipientOut:
    return schemas.NotificationRecipientOut(
        recipient_id=recipient.recipient_id,
        role=recipient.role.upper(),  # older rows are lowercase
        display_name=recipient.display_name,
        email=recipient.email,
        phone=recipient.phone,
        channels=[c.strip() for c in recipient.channels.split(",") if c.strip()],
        min_severity=recipient.min_severity,
        is_active=recipient.is_active,
    )


@router.get("/recipients", response_model=list[schemas.NotificationRecipientOut])
def list_recipients(
    db: Session = Depends(get_db),
    _user: models.User = Depends(require_roles(*_NOTIFICATIONS_ROLES)),
):
    """Who alerts are currently routed to (services/notifications._load_recipients
    reads the same table). Read access mirrors preview/dispatch; only creating/editing
    recipients is ADMIN-only, see _RECIPIENTS_WRITE_ROLES."""
    recipients = db.scalars(
        select(models.NotificationRecipient).order_by(models.NotificationRecipient.recipient_id)
    ).all()
    return [_recipient_to_out(r) for r in recipients]


@router.post("/recipients", response_model=schemas.NotificationRecipientOut, status_code=201)
def create_recipient(
    payload: schemas.NotificationRecipientCreate,
    db: Session = Depends(get_db),
    _user: models.User = Depends(require_roles(*_RECIPIENTS_WRITE_ROLES)),
):
    recipient = models.NotificationRecipient(
        role=payload.role,
        display_name=payload.display_name,
        email=payload.email,
        phone=payload.phone,
        channels=",".join(payload.channels),
        min_severity=payload.min_severity,
        is_active=payload.is_active,
    )
    db.add(recipient)
    db.commit()
    db.refresh(recipient)
    return _recipient_to_out(recipient)


@router.patch("/recipients/{recipient_id}", response_model=schemas.NotificationRecipientOut)
def update_recipient(
    recipient_id: int,
    payload: schemas.NotificationRecipientUpdate,
    db: Session = Depends(get_db),
    _user: models.User = Depends(require_roles(*_RECIPIENTS_WRITE_ROLES)),
):
    recipient = db.get(models.NotificationRecipient, recipient_id)
    if not recipient:
        raise HTTPException(404, "Notification recipient not found")

    updates = payload.model_dump(exclude_unset=True)
    if "channels" in updates:
        updates["channels"] = ",".join(updates["channels"])
    for field, value in updates.items():
        setattr(recipient, field, value)

    db.commit()
    db.refresh(recipient)
    return _recipient_to_out(recipient)


@router.delete("/recipients/{recipient_id}", status_code=204)
def delete_recipient(
    recipient_id: int,
    db: Session = Depends(get_db),
    _user: models.User = Depends(require_roles(*_RECIPIENTS_WRITE_ROLES)),
):
    recipient = db.get(models.NotificationRecipient, recipient_id)
    if not recipient:
        raise HTTPException(404, "Notification recipient not found")
    db.delete(recipient)
    db.commit()
