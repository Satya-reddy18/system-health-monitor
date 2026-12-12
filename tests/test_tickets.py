"""Manual tickets, assignment, status transitions, investigation, filters, stats and persistence."""

from datetime import timedelta

from sqlalchemy import create_engine, select, text

from conftest import Api, login
from incidents import db, service
from incidents.models import Ticket, utcnow


def new_ticket(api, **over):
    body = {"title": "Payment API timeouts", "description": "Users see 504s", "category": "Application",
            "priority": "P2"}
    body.update(over)
    return api.post("/api/incidents", body)


# ---- manual creation ----------------------------------------------------------

def test_manual_ticket_creation(as_engineer):
    r = new_ticket(as_engineer)
    assert r.status_code == 201
    t = r.get_json()
    assert t["number"] == "INC0001"
    assert t["status"] == "Open" and t["priority"] == "P2" and t["category"] == "Application"
    assert t["source"] == "manual" and t["created_by"] == "Erin Engineer"
    assert t["created_at"].endswith("Z") and t["updated_at"]
    assert t["status_history"][0]["to"] == "Open"
    assert new_ticket(as_engineer).get_json()["number"] == "INC0002"  # sequential unique ids


def test_create_with_assignee_moves_to_assigned(as_engineer, users):
    t = new_ticket(as_engineer, assignee_id=users["eng2"]).get_json()
    assert t["status"] == "Assigned"
    assert t["assignee"]["full_name"] == "Omar Oncall"
    assert t["assignment_history"][0]["to"] == "Omar Oncall"


def test_create_validation(as_engineer, users):
    bad = [
        {"title": "abc"},                                    # too short
        {"title": "x" * 201},                                # too long
        {"priority": "P9"},
        {"category": "Kitchen"},
        {"assignee_id": 9999},
        {"assignee_id": "not-a-number"},
        {"title": 12345},                                    # wrong type
        {"description": "d" * 5001},
    ]
    for override in bad:
        r = new_ticket(as_engineer, **override)
        assert r.status_code == 400, override
        assert "error" in r.get_json()
    r = as_engineer.c.post("/api/incidents", data="not json", content_type="text/plain",
                           headers={"X-CSRF-Token": as_engineer._token()})
    assert r.status_code == 400
    assert as_engineer.get("/api/incidents").get_json()["total"] == 0


def test_control_characters_are_stripped(as_engineer):
    t = new_ticket(as_engineer, title="Disk\x00 alert\x07 on node", description="line1\nline2").get_json()
    assert t["title"] == "Disk alert on node"
    detail = as_engineer.get(f"/api/incidents/{t['number']}").get_json()
    assert detail["description"] == "line1\nline2"


# ---- assignment -------------------------------------------------------------------

def test_assign_and_reassign_with_history(as_engineer, users):
    num = new_ticket(as_engineer).get_json()["number"]
    t = as_engineer.post(f"/api/incidents/{num}/assign", {"assignee_id": users["eng1"]}).get_json()
    assert t["status"] == "Assigned" and t["assignee"]["username"] == "eng1"
    assert t["assignee"]["email"] == "erin@example.com"  # staff see engineer contact details

    t = as_engineer.post(f"/api/incidents/{num}/assign", {"assignee_id": users["eng2"]}).get_json()
    assert t["assignee"]["username"] == "eng2"
    hist = t["assignment_history"]
    assert [(h["from"], h["to"]) for h in hist] == [(None, "Erin Engineer"), ("Erin Engineer", "Omar Oncall")]
    assert all(h["by"] == "Erin Engineer" for h in hist)

    r = as_engineer.post(f"/api/incidents/{num}/assign", {"assignee_id": users["eng2"]})
    assert r.status_code == 400  # already assigned to that engineer
    r = as_engineer.post(f"/api/incidents/{num}/assign", {"assignee_id": None})
    assert r.status_code == 400  # Assigned tickets need an assignee


def test_cannot_assign_inactive_engineer(as_admin, users):
    num = new_ticket(as_admin).get_json()["number"]
    assert as_admin.send("PATCH", f"/api/users/{users['eng2']}", {"is_active": False}).status_code == 200
    r = as_admin.post(f"/api/incidents/{num}/assign", {"assignee_id": users["eng2"]})
    assert r.status_code == 400


# ---- status transitions -----------------------------------------------------------

def test_full_lifecycle_and_status_history(as_engineer, users):
    num = new_ticket(as_engineer).get_json()["number"]
    path = f"/api/incidents/{num}/status"

    assert as_engineer.post(path, {"status": "In Progress"}).status_code == 400  # needs assignee
    as_engineer.post(f"/api/incidents/{num}/assign", {"assignee_id": users["eng1"]})
    assert as_engineer.post(path, {"status": "In Progress"}).get_json()["status"] == "In Progress"

    assert as_engineer.post(path, {"status": "Pending"}).status_code == 400       # reason required
    assert as_engineer.post(path, {"status": "Pending", "note": "Waiting on vendor"}).status_code == 200
    assert as_engineer.post(path, {"status": "In Progress"}).status_code == 200

    assert as_engineer.post(path, {"status": "Resolved"}).status_code == 400      # notes required
    t = as_engineer.post(path, {"status": "Resolved", "root_cause": "Connection pool too small",
                                "resolution_notes": "Raised pool size to 50"}).get_json()
    assert t["status"] == "Resolved" and t["resolved_at"] and t["root_cause"] == "Connection pool too small"
    assert t["allowed_transitions"] == ["Closed", "Reopened"]

    t = as_engineer.post(path, {"status": "Closed", "note": "Verified with customer"}).get_json()
    assert t["status"] == "Closed" and t["closed_at"]
    # Closed tickets are read-only.
    assert as_engineer.post(f"/api/incidents/{num}/comments", {"body": "late note"}).status_code == 409
    assert as_engineer.send("PATCH", f"/api/incidents/{num}", {"priority": "P1"}).status_code == 409

    assert as_engineer.post(path, {"status": "Reopened"}).status_code == 400      # reason required
    t = as_engineer.post(path, {"status": "Reopened", "note": "Errors are back"}).get_json()
    assert t["status"] == "Reopened" and t["resolved_at"] is None and t["closed_at"] is None
    assert t["reopen_count"] == 1

    steps = [(h["from"], h["to"]) for h in t["status_history"]]
    assert steps == [(None, "Open"), ("Open", "Assigned"), ("Assigned", "In Progress"), ("In Progress", "Pending"),
                     ("Pending", "In Progress"), ("In Progress", "Resolved"), ("Resolved", "Closed"),
                     ("Closed", "Reopened")]
    assert t["status_history"][3]["note"] == "Waiting on vendor"


def test_invalid_transitions_rejected(as_engineer):
    num = new_ticket(as_engineer).get_json()["number"]
    path = f"/api/incidents/{num}/status"
    r = as_engineer.post(path, {"status": "Closed"})          # must be Resolved first (verification)
    assert r.status_code == 409 and "Allowed" in r.get_json()["error"]
    assert as_engineer.post(path, {"status": "Reopened", "note": "x"}).status_code == 409
    assert as_engineer.post(path, {"status": "Open"}).status_code == 400  # already Open
    assert as_engineer.post(path, {"status": "Done"}).status_code == 400  # unknown status


def test_priority_update_is_logged(as_engineer):
    num = new_ticket(as_engineer, priority="P3").get_json()["number"]
    t = as_engineer.send("PATCH", f"/api/incidents/{num}", {"priority": "P1"}).get_json()
    assert t["priority"] == "P1" and t["priority_label"] == "P1 - Critical"
    assert any("P3 to P1" in c["body"] for c in t["comments"])


# ---- investigation ---------------------------------------------------------------

def test_comments_rca_and_resolution_notes(as_engineer):
    num = new_ticket(as_engineer).get_json()["number"]
    t = as_engineer.post(f"/api/incidents/{num}/comments",
                         {"body": "Checked app logs: pool exhausted", "kind": "troubleshooting"}).get_json()
    assert t["comments"][-1]["body"] == "Checked app logs: pool exhausted"
    assert t["comments"][-1]["author"] == "Erin Engineer"
    assert as_engineer.post(f"/api/incidents/{num}/comments", {"body": "  "}).status_code == 400
    assert as_engineer.post(f"/api/incidents/{num}/comments", {"body": "x", "kind": "system"}).status_code == 400

    t = as_engineer.send("PUT", f"/api/incidents/{num}/investigation",
                         {"root_cause": "Leak in retry loop", "resolution_notes": "Patched retry"}).get_json()
    assert t["root_cause"] == "Leak in retry loop" and t["resolution_notes"] == "Patched retry"
    assert as_engineer.send("PUT", f"/api/incidents/{num}/investigation", {}).status_code == 400


# ---- authentication & authorization ------------------------------------------------

def test_public_read_only_access(client, users):
    api = Api(client)
    client.get("/incidents")  # creates a session + CSRF token for an anonymous visitor
    assert client.get("/incidents").status_code == 200
    assert client.get("/api/incidents").status_code == 200
    assert client.get("/api/incidents/stats").status_code == 200
    assert client.get("/incidents/report/download").status_code == 200
    for method, path, body in [("POST", "/api/incidents", {"title": "Anonymous ticket"}),
                               ("POST", "/api/incidents/1/assign", {"assignee_id": 1}),
                               ("POST", "/api/incidents/1/status", {"status": "Resolved"}),
                               ("POST", "/api/incidents/1/comments", {"body": "hi"}),
                               ("DELETE", "/api/incidents/1", None),
                               ("POST", "/api/users", {"username": "x"})]:
        assert api.send(method, path, body).status_code == 401, path
    meta = client.get("/api/incidents/meta").get_json()
    assert meta["user"] is None
    assert all("email" not in e for e in meta["engineers"])  # no contact details for the public


SECRETS = ("SECRET-COMMENT", "SECRET-RCA", "SECRET-FIX", "SECRET-PENDING-NOTE", "erin@example.com")


def _ticket_with_troubleshooting(users):
    with db.session_scope() as s:
        actor = s.get(service.User, users["eng1"])
        t = service.create_ticket(s, {"title": "Public visibility test", "description": "Public summary",
                                      "assignee_id": users["eng1"]}, actor)
        service.add_comment(s, t, "SECRET-COMMENT: db password rotated on host x", actor)
        service.change_status(s, t, "Pending", actor, note="SECRET-PENDING-NOTE")
        service.change_status(s, t, "Resolved", actor, root_cause="SECRET-RCA", resolution_notes="SECRET-FIX")


def test_public_cannot_see_troubleshooting_details(client, users):
    _ticket_with_troubleshooting(users)
    responses = [client.get(p) for p in ("/api/incidents/INC0001", "/api/incidents", "/api/incidents/stats",
                                         "/api/incidents/meta", "/incidents/report/download", "/incidents")]
    for r in responses:
        assert r.status_code == 200
        body = r.get_data(as_text=True)
        for secret in SECRETS + ('"username"',):
            assert secret not in body, (r.request.path, secret)

    detail = responses[0].get_json()
    assert detail["restricted"] is True
    for hidden in ("comments", "root_cause", "resolution_notes", "allowed_transitions"):
        assert hidden not in detail
    assert detail["description"] == "Public summary"
    assert detail["assignee"] == {"id": users["eng1"], "full_name": "Erin Engineer", "role": "engineer"}
    assert [h["to"] for h in detail["status_history"]] == ["Open", "Assigned", "Pending", "Resolved"]
    assert all(h["note"] is None for h in detail["status_history"])
    assert "Root cause and resolution details are available to signed-in" in responses[4].get_data(as_text=True)


def test_staff_see_troubleshooting_details(client, users):
    _ticket_with_troubleshooting(users)
    login(client, "eng2")
    detail = client.get("/api/incidents/INC0001").get_json()
    assert detail["restricted"] is False
    assert detail["root_cause"] == "SECRET-RCA" and detail["resolution_notes"] == "SECRET-FIX"
    assert any("SECRET-COMMENT" in c["body"] for c in detail["comments"])
    assert detail["assignee"]["email"] == "erin@example.com"
    report = client.get("/incidents/report/download").get_data(as_text=True)
    assert "SECRET-RCA" in report and "SECRET-FIX" in report


def test_csrf_required_for_changes(as_engineer):
    r = as_engineer.c.post("/api/incidents", json={"title": "No token ticket"})
    assert r.status_code == 400 and "CSRF" in r.get_json()["error"]
    r = as_engineer.c.post("/api/incidents", json={"title": "Bad token ticket"}, headers={"X-CSRF-Token": "forged"})
    assert r.status_code == 400


def test_engineer_cannot_delete_or_manage_users(as_engineer, users):
    num = new_ticket(as_engineer).get_json()["number"]
    assert as_engineer.send("DELETE", f"/api/incidents/{num}").status_code == 403
    assert as_engineer.post("/api/users", {"username": "newbie", "full_name": "New Person",
                                           "password": "Password1!"}).status_code == 403
    assert as_engineer.send("PATCH", f"/api/users/{users['eng2']}", {"role": "admin"}).status_code == 403


def test_admin_can_delete_and_create_users(as_admin):
    num = new_ticket(as_admin).get_json()["number"]
    assert as_admin.send("DELETE", f"/api/incidents/{num}").get_json() == {"deleted": num}
    assert as_admin.get(f"/api/incidents/{num}").status_code == 404

    r = as_admin.post("/api/users", {"username": "newbie", "full_name": "New Person", "password": "Password1!"})
    assert r.status_code == 201 and r.get_json()["role"] == "engineer"
    assert as_admin.post("/api/users", {"username": "newbie", "full_name": "Dup", "password": "Password1!"}).status_code == 409
    assert as_admin.post("/api/users", {"username": "a b", "full_name": "Bad", "password": "Password1!"}).status_code == 400
    assert as_admin.post("/api/users", {"username": "weak", "full_name": "Weak", "password": "password"}).status_code == 400


def test_login_logout_and_password_hashing(client, users):
    assert login(client, "eng1", "wrong-password1").status_code == 401
    assert login(client, "nobody", "whatever123").status_code == 401
    r = login(client, "ENG1")  # usernames are case-insensitive
    assert r.status_code == 302
    assert client.get("/api/incidents/meta").get_json()["user"]["username"] == "eng1"
    token = Api(client)._token()
    client.post("/logout", data={"csrf_token": token})
    assert client.get("/api/incidents/meta").get_json()["user"] is None

    with db.session_scope() as s:
        stored = s.get(service.User, users["eng1"]).password_hash
    assert "Str0ng-pass!" not in stored and stored.startswith(("scrypt:", "pbkdf2:"))


def test_login_throttling(client, users):
    for _ in range(5):
        assert login(client, "eng1", "wrong-password1").status_code == 401
    assert login(client, "eng1").status_code == 429  # locked even with the right password


def test_inactive_user_and_password_change_end_sessions(client, users):
    assert login(client, "eng2").status_code == 302
    with db.session_scope() as s:
        service.set_password(s.get(service.User, users["eng2"]), "An0ther-pass!")
    assert client.get("/api/incidents/meta").get_json()["user"] is None  # old session invalidated

    with db.session_scope() as s:
        s.get(service.User, users["eng2"]).is_active = False
    assert login(client, "eng2", "An0ther-pass!").status_code == 401


def test_open_redirect_blocked(client, users):
    token = __import__("conftest").csrf(client)
    r = client.post("/login", data={"username": "eng1", "password": "Str0ng-pass!", "csrf_token": token,
                                    "next": "//evil.example.com"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/incidents")


# ---- dashboard search / filters / stats / reports ------------------------------------

def test_search_and_filters(as_engineer, users):
    new_ticket(as_engineer, title="Disk full on db-01", category="Disk", priority="P1")
    new_ticket(as_engineer, title="Login page slow", category="Application", priority="P3",
               assignee_id=users["eng2"])
    new_ticket(as_engineer, title="Certificate renewal 100% done", category="Security", priority="P4")

    def count(qs):
        return as_engineer.get(f"/api/incidents?{qs}").get_json()["total"]

    assert count("") == 3
    assert count("priority=P1") == 1
    assert count("category=Application") == 1
    assert count("status=Assigned") == 1
    assert count("status=active") == 3
    assert count(f"assignee={users['eng2']}") == 1
    assert count("assignee=unassigned") == 2
    assert count("q=disk") == 1
    assert count("q=INC0002") == 1
    assert count("q=100%25") == 1          # literal % is escaped, not a wildcard
    assert count("q=%25") == 1
    assert as_engineer.get("/api/incidents?priority=P7").status_code == 400
    assert as_engineer.get("/api/incidents?limit=abc").status_code == 400


def test_stats_and_mttr(users):
    with db.session_scope() as s:
        actor = s.get(service.User, users["eng1"])
        for minutes, status in [(30, "Resolved"), (90, "Closed"), (None, "Open")]:
            t = service.create_ticket(s, {"title": f"Stats ticket {status}", "priority": "P2",
                                          "assignee_id": actor.id}, actor)
            if minutes:
                service.change_status(s, t, "Resolved", actor, resolution_notes="fixed")
                if status == "Closed":
                    service.change_status(s, t, "Closed", actor)
                t.created_at = utcnow() - timedelta(minutes=minutes)
                t.resolved_at = t.created_at + timedelta(minutes=minutes)
        st = service.stats(s)
    assert st["total"] == 3 and st["active"] == 1
    assert st["by_status"]["Resolved"] == 1 and st["by_status"]["Closed"] == 1 and st["by_status"]["Assigned"] == 1
    assert st["resolved_count"] == 2
    assert st["mttr_minutes"] == 60.0 and st["mttr_display"] == "1h 0m"
    assert len(st["resolution_history"]) == 2


def test_daily_incident_report_download(as_engineer, users):
    num = new_ticket(as_engineer, assignee_id=users["eng1"]).get_json()["number"]
    as_engineer.post(f"/api/incidents/{num}/status", {"status": "Resolved", "resolution_notes": "Restarted pool"})
    r = as_engineer.get("/incidents/report/download")
    assert r.status_code == 200
    assert "attachment" in r.headers["Content-Disposition"]
    body = r.get_data(as_text=True)
    assert "DAILY INCIDENT REPORT" in body and num in body and "Restarted pool" in body
    assert "Incidents created        : 1" in body and "Incidents resolved       : 1" in body
    assert as_engineer.get("/incidents/report/download?date=2026-02-30").status_code == 400
    assert as_engineer.get("/incidents/report/download?date=../../etc").status_code == 400
    old = as_engineer.get("/incidents/report/download?date=2020-01-01").get_data(as_text=True)
    assert "No incidents were created on this day." in old


# ---- persistence ----------------------------------------------------------------------

def test_tickets_persist_across_restart(db_url, as_engineer, users):
    num = new_ticket(as_engineer, assignee_id=users["eng1"]).get_json()["number"]
    as_engineer.post(f"/api/incidents/{num}/comments", {"body": "persist me"})

    # Read the database file with a brand-new engine, as a restarted process would.
    engine = create_engine(db.normalize_url(db_url))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT number, status FROM tickets")).all() == [(num, "Assigned")]
        assert conn.execute(text("SELECT body FROM ticket_comments WHERE kind='troubleshooting'")).scalar() == "persist me"
    engine.dispose()

    db.configure(db_url)  # reconnect the app as if it had restarted
    assert db.ensure_ready()
    with db.session_scope() as s:
        t = s.scalar(select(Ticket).where(Ticket.number == num))
        assert t.assignee.username == "eng1" and len(t.status_history) == 2
    assert as_engineer.get(f"/api/incidents/{num}").get_json()["comments"][-1]["body"] == "persist me"


def test_admin_bootstrap_from_environment(db_url, monkeypatch):
    import incidents
    from incidents.models import User

    with db.session_scope() as s:  # demo engineers exist, but no admin yet
        service.create_user(s, "demo.eng", "Demo Engineer", "Demo-pass1", "engineer")
    monkeypatch.setenv("ADMIN_USERNAME", "boss")
    monkeypatch.setenv("ADMIN_PASSWORD", "Boss-pass-123")
    with db.session_scope() as s:
        incidents._bootstrap_admin(s)
        incidents._bootstrap_admin(s)  # idempotent
    with db.session_scope() as s:
        admins = s.scalars(select(User).where(User.role == "admin")).all()
        assert [a.username for a in admins] == ["boss"]
        assert service.authenticate(s, "boss", "Boss-pass-123") is not None
