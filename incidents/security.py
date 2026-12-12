"""Security event logging.

Events go to the `security_events` table (viewable by admins only) and to the
"security" logger on stdout, so they also appear in Render's log stream.

What is recorded: timestamp, event type, result, actor, action, target, a short
details text and the client IP. What is NEVER recorded: passwords, session
cookies, CSRF tokens, secret keys, request bodies or query strings. Every
caller passes plain descriptive text; fields are sanitized and truncated here.
"""

import logging
import sys
from datetime import datetime, timedelta

from flask import has_request_context, request
from sqlalchemy import func, or_, select

from . import db
from .models import SECURITY_EVENT_TYPES, SECURITY_RESULTS, SecurityEvent, utcnow

logger = logging.getLogger("security")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("[security] %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def _clean(value, limit):
    """Strip control characters (prevents forged log lines) and truncate."""
    if value is None:
        return None
    text = "".join(ch if ch.isprintable() else " " for ch in str(value)).strip()
    return text[:limit] or None


def _request_ip():
    return _clean(request.remote_addr, 64) if has_request_context() else None


def actor_of(user):
    return (user.username, user.id) if user is not None else ("anonymous", None)


def record(session, event_type, result, action, actor="anonymous", actor_id=None, target=None, details=None):
    """Add an event to `session` (the caller commits). Use inside an existing transaction."""
    assert event_type in SECURITY_EVENT_TYPES, event_type
    assert result in SECURITY_RESULTS, result
    event = SecurityEvent(created_at=utcnow(), event_type=event_type, result=result,
                          actor=_clean(actor, 64) or "anonymous", actor_id=actor_id,
                          action=_clean(action, 200) or event_type, target=_clean(target, 100),
                          details=_clean(details, 500), ip_address=_request_ip())
    session.add(event)
    logger.info("event=%s result=%s actor=%s action=%r target=%r ip=%s details=%r",
                event.event_type, event.result, event.actor, event.action, event.target,
                event.ip_address, event.details)
    return event


def log_event(event_type, result, action, user=None, actor=None, target=None, details=None):
    """Record an event during a web request and commit it immediately.

    Call only when the request session has no pending changes (before the view
    runs, after a commit, or after a rollback). Never raises: a logging failure
    must not break sign-in or the API.
    """
    name, uid = actor_of(user)
    if actor is not None:
        name = actor
    try:
        if not db.ensure_ready():
            logger.warning("event=%s not stored: database unavailable", event_type)
            return
        record(db.Session, event_type, result, action, name, uid, target, details)
        db.Session.commit()
    except Exception as exc:  # pragma: no cover - defensive
        db.Session.rollback()
        logger.error("failed to store security event %s: %s", event_type, type(exc).__name__)


def request_action():
    """Method and path only: no query string, body or headers."""
    return f"{request.method} {request.path}" if has_request_context() else "-"


def query_events(s, filters):
    """Filter/search security events for the admin view."""
    from .service import ValidationError, clean_choice, clean_text, parse_day

    q = select(SecurityEvent)
    if filters.get("event_type"):
        q = q.where(SecurityEvent.event_type == clean_choice(filters["event_type"], "Event type", SECURITY_EVENT_TYPES))
    if filters.get("result"):
        q = q.where(SecurityEvent.result == clean_choice(filters["result"], "Result", SECURITY_RESULTS))
    actor = clean_text(filters.get("actor"), "Actor", 64)
    if actor:
        q = q.where(func.lower(SecurityEvent.actor) == actor.lower())
    if filters.get("date_from"):
        start = datetime.combine(parse_day(filters["date_from"]), datetime.min.time())
        q = q.where(SecurityEvent.created_at >= start)
    if filters.get("date_to"):
        end = datetime.combine(parse_day(filters["date_to"]), datetime.min.time()) + timedelta(days=1)
        q = q.where(SecurityEvent.created_at < end)
    term = clean_text(filters.get("q"), "Search", 100)
    if term:
        like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        q = q.where(or_(*(col.ilike(like, escape="\\") for col in (
            SecurityEvent.actor, SecurityEvent.action, SecurityEvent.target,
            SecurityEvent.details, SecurityEvent.ip_address))))
    total = s.scalar(select(func.count()).select_from(q.subquery()))
    try:
        limit = min(max(int(filters.get("limit", 50)), 1), 200)
        offset = max(int(filters.get("offset", 0)), 0)
    except (TypeError, ValueError):
        raise ValidationError("limit and offset must be numbers.") from None
    rows = s.scalars(q.order_by(SecurityEvent.id.desc()).limit(limit).offset(offset)).all()
    return rows, total
