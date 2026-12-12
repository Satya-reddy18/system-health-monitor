"""Session login, role checks, CSRF protection and login throttling."""

import hmac
import secrets
import threading
import time
from functools import wraps

from flask import g, jsonify, redirect, request, session, url_for

from . import db, security
from .models import User

LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 15 * 60
_failures = {}  # (ip, username) -> [timestamps]
_failures_lock = threading.Lock()


def _session_marker(user):
    # Changes whenever the password changes, which signs out other sessions.
    return user.password_hash[-16:]


def login_user(user):
    session.clear()  # fresh session on login (prevents session fixation)
    session["csrf"] = secrets.token_urlsafe(32)  # and a fresh CSRF token
    session["uid"] = user.id
    session["pwm"] = _session_marker(user)
    session.permanent = True


def logout_user():
    session.clear()


def current_user():
    if "user" in g:
        return g.user
    user = None
    uid = session.get("uid")
    if isinstance(uid, int):
        candidate = db.Session.get(User, uid)
        if candidate and candidate.is_active and hmac.compare_digest(
                session.get("pwm", ""), _session_marker(candidate)):
            user = candidate
        else:
            session.clear()
    g.user = user
    return user


def _wants_json():
    return request.path.startswith("/api/") or request.is_json


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            security.log_event("unauthorized_access", "denied", security.request_action(),
                               details="Sign-in required (HTTP 401)")
            if _wants_json():
                return jsonify(error="Sign in to perform this action."), 401
            return redirect(url_for("incidents.login_page", next=request.path))
        return view(*args, **kwargs)
    return wrapper


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user.is_admin:
            security.log_event("permission_denied", "denied", security.request_action(), user=user,
                               details=f"Administrator role required; user role is '{user.role}' (HTTP 403)")
            return jsonify(error="Administrator role required."), 403
        return view(*args, **kwargs)
    return wrapper


# ---- CSRF ---------------------------------------------------------------------

def csrf_token():
    token = session.get("csrf")
    if not token:
        token = session["csrf"] = secrets.token_urlsafe(32)
    return token


def csrf_valid():
    expected = session.get("csrf")
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token") or ""
    return bool(expected) and hmac.compare_digest(sent, expected)


# ---- login throttling -----------------------------------------------------------

def _key(username):
    return (request.remote_addr or "?", (username or "").strip().lower()[:64])


def login_blocked(username):
    now = time.monotonic()
    with _failures_lock:
        recent = [t for t in _failures.get(_key(username), []) if now - t < LOGIN_WINDOW_SECONDS]
        _failures[_key(username)] = recent
        return len(recent) >= LOGIN_MAX_FAILURES


def record_login_failure(username):
    """Count a failed sign-in. Returns True when this failure triggers the lockout."""
    now = time.monotonic()
    with _failures_lock:
        attempts = [t for t in _failures.get(_key(username), []) if now - t < LOGIN_WINDOW_SECONDS]
        attempts.append(now)
        _failures[_key(username)] = attempts
        if len(_failures) > 10000:  # bound memory under abuse
            _failures.clear()
        return len(attempts) == LOGIN_MAX_FAILURES


def clear_login_failures(username):
    with _failures_lock:
        _failures.pop(_key(username), None)
