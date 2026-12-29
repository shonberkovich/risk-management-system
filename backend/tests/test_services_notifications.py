"""Unit tests for app/services/notifications.py routing/dispatch logic, and integration
tests for GET /api/notifications/preview and POST /api/notifications/dispatch
(routers/notifications.py) — previously uncovered pieces of the notifications module
(TODO_SPEC.md §9, "בדיקות Backend"). Notification_Recipients CRUD and Notification_Log
are already covered by test_api_notification_recipients.py / test_api_notification_log.py;
critical-incident dispatch is covered end-to-end by test_api_incidents.py."""
from datetime import timedelta

import pytest

from app import models
from app.services import notifications
from tests.conftest import auth_headers

# TODO_SPEC.md "משימה 20" step 2 tests below (dispatch->internal-email bridge).


def _alert(severity: str, alert_type: str = "geographic_exposure", property_ids: list[int] | None = None) -> dict:
    return {
        "alert_type": alert_type,
        "severity": severity,
        "title": "כותרת בדיקה",
        "message": "הודעת בדיקה",
        "property_ids": property_ids or [1],
        "value": 10.0,
        "threshold": 5.0,
    }


def test_route_alerts_skips_recipients_below_their_min_severity():
    cfo_only_critical = notifications.Recipient(
        role="cfo", display_name="CFO", email="cfo@example.com", phone="+972-50-1",
        channels=("EMAIL", "SMS"), min_severity="critical",
    )
    routed = notifications._route_alerts([_alert("warning")], [cfo_only_critical])
    assert routed == []


def test_route_alerts_fans_out_one_record_per_channel():
    recipient = notifications.Recipient(
        role="risk_manager", display_name="מנהל סיכונים", email="rm@example.com", phone="+972-50-2",
        channels=("EMAIL", "PUSH"), min_severity="warning",
    )
    routed = notifications._route_alerts([_alert("critical")], [recipient])
    assert len(routed) == 2
    channels = {r["channel"] for r in routed}
    assert channels == {"EMAIL", "PUSH"}
    email_record = next(r for r in routed if r["channel"] == "EMAIL")
    assert email_record["contact"] == "rm@example.com"
    sms_or_push = next(r for r in routed if r["channel"] == "PUSH")
    assert sms_or_push["contact"] == "+972-50-2"


def test_route_alerts_sorts_critical_before_warning():
    recipient = notifications.Recipient(
        role="risk_manager", display_name="מנהל סיכונים", email="rm@example.com", phone="+972-50-2",
        channels=("EMAIL",), min_severity="warning",
    )
    routed = notifications._route_alerts([_alert("warning"), _alert("critical")], [recipient])
    assert [r["severity"] for r in routed] == ["critical", "warning"]


def test_build_notifications_uses_default_recipients_when_table_empty(db, make_property, make_risk_profile):
    # Two nearby high-MFL properties trip the geographic_exposure alert so there's
    # something real to route.
    near_a = make_property(latitude=32.000, longitude=34.000, replacement_value=10_000_000)
    near_b = make_property(latitude=32.001, longitude=34.000, replacement_value=10_000_000)
    make_risk_profile(near_a.property_id, mfl_amount=5_000_000)
    make_risk_profile(near_b.property_id, mfl_amount=5_000_000)

    routed = notifications.build_notifications(db, geo_exposure_threshold_ratio=0.1)
    assert routed  # at least one alert got routed
    assert all(r["recipient_role"] in ("RISK_MANAGER", "CFO") for r in routed)


def test_dispatch_notifications_persists_log_rows_and_marks_undeliverable(db, make_property, make_risk_profile):
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="קצין סיכונים", email="ro@example.com",
        phone="+972-50-111", channels="EMAIL", min_severity="warning", is_active=True,
    ))
    near_a = make_property(latitude=32.000, longitude=34.000, replacement_value=10_000_000)
    near_b = make_property(latitude=32.001, longitude=34.000, replacement_value=10_000_000)
    make_risk_profile(near_a.property_id, mfl_amount=5_000_000)
    make_risk_profile(near_b.property_id, mfl_amount=5_000_000)
    db.commit()

    dispatched = notifications.dispatch_notifications(db, geo_exposure_threshold_ratio=0.1)
    assert dispatched
    assert all(n["status"] == "undeliverable" for n in dispatched)  # nobody holds that email or role

    log_rows = db.query(models.NotificationLog).all()
    assert [r.status for r in log_rows] == ["undeliverable"] * len(dispatched)


def test_build_critical_incident_alert_shape(db, make_property, make_incident):
    prop = make_property()
    incident = make_incident(prop.property_id, severity_level="CRITICAL", hazard_type="FIRE")

    alert = notifications.build_critical_incident_alert(incident)
    assert alert["alert_type"] == "critical_incident"
    assert alert["severity"] == "critical"
    assert alert["property_ids"] == [prop.property_id]
    assert incident.incident_code in alert["title"]


def test_dispatch_critical_incident_alert_routes_and_logs(db, make_property, make_incident):
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="קצין סיכונים", email="ro@example.com",
        phone="+972-50-111", channels="EMAIL,PUSH", min_severity="warning", is_active=True,
    ))
    prop = make_property()
    incident = make_incident(prop.property_id, severity_level="CRITICAL")
    db.commit()

    dispatched = notifications.dispatch_critical_incident_alert(db, incident)
    assert len(dispatched) == 2  # one recipient x two channels
    assert all(n["alert_type"] == "critical_incident" for n in dispatched)


def test_preview_notifications_requires_notifications_role(client, make_user):
    worker = make_user(role="FIELD_WORKER")
    resp = client.get("/api/notifications/preview", headers=auth_headers(worker))
    assert resp.status_code == 403


def test_preview_notifications_does_not_write_log_rows(client, make_user, db):
    manager = make_user(role="RISK_MANAGER")
    resp = client.get("/api/notifications/preview", headers=auth_headers(manager))
    assert resp.status_code == 200
    assert db.query(models.NotificationLog).count() == 0


def test_preview_returns_503_when_notifications_disabled(client, make_user, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "notifications_enabled", False)

    manager = make_user(role="RISK_MANAGER")
    resp = client.get("/api/notifications/preview", headers=auth_headers(manager))
    assert resp.status_code == 503


def test_dispatch_returns_503_when_notifications_disabled(client, make_user, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "notifications_enabled", False)

    admin = make_user(role="ADMIN")
    resp = client.post("/api/notifications/dispatch", headers=auth_headers(admin))
    assert resp.status_code == 503


def test_dispatch_notifications_forbidden_for_field_worker(client, make_user):
    worker = make_user(role="FIELD_WORKER")
    resp = client.post("/api/notifications/dispatch", headers=auth_headers(worker))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# TODO_SPEC.md "משימה 20" step 2 — dispatch->internal-email bridge
# ---------------------------------------------------------------------------


def test_dispatch_notifications_creates_internal_email_for_matching_internal_recipient(
    db, make_user, make_property, make_risk_profile
):
    """A Notification_Recipients row whose `email` matches a real Users.email row is
    "internal" — the EMAIL-channel notification must land as a real Email in that
    user's own INBOX."""
    officer = make_user(role="RISK_OFFICER", email="ro@example.com")
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="קצין סיכונים", email="ro@example.com",
        phone="+972-50-111", channels="EMAIL", min_severity="warning", is_active=True,
    ))
    near_a = make_property(latitude=32.000, longitude=34.000, replacement_value=10_000_000)
    near_b = make_property(latitude=32.001, longitude=34.000, replacement_value=10_000_000)
    make_risk_profile(near_a.property_id, mfl_amount=5_000_000)
    make_risk_profile(near_b.property_id, mfl_amount=5_000_000)
    db.commit()

    dispatched = notifications.dispatch_notifications(db, geo_exposure_threshold_ratio=0.1)
    assert dispatched

    recipient_rows = (
        db.query(models.EmailRecipient)
        .filter_by(user_id=officer.user_id, folder="INBOX")
        .all()
    )
    assert len(recipient_rows) == 1
    email = recipient_rows[0].email
    assert email.is_system_email is True
    assert email.subject == dispatched[0]["title"]
    assert email.sender.email == notifications.SYSTEM_USER_EMAIL
    assert email.sender.role == "SYSTEM"

    # The system sender can never log in.
    assert email.sender.password_hash is None
    assert email.sender.is_active is False


def test_dispatch_notifications_skips_internal_email_for_unmatched_recipient(
    db, make_property, make_risk_profile
):
    """With no user holding the email or the role, no internal email is created and the
    record says so instead of claiming it was sent."""
    near_a = make_property(latitude=32.000, longitude=34.000, replacement_value=10_000_000)
    near_b = make_property(latitude=32.001, longitude=34.000, replacement_value=10_000_000)
    make_risk_profile(near_a.property_id, mfl_amount=5_000_000)
    make_risk_profile(near_b.property_id, mfl_amount=5_000_000)
    db.commit()

    dispatched = notifications.dispatch_notifications(db, geo_exposure_threshold_ratio=0.1)
    assert dispatched
    assert all(
        n["status"] == ("undeliverable" if n["channel"] == "EMAIL" else "simulated") for n in dispatched
    )

    assert db.query(models.Email).count() == 0
    assert db.query(models.User).filter_by(email=notifications.SYSTEM_USER_EMAIL).count() == 0


def test_dispatch_notifications_still_writes_notification_log_when_bridge_fires(
    db, make_user, make_property, make_risk_profile
):
    """A notification delivered to an inbox is logged too, as "delivered"."""
    make_user(role="RISK_OFFICER", email="ro2@example.com")
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="קצין סיכונים", email="ro2@example.com",
        phone="+972-50-112", channels="EMAIL", min_severity="warning", is_active=True,
    ))
    near_a = make_property(latitude=32.000, longitude=34.000, replacement_value=10_000_000)
    near_b = make_property(latitude=32.001, longitude=34.000, replacement_value=10_000_000)
    make_risk_profile(near_a.property_id, mfl_amount=5_000_000)
    make_risk_profile(near_b.property_id, mfl_amount=5_000_000)
    db.commit()

    dispatched = notifications.dispatch_notifications(db, geo_exposure_threshold_ratio=0.1)
    assert all(n["status"] == "delivered" for n in dispatched)
    assert [r.status for r in db.query(models.NotificationLog)] == ["delivered"] * len(dispatched)
    assert db.query(models.Email).count() >= 1  # the bridge also fired


def test_bridge_only_fires_for_email_channel_not_sms_or_push(db, make_user, make_property, make_incident):
    """A recipient subscribed on multiple channels for the same alert must get at
    most one bridged internal Email — never a duplicate per channel."""
    officer = make_user(role="RISK_OFFICER", email="ro3@example.com")
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="קצין סיכונים", email="ro3@example.com",
        phone="+972-50-113", channels="EMAIL,SMS,PUSH", min_severity="warning", is_active=True,
    ))
    prop = make_property()
    incident = make_incident(prop.property_id, severity_level="CRITICAL")
    db.commit()

    dispatched = notifications.dispatch_critical_incident_alert(db, incident)
    assert len(dispatched) == 3  # one recipient x three channels, unchanged routing behavior

    recipient_rows = db.query(models.EmailRecipient).filter_by(user_id=officer.user_id, folder="INBOX").all()
    assert len(recipient_rows) == 1
    assert recipient_rows[0].email.is_system_email is True


def test_dispatch_critical_incident_alert_creates_internal_email(db, make_user, make_property, make_incident):
    officer = make_user(role="RISK_OFFICER", email="ro4@example.com")
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="קצין סיכונים", email="ro4@example.com",
        phone="+972-50-114", channels="EMAIL", min_severity="warning", is_active=True,
    ))
    prop = make_property()
    incident = make_incident(prop.property_id, severity_level="CRITICAL", hazard_type="FIRE")
    db.commit()

    notifications.dispatch_critical_incident_alert(db, incident)

    recipient_rows = db.query(models.EmailRecipient).filter_by(user_id=officer.user_id, folder="INBOX").all()
    assert len(recipient_rows) == 1
    email = recipient_rows[0].email
    assert email.is_system_email is True
    assert incident.incident_code in email.subject


def test_system_user_is_created_lazily_once_and_reused(db, make_user, make_property, make_risk_profile):
    officer = make_user(role="RISK_OFFICER", email="ro5@example.com")
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="קצין סיכונים", email="ro5@example.com",
        phone="+972-50-115", channels="EMAIL", min_severity="warning", is_active=True,
    ))
    near_a = make_property(latitude=32.000, longitude=34.000, replacement_value=10_000_000)
    near_b = make_property(latitude=32.001, longitude=34.000, replacement_value=10_000_000)
    make_risk_profile(near_a.property_id, mfl_amount=5_000_000)
    make_risk_profile(near_b.property_id, mfl_amount=5_000_000)
    db.commit()

    notifications.dispatch_notifications(db, geo_exposure_threshold_ratio=0.1)
    notifications.dispatch_notifications(db, geo_exposure_threshold_ratio=0.1, force=True)

    system_users = db.query(models.User).filter_by(email=notifications.SYSTEM_USER_EMAIL).all()
    assert len(system_users) == 1


def test_bridge_never_emails_the_system_user_itself(db, make_property, make_risk_profile):
    """If a Notification_Recipients row's email happens to equal the system
    sender's own address, the bridge must not try to send the system user an
    email from itself."""
    system_user = notifications._get_or_create_system_user(db)
    db.add(models.NotificationRecipient(
        role="risk_officer", display_name="מערכת", email=system_user.email,
        phone="+972-50-116", channels="EMAIL", min_severity="warning", is_active=True,
    ))
    near_a = make_property(latitude=32.000, longitude=34.000, replacement_value=10_000_000)
    near_b = make_property(latitude=32.001, longitude=34.000, replacement_value=10_000_000)
    make_risk_profile(near_a.property_id, mfl_amount=5_000_000)
    make_risk_profile(near_b.property_id, mfl_amount=5_000_000)
    db.commit()

    notifications.dispatch_notifications(db, geo_exposure_threshold_ratio=0.1)

    assert db.query(models.Email).count() == 0


# ---------------------------------------------------------------------------
# Resolving recipients to people, delivery status, and no duplicates
# ---------------------------------------------------------------------------


@pytest.fixture()
def add_recipient(db):
    def _add(role="risk_manager", email="risk.manager@example-rmis.local", channels="EMAIL", **overrides):
        db.add(models.NotificationRecipient(**{
            "role": role, "display_name": "נמען כללי", "email": email, "phone": "+972-50-1",
            "channels": channels, "min_severity": "warning", "is_active": True, **overrides,
        }))
        db.commit()
    return _add


@pytest.fixture()
def open_alert(make_property, make_incident):
    """One property at the open-incident threshold: a single warning alert."""
    prop = make_property()
    for _ in range(3):
        make_incident(prop.property_id)
    return prop


def _inbox(db, user) -> list[models.EmailRecipient]:
    return db.query(models.EmailRecipient).filter_by(user_id=user.user_id, folder="INBOX").all()


def test_generic_recipient_reaches_every_active_user_with_its_role(db, make_user, add_recipient, open_alert):
    managers = [make_user(role="RISK_MANAGER"), make_user(role="RISK_MANAGER")]
    inactive = make_user(role="RISK_MANAGER", is_active=False)
    cfo = make_user(role="CFO")
    add_recipient()

    dispatched = notifications.dispatch_notifications(db)

    assert [(n["recipient_name"], n["contact"], n["recipient_role"], n["delivery"], n["status"]) for n in dispatched] == [
        (u.full_name, u.email, "RISK_MANAGER", "inbox", "delivered") for u in managers
    ]
    for user in managers:
        (row,) = _inbox(db, user)
        assert row.email.subject == dispatched[0]["title"]
        assert open_alert.name in row.email.body_html
    assert _inbox(db, inactive) == _inbox(db, cfo) == []


def test_email_match_wins_over_role_and_ignores_case(db, make_user, add_recipient, open_alert):
    named = make_user(role="CFO", email="Dana@Example.com")
    make_user(role="RISK_MANAGER")
    add_recipient(email="dana@example.COM")

    (sent,) = notifications.dispatch_notifications(db)
    assert sent["contact"] == named.email
    assert len(_inbox(db, named)) == 1


def test_inactive_email_match_falls_back_to_role(db, make_user, add_recipient, open_alert):
    make_user(role="RISK_MANAGER", email="gone@example.com", is_active=False)
    active = make_user(role="RISK_MANAGER")
    add_recipient(email="gone@example.com")

    (sent,) = notifications.dispatch_notifications(db)
    assert sent["contact"] == active.email


def test_user_behind_several_recipients_gets_one_email(db, make_user, add_recipient, open_alert):
    manager = make_user(role="RISK_MANAGER", email="rm@example.com")
    add_recipient()
    add_recipient(email="rm@example.com", channels="EMAIL,SMS")

    dispatched = notifications.dispatch_notifications(db)
    assert sorted(n["channel"] for n in dispatched) == ["EMAIL", "SMS"]
    assert len(_inbox(db, manager)) == 1


def test_one_failed_email_does_not_lose_the_others(client, db, make_user, add_recipient, open_alert, monkeypatch):
    first, second = make_user(role="RISK_MANAGER"), make_user(role="RISK_MANAGER")
    add_recipient(channels="EMAIL,PUSH")
    real_send = notifications.email_service.send_email

    def flaky(db, sender_id, email_in, **kwargs):
        if email_in.to == [first.user_id]:
            db.add(models.Email(sender_id=sender_id, subject="חצי", body_html=""))
            db.flush()
            raise RuntimeError("boom")
        return real_send(db, sender_id, email_in, **kwargs)

    monkeypatch.setattr(notifications.email_service, "send_email", flaky)
    headers = auth_headers(second)
    resp = client.post("/api/notifications/dispatch", headers=headers)
    assert resp.status_code == 200
    assert [n["status"] for n in resp.json()] == ["failed", "delivered", "simulated"]
    assert [r.status for r in db.query(models.NotificationLog).order_by(models.NotificationLog.log_id)] == [
        "failed", "delivered", "simulated"
    ]
    assert _inbox(db, first) == [] and len(_inbox(db, second)) == 1
    assert db.query(models.Email).count() == 1  # the half-written one was rolled back

    # Only the failed one is retried.
    monkeypatch.setattr(notifications.email_service, "send_email", real_send)
    retried = client.post("/api/notifications/dispatch", headers=headers).json()
    assert [(n["contact"], n["status"]) for n in retried] == [(first.email, "delivered")]


def test_dispatch_skips_already_sent_unless_forced(client, db, make_user, add_recipient, open_alert):
    manager = make_user(role="RISK_MANAGER")
    headers = auth_headers(manager)
    add_recipient(channels="EMAIL,SMS")

    preview = client.get("/api/notifications/preview", headers=headers).json()
    assert [(n["delivery"], n["last_sent_at"], n["status"]) for n in preview] == [
        ("inbox", None, None), ("simulated", None, None)
    ]
    assert len(client.post("/api/notifications/dispatch", headers=headers).json()) == 2

    assert all(n["last_sent_at"] for n in client.get("/api/notifications/preview", headers=headers).json())
    assert client.post("/api/notifications/dispatch", headers=headers).json() == []
    assert len(_inbox(db, manager)) == 1

    assert len(client.post("/api/notifications/dispatch?force=true", headers=headers).json()) == 2
    assert len(_inbox(db, manager)) == 2


def test_changed_alert_counts_as_new(db, make_user, make_incident, add_recipient, open_alert):
    make_user(role="RISK_MANAGER")
    add_recipient()
    assert len(notifications.dispatch_notifications(db)) == 1
    make_incident(open_alert.property_id)  # value 3 -> 4
    assert len(notifications.dispatch_notifications(db)) == 1
    assert notifications.dispatch_notifications(db) == []


def test_alert_is_sent_again_after_the_window(db, make_user, add_recipient, open_alert):
    make_user(role="RISK_MANAGER")
    add_recipient()
    notifications.dispatch_notifications(db)
    db.query(models.NotificationLog).one().sent_at = (
        models.utcnow() - notifications.RESEND_WINDOW - timedelta(minutes=1)
    )
    db.commit()

    assert notifications.build_notifications(db)[0]["last_sent_at"] is None
    assert len(notifications.dispatch_notifications(db)) == 1


def test_unreachable_and_old_fake_address_rows_never_block(db, make_user, add_recipient, open_alert):
    add_recipient()
    (sent,) = notifications.dispatch_notifications(db)
    assert (sent["delivery"], sent["status"], sent["contact"]) == (
        "unreachable", "undeliverable", "risk.manager@example-rmis.local"
    )
    # Before this fix the same send was logged as "simulated".
    db.query(models.NotificationLog).one().status = "simulated"
    db.commit()
    assert notifications.build_notifications(db)[0]["last_sent_at"] is None

    make_user(role="RISK_MANAGER")
    assert [n["status"] for n in notifications.dispatch_notifications(db)] == ["delivered"]


def test_critical_incident_alert_is_never_deduplicated(db, make_user, make_property, make_incident, add_recipient):
    manager = make_user(role="RISK_MANAGER")
    add_recipient()
    incident = make_incident(make_property().property_id, severity_level="CRITICAL")
    for _ in range(2):
        assert [n["status"] for n in notifications.dispatch_critical_incident_alert(db, incident)] == ["delivered"]
    assert len(_inbox(db, manager)) == 2


def test_concentration_message_is_true_at_the_threshold(db, open_alert):
    (alert,) = notifications.calculate_alerts(db)
    assert alert["value"] == alert["threshold"] == 3
    assert "הגיע לסף המוגדר (3)" in alert["message"]
    assert "מעל הסף" not in alert["message"]
