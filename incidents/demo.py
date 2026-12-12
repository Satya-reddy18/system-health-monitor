"""Sample tickets for a read-only public demo.

Demo engineers get random passwords that are never shown, so nobody can sign
in as them. Only runs on an empty ticket table.
"""

import secrets
from datetime import timedelta

from sqlalchemy import select

from . import security, service
from .models import StatusHistory, User, utcnow


def _engineer(s, username, full_name):
    user = s.scalar(select(User).where(User.username == username))
    if user is None:
        user = service.create_user(s, username, full_name, secrets.token_urlsafe(24) + "1!", "engineer")
        security.record(s, "user_created", "success", "Create demo engineer", actor="system", target=username,
                        details="Demo account with an unknown random password (cannot sign in)")
    return user


def _backdate(s, ticket, hours):
    """Shift a ticket and its history back in time so the demo shows realistic durations."""
    delta = timedelta(hours=hours)
    for attr in ("created_at", "updated_at", "resolved_at", "closed_at"):
        if getattr(ticket, attr):
            setattr(ticket, attr, getattr(ticket, attr) - delta)
    for h in s.scalars(select(StatusHistory).where(StatusHistory.ticket_id == ticket.id)):
        h.changed_at -= delta


def seed(s):
    alex = _engineer(s, "demo.alex", "Alex Morgan (demo)")
    sam = _engineer(s, "demo.sam", "Sam Lee (demo)")

    t1 = service.create_ticket(s, {"title": "Checkout API returning intermittent 502 errors",
                                   "description": "Customers report failed payments during peak hours.",
                                   "category": "Application", "priority": "P1", "assignee_id": alex.id}, alex)
    service.change_status(s, t1, "In Progress", alex)
    service.add_comment(s, t1, "Upstream timeouts visible in load balancer logs; checking worker pool.", alex)
    service.change_status(s, t1, "Resolved", alex,
                          root_cause="Worker pool exhausted after a config change halved max workers.",
                          resolution_notes="Restored worker count and added an alert on pool saturation.")
    service.change_status(s, t1, "Closed", sam, note="Verified: no 502s for 24 hours.")
    t1.resolved_at = t1.created_at + timedelta(minutes=95)
    t1.closed_at = t1.resolved_at + timedelta(hours=20)
    _backdate(s, t1, 30)

    t2 = service.create_ticket(s, {"title": "Nightly database backup job failed",
                                   "description": "Backup job exited with code 1 at 02:00.",
                                   "category": "Database", "priority": "P2", "assignee_id": sam.id}, sam)
    service.change_status(s, t2, "In Progress", sam)
    service.change_status(s, t2, "Resolved", sam, root_cause="Backup volume was full.",
                          resolution_notes="Rotated old backups and increased retention cleanup frequency.")
    t2.resolved_at = t2.created_at + timedelta(minutes=240)
    _backdate(s, t2, 8)

    t3 = service.create_ticket(s, {"title": "VPN users unable to reach internal wiki",
                                   "description": "Several remote users affected since 09:30.",
                                   "category": "Network", "priority": "P3", "assignee_id": alex.id}, alex)
    service.change_status(s, t3, "Pending", alex, note="Waiting for network team to confirm DNS change.")
    _backdate(s, t3, 3)

    service.create_ticket(s, {"title": "Request: rotate TLS certificate before expiry",
                              "description": "Certificate for the status page expires in 21 days.",
                              "category": "Security", "priority": "P4"}, sam)
    s.flush()
    return utcnow()
