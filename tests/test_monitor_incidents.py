"""Automatic incidents driven by simulated metrics (no real load on the machine)."""

import threading

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

import app as app_module
import incidents
import monitor
from incidents import db, service
from incidents.models import Ticket

THRESHOLD = 80.0


def sample(cpu=10.0, ram=10.0, disk=10.0):
    return {"timestamp": "2026-12-12 10:00:00", "cpu": cpu, "ram": ram, "disk": disk}


def process(metrics):
    with db.session_scope() as s:
        return service.process_metrics(s, metrics, THRESHOLD)


def tickets():
    with db.session_scope() as s:
        return s.scalars(select(Ticket).order_by(Ticket.id)).unique().all()


def test_breach_creates_ticket(db_url):
    assert process(sample(cpu=85.0)) == [("created", "INC0001")]
    [t] = tickets()
    assert t.source == "monitor" and t.resource == "cpu" and t.category == "CPU"
    assert t.status == "Open" and t.priority == "P3" and t.created_by_id is None
    assert "85.0%" in t.title and "threshold of 80%" in t.description
    assert t.occurrence_count == 1 and t.peak_metric_value == 85.0


def test_no_ticket_below_threshold(db_url):
    assert process(sample(cpu=79.9, ram=50, disk=0)) == []
    assert tickets() == []


@pytest.mark.parametrize("value,priority", [(80.0, "P3"), (89.9, "P3"), (90.0, "P2"), (95.0, "P1"), (100.0, "P1")])
def test_priority_mapping(db_url, value, priority):
    process(sample(ram=value))
    [t] = tickets()
    assert t.priority == priority and t.category == "Memory"


def test_duplicate_prevention_and_update(db_url):
    process(sample(disk=82.0))
    for value in (83.0, 81.0, 84.5):
        assert process(sample(disk=value)) == [("updated", "INC0001")]
    [t] = tickets()
    assert t.occurrence_count == 4
    assert t.last_metric_value == 84.5 and t.peak_metric_value == 84.5
    assert t.status == "Open"


def test_each_resource_gets_its_own_ticket(db_url):
    actions = process(sample(cpu=90, ram=91, disk=92))
    assert sorted(a for a, _ in actions) == ["created"] * 3
    assert sorted(t.resource for t in tickets()) == ["cpu", "disk", "ram"]
    process(sample(cpu=90, ram=91, disk=92))
    assert len(tickets()) == 3


def test_priority_escalates_but_never_auto_downgrades(db_url):
    process(sample(cpu=82))
    process(sample(cpu=97))
    [t] = tickets()
    assert t.priority == "P1"
    process(sample(cpu=81))
    [t] = tickets()
    assert t.priority == "P1"
    with db.session_scope() as s:
        t = s.get(Ticket, t.id)
        assert any("escalated from P3 to P1" in c.body for c in t.comments)


def test_recovery_never_auto_resolves(db_url):
    process(sample(cpu=88))
    assert process(sample(cpu=20)) == [("recovered", "INC0001")]
    assert process(sample(cpu=20)) == []  # recovery noted only once
    [t] = tickets()
    assert t.status == "Open" and t.resolved_at is None and t.closed_at is None
    assert t.recovered_at is not None
    process(sample(cpu=86))  # breach again: same ticket, recovery flag cleared
    [t] = tickets()
    assert t.recovered_at is None and t.occurrence_count == 2


def test_assigned_ticket_keeps_engineer_status(db_url, users):
    process(sample(ram=85))
    with db.session_scope() as s:
        t = s.scalar(select(Ticket))
        actor = s.get(service.User, users["eng1"])
        service.assign_ticket(s, t, users["eng1"], actor)
        service.change_status(s, t, "In Progress", actor)
    process(sample(ram=87))
    [t] = tickets()
    assert t.status == "In Progress" and t.occurrence_count == 2


def test_breach_after_resolution_reopens(db_url, users):
    process(sample(disk=90))
    with db.session_scope() as s:
        t = s.scalar(select(Ticket))
        actor = s.get(service.User, users["eng1"])
        service.assign_ticket(s, t, users["eng1"], actor)
        service.change_status(s, t, "Resolved", actor, resolution_notes="Cleared temp files")
    assert process(sample(disk=91)) == [("reopened", "INC0001")]
    [t] = tickets()
    assert t.status == "Reopened" and t.resolved_at is None and t.reopen_count == 1
    with db.session_scope() as s:
        hist = s.get(Ticket, t.id).status_history
        assert (hist[-1].from_status, hist[-1].to_status, hist[-1].changed_by) == ("Resolved", "Reopened", "System Monitor")


def test_breach_after_closure_opens_new_ticket(db_url, users):
    process(sample(cpu=90))
    with db.session_scope() as s:
        t = s.scalar(select(Ticket))
        actor = s.get(service.User, users["eng1"])
        service.assign_ticket(s, t, users["eng1"], actor)
        service.change_status(s, t, "Resolved", actor, resolution_notes="Killed runaway job")
        service.change_status(s, t, "Closed", actor, note="Verified over 1 hour")
    assert process(sample(cpu=93)) == [("created", "INC0002")]
    old, new = tickets()
    assert old.status == "Closed" and old.dedup_key is None
    assert new.status == "Open" and new.dedup_key == "monitor:cpu"


def test_reopening_closed_ticket_does_not_duplicate_active(db_url, users):
    process(sample(cpu=90))
    with db.session_scope() as s:
        t = s.scalar(select(Ticket))
        actor = s.get(service.User, users["eng1"])
        service.assign_ticket(s, t, users["eng1"], actor)
        service.change_status(s, t, "Resolved", actor, resolution_notes="fix")
        service.change_status(s, t, "Closed", actor)
    process(sample(cpu=90))  # INC0002 is now the active cpu incident
    with db.session_scope() as s:
        t1 = s.scalar(select(Ticket).where(Ticket.number == "INC0001"))
        service.change_status(s, t1, "Reopened", s.get(service.User, users["eng1"]), note="customer report")
        assert t1.dedup_key is None  # INC0002 keeps the key: still only one active monitor ticket
    process(sample(cpu=91))
    with db.session_scope() as s:
        assert s.scalar(select(Ticket.occurrence_count).where(Ticket.number == "INC0002")) == 2


def test_database_enforces_one_active_ticket_per_resource(db_url):
    process(sample(cpu=90))
    with pytest.raises(IntegrityError):
        with db.session_scope() as s:
            s.add(Ticket(title="dup", category="CPU", priority="P3", source="monitor", resource="cpu",
                         dedup_key="monitor:cpu"))
            s.flush()


def test_concurrent_samples_do_not_duplicate(db_url):
    barrier = threading.Barrier(4)

    def worker():
        barrier.wait()
        incidents.handle_metrics(sample(ram=92))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    with db.session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Ticket)) == 1
        assert s.scalar(select(Ticket.occurrence_count)) == 4


def test_handle_metrics_never_raises(db_url):
    assert incidents.handle_metrics({"cpu": "garbage"}) == []
    assert incidents.handle_metrics({}) == []
    assert tickets() == []


def test_background_logger_creates_incident(db_url, tmp_path, monkeypatch):
    """Run one iteration of the real background loop with a simulated sample."""

    class OneShot(threading.Event):
        def wait(self, timeout=None):
            self.set()
            return True

    monkeypatch.setattr(app_module, "LOCK_FILE", str(tmp_path / "monitor.lock"))
    monkeypatch.setattr(app_module, "_stop_event", OneShot())
    monkeypatch.setattr(monitor, "record_metrics", lambda: sample(cpu=99.0))
    app_module.background_logger()
    [t] = tickets()
    assert t.resource == "cpu" and t.priority == "P1"


def test_background_logger_survives_db_outage(tmp_path, monkeypatch):
    """Monitoring keeps logging when the incident database is unreachable."""

    class OneShot(threading.Event):
        def wait(self, timeout=None):
            self.set()
            return True

    calls = []
    monkeypatch.setattr(app_module, "LOCK_FILE", str(tmp_path / "monitor.lock"))
    monkeypatch.setattr(app_module, "_stop_event", OneShot())
    monkeypatch.setattr(monitor, "record_metrics", lambda: calls.append(1) or sample(cpu=99.0))
    db.configure("postgresql://user:secret@127.0.0.1:1/nothing")  # nothing listens on port 1
    try:
        app_module.background_logger()
    finally:
        db.configure(f"sqlite:///{tmp_path / 'after.db'}")
    assert calls == [1]
