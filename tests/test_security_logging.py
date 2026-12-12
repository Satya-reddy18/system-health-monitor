"""Security event logging: what is logged, who can read it, and that no secrets leak into it."""

import logging

import pytest
from sqlalchemy import select

from conftest import PASSWORD, Api, csrf, login
from incidents import db, security, service
from incidents.models import SecurityEvent


def events(**where):
    with db.session_scope() as s:
        q = select(SecurityEvent).order_by(SecurityEvent.id)
        for k, v in where.items():
            q = q.where(getattr(SecurityEvent, k) == v)
        return [e.to_dict() for e in s.scalars(q)]


@pytest.fixture()
def log_lines():
    """Capture what the 'security' logger writes to the server log."""
    lines = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    handler = Collect()
    security.logger.addHandler(handler)
    yield lines
    security.logger.removeHandler(handler)


# ---- sign-in events -------------------------------------------------------------

def test_login_success_and_failures_are_logged(client, users):
    login(client, "eng1", "wrong-Password1")
    login(client, "ghost", "whatever-Pass1")
    login(client, "eng1")
    fails = events(event_type="login_failure")
    assert [(e["actor"], e["result"], e["details"]) for e in fails] == [
        ("eng1", "failure", "Sign-in failed: incorrect password"),
        ("ghost", "failure", "Sign-in failed: unknown username")]
    [ok] = events(event_type="login_success")
    assert ok["actor"] == "eng1" and ok["result"] == "success" and ok["target"] == "eng1"
    assert ok["ip_address"] == "127.0.0.1" and ok["timestamp"].endswith("Z")
    assert ok["details"] == "Signed in as engineer"


def test_deactivated_account_login_is_logged(client, users):
    with db.session_scope() as s:
        s.get(service.User, users["eng2"]).is_active = False
    assert login(client, "eng2").status_code == 401
    [e] = events(event_type="login_failure")
    assert e["details"] == "Sign-in failed: account is deactivated"


def test_lockout_is_logged_once_then_blocked_attempts(client, users):
    for _ in range(5):
        login(client, "eng1", "wrong-Password1")
    assert login(client, "eng1").status_code == 429
    assert login(client, "eng1").status_code == 429
    assert len(events(event_type="login_failure")) == 5
    [lock] = events(event_type="account_locked")
    assert lock["result"] == "locked" and lock["target"] == "eng1" and "5 failed attempts" in lock["details"]
    blocked = events(event_type="login_blocked")
    assert len(blocked) == 2 and all(e["result"] == "locked" for e in blocked)


def test_logout_is_logged(as_engineer):
    as_engineer.c.post("/logout", data={"csrf_token": as_engineer._token()})
    [e] = events(event_type="logout")
    assert e["actor"] == "eng1" and e["result"] == "success"


# ---- denied requests ---------------------------------------------------------------

def test_unauthenticated_access_is_logged(client, users):
    anon = Api(client)
    client.get("/incidents")
    assert anon.post("/api/incidents", {"title": "Anonymous attempt"}).status_code == 401
    [e] = events(event_type="unauthorized_access")
    assert e["actor"] == "anonymous" and e["result"] == "denied"
    assert e["action"] == "POST /api/incidents" and "401" in e["details"]


def test_permission_denied_is_logged(as_engineer):
    as_engineer.post("/api/incidents", {"title": "Ticket to attack"})
    assert as_engineer.send("DELETE", "/api/incidents/INC0001").status_code == 403
    assert as_engineer.post("/api/users", {"username": "x12", "full_name": "X", "password": "Abcdefg1!"}).status_code == 403
    denied = events(event_type="permission_denied")
    assert [e["action"] for e in denied] == ["DELETE /api/incidents/INC0001", "POST /api/users"]
    assert all(e["actor"] == "eng1" and e["result"] == "denied" and "403" in e["details"] for e in denied)


def test_csrf_rejection_is_logged(as_engineer):
    r = as_engineer.c.post("/api/incidents", json={"title": "No token here"})
    assert r.status_code == 400
    [e] = events(event_type="csrf_rejected")
    assert e["actor"] == "eng1" and e["action"] == "POST /api/incidents" and e["result"] == "denied"


# ---- account management ------------------------------------------------------------

def test_user_management_events(as_admin, users):
    r = as_admin.post("/api/users", {"username": "newbie", "full_name": "New Person", "password": "Newbie-pass-1"})
    new_id = r.get_json()["id"]
    as_admin.post("/api/users", {"username": "newbie", "full_name": "Duplicate", "password": "Newbie-pass-1"})
    as_admin.send("PATCH", f"/api/users/{new_id}", {"is_active": False})
    as_admin.send("PATCH", f"/api/users/{new_id}", {"is_active": True})
    as_admin.send("PATCH", f"/api/users/{new_id}", {"role": "admin"})
    as_admin.send("PATCH", f"/api/users/{new_id}", {"password": "Reset-pass-22"})
    as_admin.send("PATCH", f"/api/users/{new_id}", {"email": "new@example.com"})
    as_admin.send("PATCH", f"/api/users/{users['admin']}", {"role": "engineer"})  # self-demotion is refused

    seen = [(e["event_type"], e["result"], e["target"], e["details"]) for e in events() if e["event_type"] != "login_success"]
    assert seen == [
        ("user_created", "success", "newbie", "Created engineer account"),
        ("user_created", "failure", "newbie", "Rejected: That username is already taken."),
        ("user_deactivated", "success", "newbie", None),
        ("user_activated", "success", "newbie", None),
        ("role_changed", "success", "newbie", "Role changed from engineer to admin"),
        ("password_reset", "success", "newbie", "Password reset by administrator; existing sessions signed out"),
        ("user_updated", "success", "newbie", "Changed: email"),
        ("user_updated", "failure", "admin", "Rejected change to [role]: You cannot remove your own admin role."),
    ]
    assert all(e["actor"] == "admin" for e in events() if e["event_type"] != "login_success")


def test_cli_and_bootstrap_events(db_url, monkeypatch, users):
    import getpass

    import incidents
    import manage

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "Cli-reset-pass-9")
    manage.main(["set-password", "eng2"])
    manage.main(["create-user", "cli.user", "Cli User"])
    with db.session_scope() as s:
        s.get(service.User, users["admin"]).role = "engineer"  # no admin left: bootstrap may run
    monkeypatch.setenv("ADMIN_USERNAME", "boot.admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "Boot-pass-123")
    with db.session_scope() as s:
        incidents._bootstrap_admin(s)
    got = [(e["event_type"], e["actor"], e["target"]) for e in events()]
    assert got == [("password_reset", "cli", "eng2"), ("user_created", "cli", "cli.user"),
                   ("user_created", "system", "boot.admin")]


# ---- no secrets in the log -----------------------------------------------------------

def test_no_credentials_or_tokens_are_logged(client, users, log_lines):
    secrets_used = [PASSWORD, "wrong-Password1", "Created-pass-77", "Reset-pass-88", "test-only-secret"]
    login(client, "eng1", "wrong-Password1")
    login(client, "admin")
    api = Api(client)
    token = api._token()
    r = api.post("/api/users", {"username": "secretcheck", "full_name": "Secret Check", "password": "Created-pass-77"})
    api.send("PATCH", f"/api/users/{r.get_json()['id']}", {"password": "Reset-pass-88"})
    api.post("/api/users", {"username": "bad", "full_name": "Short Password", "password": "short"})  # rejected
    client.post("/api/incidents", json={"title": "csrf probe"}, headers={"X-CSRF-Token": "forged-" + token})
    cookie = client.get_cookie("session").value
    secrets_used += [token, cookie]

    stored = " ".join(str(v) for e in events() for v in e.values())
    printed = "\n".join(log_lines)
    assert len(events()) >= 6 and printed
    for secret in secrets_used:
        assert secret not in stored, f"secret found in security_events: {secret[:6]}..."
        assert secret not in printed, f"secret found in server log: {secret[:6]}..."


def test_log_injection_is_neutralized(client, users):
    login(client, "evil\nFAKE event=login_success actor=admin", "x-Password1")
    [e] = events(event_type="login_failure")
    assert "\n" not in e["actor"] and e["actor"].startswith("evil FAKE")


def test_logging_failure_never_breaks_requests(client, users, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("log store down")
    monkeypatch.setattr(security, "record", boom)
    assert login(client, "eng1").status_code == 302
    assert client.get("/api/incidents/meta").get_json()["user"]["username"] == "eng1"


# ---- admin-only access -----------------------------------------------------------------

def test_security_log_api_is_admin_only(client, users):
    assert client.get("/api/security-events").status_code == 401
    login(client, "eng1")
    assert client.get("/api/security-events").status_code == 403
    client.post("/logout", data={"csrf_token": Api(client)._token()})
    login(client, "admin")
    data = client.get("/api/security-events").get_json()
    assert data["total"] >= 3 and "login_success" in data["event_types"]
    types = [e["event_type"] for e in data["items"]]
    assert "unauthorized_access" in types and "permission_denied" in types  # the probes above were logged


def test_security_panel_rendered_for_admins_only(client, users):
    assert 'id="security-panel"' not in client.get("/incidents").get_data(as_text=True)
    login(client, "eng1")
    assert 'id="security-panel"' not in client.get("/incidents").get_data(as_text=True)
    client.post("/logout", data={"csrf_token": Api(client)._token()})
    login(client, "admin")
    assert 'id="security-panel"' in client.get("/incidents").get_data(as_text=True)


def test_security_log_search_and_filters(client, users):
    login(client, "eng1", "wrong-Password1")
    login(client, "ghost", "wrong-Password1")
    login(client, "admin")

    def total(qs):
        r = client.get(f"/api/security-events?{qs}")
        assert r.status_code == 200, r.get_data(as_text=True)
        return r.get_json()["total"]

    assert total("event_type=login_failure") == 2
    assert total("event_type=login_success") == 1
    assert total("result=failure") == 2
    assert total("actor=ghost") == 1
    assert total("actor=GHOST") == 1
    assert total("q=unknown%20username") == 1
    assert total("q=127.0.0.1") == 3
    assert total("date_from=2000-01-01&date_to=2000-01-02") == 0
    today = events()[0]["timestamp"][:10]
    assert total(f"date_from={today}&date_to={today}") == 3
    assert total("limit=1") == 3 and len(client.get("/api/security-events?limit=1").get_json()["items"]) == 1
    assert client.get("/api/security-events?event_type=bogus").status_code == 400
    assert client.get("/api/security-events?result=maybe").status_code == 400
    assert client.get("/api/security-events?date_from=31-12-2026").status_code == 400
