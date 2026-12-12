"""SQLAlchemy models for incident management.

All timestamps are stored as naive UTC datetimes (portable across SQLite and
PostgreSQL) and serialized with a trailing "Z".
"""

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


# ---- Domain constants -------------------------------------------------------

ROLES = ("admin", "engineer")

STATUSES = ("Open", "Assigned", "In Progress", "Pending", "Resolved", "Closed", "Reopened")
ACTIVE_STATUSES = ("Open", "Assigned", "In Progress", "Pending", "Reopened")

# Allowed status changes. Closed is reachable only from Resolved, so every
# incident is verified (resolved, then confirmed and closed) before closure.
TRANSITIONS = {
    "Open": ("Assigned", "In Progress", "Pending", "Resolved"),
    "Assigned": ("In Progress", "Pending", "Resolved"),
    "In Progress": ("Pending", "Resolved"),
    "Pending": ("In Progress", "Resolved"),
    "Resolved": ("Closed", "Reopened"),
    "Closed": ("Reopened",),
    "Reopened": ("Assigned", "In Progress", "Pending", "Resolved"),
}

PRIORITIES = {
    "P1": "Critical",
    "P2": "High",
    "P3": "Medium",
    "P4": "Low",
}

CATEGORIES = ("CPU", "Memory", "Disk", "Network", "Application", "Database", "Security", "Other")

COMMENT_KINDS = ("troubleshooting", "note", "system")

RESOURCES = {"cpu": ("CPU", "CPU"), "ram": ("RAM", "Memory"), "disk": ("Disk", "Disk")}  # key -> (label, category)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    role: Mapped[str] = mapped_column(String(16), default="engineer")
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    @property
    def is_admin(self):
        return self.role == "admin"

    def to_dict(self, private=False):
        data = {"id": self.id, "full_name": self.full_name, "role": self.role}
        if private:  # login names and contact details only for signed-in staff
            data.update(username=self.username, email=self.email, is_active=self.is_active)
        return data


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[str | None] = mapped_column(String(16), unique=True, index=True, nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(32), index=True)
    priority: Mapped[str] = mapped_column(String(2), index=True)
    status: Mapped[str] = mapped_column(String(16), index=True, default="Open")

    assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    # "manual" or "monitor". Monitor tickets carry the resource and a dedup key.
    source: Mapped[str] = mapped_column(String(16), default="manual")
    resource: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Unique while the incident is not Closed (NULL otherwise): the database
    # itself refuses a second active ticket for the same resource issue.
    dedup_key: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    occurrence_count: Mapped[int] = mapped_column(Integer, default=0)
    last_detected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_metric_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    peak_metric_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Set when the metric drops back under the threshold; the ticket still stays
    # open until an engineer verifies and resolves it.
    recovered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    root_cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    reopen_count: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    assignee: Mapped["User | None"] = relationship(foreign_keys=[assignee_id], lazy="joined")
    created_by: Mapped["User | None"] = relationship(foreign_keys=[created_by_id], lazy="joined")
    comments: Mapped[list["Comment"]] = relationship(back_populates="ticket", cascade="all, delete-orphan",
                                                     order_by="Comment.id", passive_deletes=True)
    status_history: Mapped[list["StatusHistory"]] = relationship(cascade="all, delete-orphan",
                                                                 order_by="StatusHistory.id", passive_deletes=True)
    assignment_history: Mapped[list["AssignmentHistory"]] = relationship(cascade="all, delete-orphan",
                                                                         order_by="AssignmentHistory.id",
                                                                         passive_deletes=True)

    def to_dict(self, detail=False, private=False):
        data = {
            "id": self.id,
            "number": self.number,
            "title": self.title,
            "category": self.category,
            "priority": self.priority,
            "priority_label": f"{self.priority} - {PRIORITIES.get(self.priority, '')}",
            "status": self.status,
            "source": self.source,
            "resource": self.resource,
            "assignee": self.assignee.to_dict(private) if self.assignee else None,
            "created_by": self.created_by.full_name if self.created_by else ("System Monitor" if self.source == "monitor" else None),
            "occurrence_count": self.occurrence_count,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
            "resolved_at": iso(self.resolved_at),
            "closed_at": iso(self.closed_at),
        }
        if detail:
            data.update({
                "description": self.description,
                "reopen_count": self.reopen_count,
                "last_detected_at": iso(self.last_detected_at),
                "last_metric_value": self.last_metric_value,
                "peak_metric_value": self.peak_metric_value,
                "recovered_at": iso(self.recovered_at),
                "assignment_history": [h.to_dict() for h in self.assignment_history],
                "restricted": not private,
            })
            if private:
                # Troubleshooting details are for signed-in staff only.
                data.update({
                    "root_cause": self.root_cause,
                    "resolution_notes": self.resolution_notes,
                    "allowed_transitions": list(TRANSITIONS.get(self.status, ())),
                    "comments": [c.to_dict() for c in self.comments],
                    "status_history": [h.to_dict() for h in self.status_history],
                })
            else:
                # Public: the timeline of status changes, without the engineers' notes.
                data["status_history"] = [{**h.to_dict(), "note": None} for h in self.status_history]
        return data


class Comment(Base):
    """Troubleshooting comments, notes and system-generated activity entries."""

    __tablename__ = "ticket_comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    author_name: Mapped[str] = mapped_column(String(100))  # kept even if the user is removed
    kind: Mapped[str] = mapped_column(String(16), default="troubleshooting")
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    ticket: Mapped[Ticket] = relationship(back_populates="comments")

    def to_dict(self):
        return {"id": self.id, "author": self.author_name, "kind": self.kind,
                "body": self.body, "created_at": iso(self.created_at)}


class StatusHistory(Base):
    __tablename__ = "ticket_status_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    to_status: Mapped[str] = mapped_column(String(16))
    changed_by: Mapped[str] = mapped_column(String(100))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    def to_dict(self):
        return {"from": self.from_status, "to": self.to_status, "by": self.changed_by,
                "note": self.note, "at": iso(self.changed_at)}


class AssignmentHistory(Base):
    __tablename__ = "ticket_assignment_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    from_user: Mapped[str | None] = mapped_column(String(100), nullable=True)
    to_user: Mapped[str | None] = mapped_column(String(100), nullable=True)
    changed_by: Mapped[str] = mapped_column(String(100))
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    def to_dict(self):
        return {"from": self.from_user, "to": self.to_user, "by": self.changed_by, "at": iso(self.changed_at)}


# ---- Security event log --------------------------------------------------------

SECURITY_EVENT_TYPES = (
    "login_success", "login_failure", "account_locked", "login_blocked", "logout",
    "unauthorized_access", "permission_denied", "csrf_rejected",
    "user_created", "user_activated", "user_deactivated", "role_changed", "password_reset", "user_updated",
)
SECURITY_RESULTS = ("success", "failure", "denied", "locked")


class SecurityEvent(Base):
    """Append-only security audit record. Never holds passwords, tokens, cookies or keys."""

    __tablename__ = "security_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    event_type: Mapped[str] = mapped_column(String(32), index=True)
    result: Mapped[str] = mapped_column(String(16), index=True)
    actor: Mapped[str] = mapped_column(String(64), index=True)      # username, "anonymous", "system" or "cli"
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(200))                # what was attempted, e.g. "DELETE /api/incidents/INC0002"
    target: Mapped[str | None] = mapped_column(String(100), nullable=True)
    details: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def to_dict(self):
        return {"id": self.id, "timestamp": iso(self.created_at), "event_type": self.event_type,
                "result": self.result, "actor": self.actor, "action": self.action, "target": self.target,
                "details": self.details, "ip_address": self.ip_address}
