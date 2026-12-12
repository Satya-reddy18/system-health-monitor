"""Incident business rules: validation, tickets, status flow, monitor integration and reporting.

Every function takes an SQLAlchemy session and an `actor` (a User, or None for
the automated monitor). Callers commit; functions only flush.
"""

import re
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from .models import (ACTIVE_STATUSES, CATEGORIES, COMMENT_KINDS, PRIORITIES, RESOURCES, ROLES, STATUSES,
                     TRANSITIONS, AssignmentHistory, Comment, StatusHistory, Ticket, User, iso, utcnow)

SYSTEM_ACTOR = "System Monitor"
MAX_TITLE, MAX_TEXT, MAX_NOTE = 200, 5000, 2000
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Hash compared when a username does not exist, so response time doesn't reveal valid usernames.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


class ServiceError(Exception):
    status_code = 400


class ValidationError(ServiceError):
    pass


class NotFound(ServiceError):
    status_code = 404


class Forbidden(ServiceError):
    status_code = 403


class Conflict(ServiceError):
    status_code = 409


# ---- validation helpers ------------------------------------------------------

def clean_text(value, field, max_len, required=False, min_len=0):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text.")
    # Drop control characters except newline/tab, trim whitespace.
    value = "".join(ch for ch in value if ch in "\n\t" or ord(ch) >= 32).strip()
    if required and not value:
        raise ValidationError(f"{field} is required.")
    if value and len(value) < min_len:
        raise ValidationError(f"{field} must be at least {min_len} characters.")
    if len(value) > max_len:
        raise ValidationError(f"{field} must be at most {max_len} characters.")
    return value


def clean_choice(value, field, choices):
    if value not in choices:
        raise ValidationError(f"{field} must be one of: {', '.join(choices)}.")
    return value


def clean_id(value, field):
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a number.")
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} must be a number.") from None
    if value < 1:
        raise ValidationError(f"{field} must be a positive number.")
    return value


def parse_day(value):
    if value in (None, ""):
        return utcnow().date()
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise ValidationError("date must use the format YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError("date is not a valid calendar date.") from None


def _actor_name(actor):
    return actor.full_name if actor else SYSTEM_ACTOR


def _touch(ticket):
    ticket.updated_at = utcnow()


def _log_status(s, ticket, old, new, actor, note=None):
    s.add(StatusHistory(ticket_id=ticket.id, from_status=old, to_status=new,
                        changed_by=_actor_name(actor), note=note or None))


def _system_comment(s, ticket, body, actor=None):
    s.add(Comment(ticket_id=ticket.id, author_id=actor.id if actor else None,
                  author_name=_actor_name(actor), kind="system", body=body))


# ---- users -------------------------------------------------------------------

def create_user(s, username, full_name, password, role="engineer", email=None):
    username = clean_text(username, "Username", 32, required=True)
    if not USERNAME_RE.match(username):
        raise ValidationError("Username must be 3-32 characters: letters, digits, '.', '_' or '-'.")
    full_name = clean_text(full_name, "Full name", 100, required=True, min_len=2)
    role = clean_choice(role, "Role", ROLES)
    email = clean_text(email, "Email", 254) or None
    if email and not EMAIL_RE.match(email):
        raise ValidationError("Email address is not valid.")
    validate_password(password)
    if s.scalar(select(User.id).where(func.lower(User.username) == username.lower())):
        raise Conflict("That username is already taken.")
    user = User(username=username, full_name=full_name, role=role, email=email,
                password_hash=generate_password_hash(password))
    s.add(user)
    s.flush()
    return user


def validate_password(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        raise ValidationError("Password must be 8-128 characters.")
    if password.isalpha() or password.isdigit():
        raise ValidationError("Password must mix letters with digits or symbols.")


def set_password(user, password):
    validate_password(password)
    user.password_hash = generate_password_hash(password)


def find_user(s, username):
    """Case-insensitive lookup by username (None if not found or not a string)."""
    if not isinstance(username, str) or not username.strip():
        return None
    return s.scalar(select(User).where(func.lower(User.username) == username.strip().lower()[:64]))


def authenticate(s, username, password):
    """Return the active user for these credentials, or None."""
    if not isinstance(username, str) or not isinstance(password, str) or len(password) > 128:
        return None
    user = s.scalar(select(User).where(func.lower(User.username) == username.strip().lower()))
    if user is None:
        check_password_hash(_DUMMY_HASH, password)
        return None
    if not check_password_hash(user.password_hash, password) or not user.is_active:
        return None
    return user


def list_engineers(s, include_inactive=False):
    q = select(User).order_by(User.full_name)
    if not include_inactive:
        q = q.where(User.is_active.is_(True))
    return list(s.scalars(q))


def update_user(s, user, data, actor):
    if "full_name" in data:
        user.full_name = clean_text(data["full_name"], "Full name", 100, required=True, min_len=2)
    if "email" in data:
        email = clean_text(data["email"], "Email", 254) or None
        if email and not EMAIL_RE.match(email):
            raise ValidationError("Email address is not valid.")
        user.email = email
    if "role" in data:
        role = clean_choice(data["role"], "Role", ROLES)
        if user.id == actor.id and role != "admin":
            raise ValidationError("You cannot remove your own admin role.")
        user.role = role
    if "is_active" in data:
        if not isinstance(data["is_active"], bool):
            raise ValidationError("is_active must be true or false.")
        if user.id == actor.id and not data["is_active"]:
            raise ValidationError("You cannot deactivate your own account.")
        user.is_active = data["is_active"]
    if data.get("password"):
        set_password(user, data["password"])
    s.flush()
    return user


# ---- tickets -----------------------------------------------------------------

def get_ticket(s, ticket_id):
    ticket = s.get(Ticket, clean_id(ticket_id, "Ticket id"))
    if ticket is None:
        raise NotFound("Ticket not found.")
    return ticket


def get_ticket_by_ref(s, ref):
    """Accept a numeric id or an incident number such as INC0001."""
    if isinstance(ref, str) and ref.upper().startswith("INC"):
        ticket = s.scalar(select(Ticket).where(Ticket.number == ref.upper()))
        if ticket is None:
            raise NotFound("Ticket not found.")
        return ticket
    return get_ticket(s, ref)


def _resolve_assignee(s, assignee_id):
    if assignee_id in (None, "", 0):
        return None
    user = s.get(User, clean_id(assignee_id, "Assignee"))
    if user is None or not user.is_active:
        raise ValidationError("Assignee must be an active support engineer.")
    return user


def _assign_number(s, ticket):
    s.flush()  # obtain the primary key
    ticket.number = f"INC{ticket.id:04d}"


def create_ticket(s, data, actor, source="manual"):
    title = clean_text(data.get("title"), "Title", MAX_TITLE, required=True, min_len=5)
    description = clean_text(data.get("description"), "Description", MAX_TEXT)
    category = clean_choice(data.get("category", "Other"), "Category", CATEGORIES)
    priority = clean_choice(data.get("priority", "P3"), "Priority", tuple(PRIORITIES))
    assignee = _resolve_assignee(s, data.get("assignee_id"))

    now = utcnow()
    ticket = Ticket(title=title, description=description, category=category, priority=priority,
                    status="Open", source=source, created_by_id=actor.id if actor else None,
                    created_at=now, updated_at=now)
    s.add(ticket)
    _assign_number(s, ticket)
    _log_status(s, ticket, None, "Open", actor, "Ticket created")
    if assignee:
        _apply_assignment(s, ticket, assignee, actor)
    s.flush()
    return ticket


def update_ticket(s, ticket, data, actor):
    """Edit title/description/category/priority, logging priority changes."""
    if ticket.status == "Closed":
        raise Conflict("Closed tickets are read-only. Reopen the ticket first.")
    changed = False
    if "title" in data:
        ticket.title = clean_text(data["title"], "Title", MAX_TITLE, required=True, min_len=5)
        changed = True
    if "description" in data:
        ticket.description = clean_text(data["description"], "Description", MAX_TEXT)
        changed = True
    if "category" in data:
        ticket.category = clean_choice(data["category"], "Category", CATEGORIES)
        changed = True
    if "priority" in data:
        new = clean_choice(data["priority"], "Priority", tuple(PRIORITIES))
        if new != ticket.priority:
            _system_comment(s, ticket, f"Priority changed from {ticket.priority} to {new}.", actor)
            ticket.priority = new
        changed = True
    if not changed:
        raise ValidationError("Nothing to update.")
    _touch(ticket)
    s.flush()
    return ticket


def _apply_assignment(s, ticket, assignee, actor):
    old = ticket.assignee
    s.add(AssignmentHistory(ticket_id=ticket.id, from_user=old.full_name if old else None,
                            to_user=assignee.full_name if assignee else None, changed_by=_actor_name(actor)))
    ticket.assignee = assignee
    ticket.assignee_id = assignee.id if assignee else None
    if assignee and ticket.status in ("Open", "Reopened"):
        _log_status(s, ticket, ticket.status, "Assigned", actor, f"Assigned to {assignee.full_name}")
        ticket.status = "Assigned"
    _touch(ticket)


def assign_ticket(s, ticket, assignee_id, actor):
    if ticket.status == "Closed":
        raise Conflict("Closed tickets cannot be reassigned. Reopen the ticket first.")
    assignee = _resolve_assignee(s, assignee_id)
    if assignee is None and ticket.status in ("Assigned", "In Progress"):
        raise ValidationError("A ticket that is Assigned or In Progress needs an assignee.")
    if (assignee.id if assignee else None) == ticket.assignee_id:
        raise ValidationError("The ticket is already assigned to that engineer.")
    _apply_assignment(s, ticket, assignee, actor)
    s.flush()
    return ticket


def change_status(s, ticket, new_status, actor, note=None, resolution_notes=None, root_cause=None):
    new_status = clean_choice(new_status, "Status", STATUSES)
    note = clean_text(note, "Note", MAX_NOTE)
    old = ticket.status
    if new_status == old:
        raise ValidationError(f"Ticket is already {old}.")
    if new_status not in TRANSITIONS[old]:
        allowed = ", ".join(TRANSITIONS[old])
        raise Conflict(f"Cannot move a ticket from {old} to {new_status}. Allowed: {allowed}.")

    if new_status in ("Assigned", "In Progress") and ticket.assignee_id is None:
        raise ValidationError(f"Assign an engineer before moving the ticket to {new_status}.")
    if new_status == "Pending" and not note:
        raise ValidationError("Give a reason when setting a ticket to Pending.")
    if new_status == "Reopened" and not note:
        raise ValidationError("Give a reason for reopening the ticket.")

    if root_cause is not None:
        ticket.root_cause = clean_text(root_cause, "Root cause", MAX_TEXT) or ticket.root_cause
    if new_status == "Resolved":
        if resolution_notes is not None:
            ticket.resolution_notes = clean_text(resolution_notes, "Resolution notes", MAX_TEXT) or None
        if not ticket.resolution_notes:
            raise ValidationError("Resolution notes are required to resolve a ticket.")

    now = utcnow()
    if new_status == "Resolved":
        ticket.resolved_at = now
    elif new_status == "Closed":
        ticket.closed_at = now
        ticket.dedup_key = None  # a new breach after closure opens a fresh incident
    elif new_status == "Reopened":
        ticket.resolved_at = None
        ticket.closed_at = None
        ticket.reopen_count += 1
        if ticket.source == "monitor" and ticket.resource:
            key = f"monitor:{ticket.resource}"
            taken = s.scalar(select(Ticket.id).where(Ticket.dedup_key == key, Ticket.id != ticket.id))
            ticket.dedup_key = None if taken else key

    _log_status(s, ticket, old, new_status, actor, note)
    ticket.status = new_status
    _touch(ticket)
    s.flush()
    return ticket


def add_comment(s, ticket, body, actor, kind="troubleshooting"):
    body = clean_text(body, "Comment", MAX_TEXT, required=True)
    kind = clean_choice(kind, "Comment type", tuple(k for k in COMMENT_KINDS if k != "system"))
    if ticket.status == "Closed":
        raise Conflict("Closed tickets are read-only. Reopen the ticket first.")
    comment = Comment(ticket_id=ticket.id, author_id=actor.id, author_name=actor.full_name, kind=kind, body=body)
    s.add(comment)
    _touch(ticket)
    s.flush()
    return comment


def update_investigation(s, ticket, data, actor):
    """Record root cause analysis and/or resolution notes."""
    if ticket.status == "Closed":
        raise Conflict("Closed tickets are read-only. Reopen the ticket first.")
    if "root_cause" not in data and "resolution_notes" not in data:
        raise ValidationError("Provide root_cause and/or resolution_notes.")
    if "root_cause" in data:
        ticket.root_cause = clean_text(data["root_cause"], "Root cause", MAX_TEXT) or None
        _system_comment(s, ticket, "Root cause analysis updated.", actor)
    if "resolution_notes" in data:
        notes = clean_text(data["resolution_notes"], "Resolution notes", MAX_TEXT) or None
        if notes is None and ticket.status == "Resolved":
            raise ValidationError("A resolved ticket must keep its resolution notes.")
        ticket.resolution_notes = notes
        _system_comment(s, ticket, "Resolution notes updated.", actor)
    _touch(ticket)
    s.flush()
    return ticket


def delete_ticket(s, ticket, actor):
    if not actor or not actor.is_admin:
        raise Forbidden("Only administrators can delete tickets.")
    s.delete(ticket)
    s.flush()


def list_tickets(s, filters):
    q = select(Ticket)
    status = filters.get("status")
    if status:
        if status == "active":
            q = q.where(Ticket.status.in_(ACTIVE_STATUSES))
        else:
            q = q.where(Ticket.status == clean_choice(status, "Status", STATUSES))
    if filters.get("priority"):
        q = q.where(Ticket.priority == clean_choice(filters["priority"], "Priority", tuple(PRIORITIES)))
    if filters.get("category"):
        q = q.where(Ticket.category == clean_choice(filters["category"], "Category", CATEGORIES))
    if filters.get("source"):
        q = q.where(Ticket.source == clean_choice(filters["source"], "Source", ("manual", "monitor")))
    assignee = filters.get("assignee")
    if assignee:
        if assignee == "unassigned":
            q = q.where(Ticket.assignee_id.is_(None))
        else:
            q = q.where(Ticket.assignee_id == clean_id(assignee, "Assignee"))
    term = clean_text(filters.get("q"), "Search", 100)
    if term:
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        q = q.where(or_(Ticket.number.ilike(like, escape="\\"), Ticket.title.ilike(like, escape="\\"),
                        Ticket.description.ilike(like, escape="\\")))

    total = s.scalar(select(func.count()).select_from(q.subquery()))
    try:
        limit = min(max(int(filters.get("limit", 50)), 1), 200)
        offset = max(int(filters.get("offset", 0)), 0)
    except (TypeError, ValueError):
        raise ValidationError("limit and offset must be numbers.") from None
    rows = s.scalars(q.order_by(Ticket.id.desc()).limit(limit).offset(offset)).unique().all()
    return rows, total


# ---- monitor integration -----------------------------------------------------

def priority_for(value, threshold):
    """Map how far a metric is over the threshold to a priority."""
    if value >= max(95.0, threshold):
        return "P1"
    if value >= max(90.0, threshold):
        return "P2"
    return "P3"


def process_metrics(s, metrics, threshold):
    """Create or update monitor incidents for one metrics sample.

    * A breach with no active ticket for that resource creates one.
    * A continuing breach updates the existing ticket (count, last/peak value,
      priority escalation) instead of creating a duplicate.
    * A breach on a Resolved (not yet Closed) ticket reopens it, since the fix
      evidently did not hold.
    * Recovery never resolves or closes a ticket: it only adds a note for the
      engineer, who verifies and resolves it.

    Returns a list of (action, ticket_number) tuples.
    """
    actions = []
    now = utcnow()
    for key, (label, category) in RESOURCES.items():
        try:
            value = float(metrics[key])
        except (KeyError, TypeError, ValueError):
            continue
        dedup_key = f"monitor:{key}"
        ticket = s.scalar(select(Ticket).where(Ticket.dedup_key == dedup_key))

        if value < threshold:
            if ticket and ticket.status != "Resolved" and ticket.recovered_at is None and ticket.last_detected_at:
                ticket.recovered_at = now
                _system_comment(s, ticket, f"{label} usage back to {value:.1f}% (below {threshold:.0f}%). "
                                           "The incident stays open until an engineer verifies and resolves it.")
                _touch(ticket)
                actions.append(("recovered", ticket.number))
            continue

        if ticket is None:
            ticket = _create_monitor_ticket(s, key, label, category, value, threshold, now)
            if ticket is not None:
                actions.append(("created", ticket.number))
                continue
            ticket = s.scalar(select(Ticket).where(Ticket.dedup_key == dedup_key))  # lost a race
            if ticket is None:
                continue

        ticket.occurrence_count += 1
        ticket.last_detected_at = now
        ticket.last_metric_value = value
        ticket.peak_metric_value = max(ticket.peak_metric_value or 0.0, value)
        if ticket.recovered_at is not None:
            ticket.recovered_at = None
            _system_comment(s, ticket, f"{label} breach detected again at {value:.1f}%.")
        new_priority = priority_for(value, threshold)
        if new_priority < ticket.priority:  # "P1" < "P2": escalate only, never downgrade automatically
            _system_comment(s, ticket, f"Priority escalated from {ticket.priority} to {new_priority} "
                                       f"({label} reached {value:.1f}%).")
            ticket.priority = new_priority
        if ticket.status == "Resolved":
            note = f"{label} usage breached the threshold again at {value:.1f}% after resolution."
            ticket.resolved_at = None
            ticket.reopen_count += 1
            _log_status(s, ticket, "Resolved", "Reopened", None, note)
            ticket.status = "Reopened"
            actions.append(("reopened", ticket.number))
        else:
            actions.append(("updated", ticket.number))
        _touch(ticket)
    s.flush()
    return actions


def _create_monitor_ticket(s, key, label, category, value, threshold, now):
    description = (f"Automated alert: {label} usage reached {value:.1f}%, above the configured "
                   f"threshold of {threshold:.0f}%.\nDetected at {iso(now)}.\n\n"
                   "This incident updates automatically while the breach continues and is never closed "
                   "automatically. Investigate, record the root cause and resolve it after verification.")
    ticket = Ticket(title=f"High {label} usage detected ({value:.1f}%)", description=description,
                    category=category, priority=priority_for(value, threshold), status="Open",
                    source="monitor", resource=key, dedup_key=f"monitor:{key}", occurrence_count=1,
                    last_detected_at=now, last_metric_value=value, peak_metric_value=value,
                    created_at=now, updated_at=now)
    try:
        with s.begin_nested():  # savepoint: a concurrent insert of the same key fails cleanly
            s.add(ticket)
            _assign_number(s, ticket)
            _log_status(s, ticket, None, "Open", None, "Created automatically by threshold monitoring")
            s.flush()
    except IntegrityError:
        return None
    return ticket


# ---- statistics and reporting -----------------------------------------------

def _mttr_minutes(pairs):
    durations = [(resolved - created).total_seconds() / 60 for created, resolved in pairs if created and resolved]
    return round(sum(durations) / len(durations), 1) if durations else None


def format_duration(minutes):
    if minutes is None:
        return "n/a"
    minutes = int(round(minutes))
    days, rem = divmod(minutes, 1440)
    hours, mins = divmod(rem, 60)
    parts = ([f"{days}d"] if days else []) + ([f"{hours}h"] if hours or days else []) + [f"{mins}m"]
    return " ".join(parts)


def stats(s):
    by_status = dict(s.execute(select(Ticket.status, func.count()).group_by(Ticket.status)).all())
    by_priority = dict(s.execute(select(Ticket.priority, func.count())
                                 .where(Ticket.status.in_(ACTIVE_STATUSES)).group_by(Ticket.priority)).all())
    by_category = dict(s.execute(select(Ticket.category, func.count()).group_by(Ticket.category)).all())
    resolved_pairs = s.execute(select(Ticket.created_at, Ticket.resolved_at)
                               .where(Ticket.resolved_at.is_not(None))).all()
    mttr = _mttr_minutes(resolved_pairs)
    recent = s.scalars(select(Ticket).where(Ticket.resolved_at.is_not(None))
                       .order_by(Ticket.resolved_at.desc()).limit(10)).unique().all()
    return {
        "total": sum(by_status.values()),
        "by_status": {st: by_status.get(st, 0) for st in STATUSES},
        "active": sum(by_status.get(st, 0) for st in ACTIVE_STATUSES),
        "active_by_priority": {p: by_priority.get(p, 0) for p in PRIORITIES},
        "by_category": {c: by_category.get(c, 0) for c in CATEGORIES if by_category.get(c)},
        "resolved_count": len(resolved_pairs),
        "mttr_minutes": mttr,
        "mttr_display": format_duration(mttr),
        "resolution_history": [{
            "number": t.number, "title": t.title, "priority": t.priority, "status": t.status,
            "assignee": t.assignee.full_name if t.assignee else None,
            "created_at": iso(t.created_at), "resolved_at": iso(t.resolved_at),
            "time_to_resolve": format_duration((t.resolved_at - t.created_at).total_seconds() / 60),
        } for t in recent],
    }


def daily_report(s, day, include_details=True):
    """Return the plain-text incident report for one UTC day.

    include_details=False (public visitors) leaves out root cause and resolution notes.
    """
    start = datetime.combine(day, datetime.min.time())
    end = start + timedelta(days=1)

    created = s.scalars(select(Ticket).where(Ticket.created_at >= start, Ticket.created_at < end)
                        .order_by(Ticket.id)).unique().all()
    resolved = s.scalars(select(Ticket).where(Ticket.resolved_at >= start, Ticket.resolved_at < end)
                         .order_by(Ticket.resolved_at)).unique().all()
    closed_count = s.scalar(select(func.count()).select_from(Ticket)
                            .where(Ticket.closed_at >= start, Ticket.closed_at < end))
    backlog = s.scalar(select(func.count()).select_from(Ticket).where(Ticket.status.in_(ACTIVE_STATUSES)))
    overall = stats(s)
    day_mttr = _mttr_minutes([(t.created_at, t.resolved_at) for t in resolved])

    def who(t):
        return t.assignee.full_name if t.assignee else "Unassigned"

    out = [
        "=" * 72,
        "  DAILY INCIDENT REPORT",
        "=" * 72,
        f"Report date (UTC)        : {day.isoformat()}",
        f"Generated at (UTC)       : {iso(utcnow())}",
        "",
        f"Incidents created        : {len(created)}"
        f"  (automatic: {sum(t.source == 'monitor' for t in created)},"
        f" manual: {sum(t.source == 'manual' for t in created)})",
        f"Incidents resolved       : {len(resolved)}",
        f"Incidents closed         : {closed_count}",
        f"Active backlog (now)     : {backlog}",
        f"MTTR for this day        : {format_duration(day_mttr)}",
        f"MTTR all time            : {overall['mttr_display']}  (from {overall['resolved_count']} resolved incidents)",
        "",
        "Active incidents by priority:",
    ]
    for p, label in PRIORITIES.items():
        out.append(f"  {p} - {label:<10}: {overall['active_by_priority'][p]}")

    out += ["", "-" * 72, "INCIDENTS CREATED", "-" * 72]
    if created:
        out.append(f"{'Number':<9}{'Pri':<5}{'Status':<13}{'Category':<12}{'Assignee':<20}Title")
        for t in created:
            out.append(f"{t.number:<9}{t.priority:<5}{t.status:<13}{t.category:<12}{who(t)[:19]:<20}{t.title[:60]}")
    else:
        out.append("No incidents were created on this day.")

    out += ["", "-" * 72, "RESOLUTION HISTORY", "-" * 72]
    if resolved:
        for t in resolved:
            ttr = format_duration((t.resolved_at - t.created_at).total_seconds() / 60)
            out.append(f"{t.number}  {t.priority}  resolved {iso(t.resolved_at)}  assignee: {who(t)}  (time to resolve {ttr})")
            out.append(f"    Title      : {t.title[:100]}")
            if include_details and t.root_cause:
                out.append(f"    Root cause : {t.root_cause[:300]}")
            if include_details and t.resolution_notes:
                out.append(f"    Resolution : {t.resolution_notes[:300]}")
        if not include_details:
            out += ["", "Root cause and resolution details are available to signed-in support staff."]
    else:
        out.append("No incidents were resolved on this day.")
    out.append("=" * 72)
    return "\n".join(out) + "\n"
