"""Incident pages and JSON API (Flask blueprint).

Reading (dashboard, ticket list/detail, stats, reports) is public so the
read-only demo works without an account. Every change needs a signed-in
Support Engineer or Admin plus a CSRF token; deleting tickets and managing
users needs an Admin.
"""

from flask import Blueprint, Response, jsonify, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError, OperationalError

import monitor

from . import ai, auth, db, security, service
from .models import (CATEGORIES, PRIORITIES, ROLES, SECURITY_EVENT_TYPES, SECURITY_RESULTS, STATUSES, TRANSITIONS,
                     User)

bp = Blueprint("incidents", __name__)


@bp.before_request
def _guard():
    if request.method not in ("GET", "HEAD", "OPTIONS") and not auth.csrf_valid():
        try:
            user = auth.current_user()
        except Exception:  # database unavailable: still log the attempt as anonymous
            db.Session.rollback()
            user = None
        security.log_event("csrf_rejected", "denied", security.request_action(), user=user,
                           details="Missing or invalid CSRF token (HTTP 400)")
        if request.path.startswith("/api/"):
            return jsonify(error="Missing or invalid CSRF token. Reload the page and try again."), 400
        return render_template("login.html", error="Your session expired. Please try again.",
                               csrf_token=auth.csrf_token(), next_url="/incidents"), 400
    if not db.ensure_ready():
        if request.path.startswith("/api/"):
            return jsonify(error="Incident database is unavailable. Try again shortly."), 503
        return render_template("unavailable.html"), 503
    return None


@bp.errorhandler(service.ServiceError)
def _service_error(exc):
    db.Session.rollback()
    return jsonify(error=str(exc)), exc.status_code


@bp.errorhandler(IntegrityError)
def _integrity_error(_exc):
    db.Session.rollback()
    return jsonify(error="The change conflicts with existing data. Reload and try again."), 409


@bp.errorhandler(OperationalError)
def _db_error(_exc):
    db.Session.rollback()
    return jsonify(error="Incident database is unavailable. Try again shortly."), 503


def _json_body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise service.ValidationError("Request body must be a JSON object.")
    return data


def _commit_and_return(ticket, code=200):
    db.Session.commit()
    db.Session.refresh(ticket)
    return jsonify(ticket.to_dict(detail=True, private=True)), code


def _is_staff():
    return auth.current_user() is not None


# ---- pages -----------------------------------------------------------------------

@bp.route("/incidents")
def incidents_page():
    user = auth.current_user()
    return render_template("incidents.html", user=user, csrf_token=auth.csrf_token(),
                           threshold=int(monitor.THRESHOLD))


@bp.route("/login", methods=["GET", "POST"])
def login_page():
    next_url = request.values.get("next") or "/incidents"
    if not next_url.startswith("/") or next_url.startswith("//") or "\\" in next_url:
        next_url = "/incidents"  # only local redirects
    if request.method == "GET":
        if auth.current_user():
            return redirect(next_url)
        return render_template("login.html", csrf_token=auth.csrf_token(), next_url=next_url)

    username = request.form.get("username", "")[:64]
    password = request.form.get("password", "")  # never logged
    attempted = username.strip() or "(blank)"
    if auth.login_blocked(username):
        security.log_event("login_blocked", "locked", "Sign in", actor=attempted, target=attempted,
                           details="Attempt rejected while sign-in is locked (HTTP 429)")
        return render_template("login.html", error="Too many failed attempts. Try again in 15 minutes.",
                               csrf_token=auth.csrf_token(), next_url=next_url), 429
    user = service.authenticate(db.Session, username, password)
    if user is None:
        known = service.find_user(db.Session, username)
        reason = ("unknown username" if known is None
                  else "account is deactivated" if not known.is_active else "incorrect password")
        locked_now = auth.record_login_failure(username)
        security.log_event("login_failure", "failure", "Sign in", actor=attempted, target=attempted,
                           details=f"Sign-in failed: {reason}")
        if locked_now:
            security.log_event("account_locked", "locked", "Sign-in lockout", actor=attempted, target=attempted,
                               details=f"{auth.LOGIN_MAX_FAILURES} failed attempts; sign-in locked for "
                                       f"{auth.LOGIN_WINDOW_SECONDS // 60} minutes for this username and IP")
        return render_template("login.html", error="Invalid username or password.",
                               csrf_token=auth.csrf_token(), next_url=next_url), 401
    auth.clear_login_failures(username)
    auth.login_user(user)
    security.log_event("login_success", "success", "Sign in", user=user, target=user.username,
                       details=f"Signed in as {user.role}")
    return redirect(next_url)


@bp.route("/logout", methods=["POST"])
def logout():
    user = auth.current_user()
    auth.logout_user()
    if user is not None:
        security.log_event("logout", "success", "Sign out", user=user, target=user.username)
    return redirect(url_for("incidents.incidents_page"))


@bp.route("/incidents/report/download")
def download_incident_report():
    day = service.parse_day(request.args.get("date"))
    text = service.daily_report(db.Session, day, include_details=_is_staff())
    return Response(text, mimetype="text/plain", headers={
        "Content-Disposition": f'attachment; filename="incident_report_{day.isoformat()}.txt"'})


# ---- read-only API (public) ---------------------------------------------------------

@bp.route("/api/incidents/meta")
def api_meta():
    user = auth.current_user()
    return jsonify(
        statuses=list(STATUSES),
        transitions={k: list(v) for k, v in TRANSITIONS.items()},
        priorities=[{"code": k, "label": v} for k, v in PRIORITIES.items()],
        categories=list(CATEGORIES),
        roles=list(ROLES),
        engineers=[u.to_dict(private=user is not None) for u in service.list_engineers(db.Session)],
        user=user.to_dict(private=True) if user else None,
        threshold=monitor.THRESHOLD,
        ai=ai.public_config() if user else None,
    )


@bp.route("/api/incidents")
def api_list():
    rows, total = service.list_tickets(db.Session, request.args)
    return jsonify(total=total, items=[t.to_dict(private=_is_staff()) for t in rows])


@bp.route("/api/incidents/stats")
def api_stats():
    return jsonify(service.stats(db.Session))


@bp.route("/api/incidents/<ref>")
def api_detail(ref):
    ticket = service.get_ticket_by_ref(db.Session, ref)
    return jsonify(ticket.to_dict(detail=True, private=_is_staff()))


# ---- protected API ------------------------------------------------------------------

@bp.route("/api/incidents", methods=["POST"])
@auth.login_required
def api_create():
    ticket = service.create_ticket(db.Session, _json_body(), auth.current_user())
    return _commit_and_return(ticket, 201)


@bp.route("/api/incidents/<ref>", methods=["PATCH"])
@auth.login_required
def api_update(ref):
    ticket = service.get_ticket_by_ref(db.Session, ref)
    service.update_ticket(db.Session, ticket, _json_body(), auth.current_user())
    return _commit_and_return(ticket)


@bp.route("/api/incidents/<ref>", methods=["DELETE"])
@auth.admin_required
def api_delete(ref):
    ticket = service.get_ticket_by_ref(db.Session, ref)
    number = ticket.number
    service.delete_ticket(db.Session, ticket, auth.current_user())
    db.Session.commit()
    return jsonify(deleted=number)


@bp.route("/api/incidents/<ref>/assign", methods=["POST"])
@auth.login_required
def api_assign(ref):
    ticket = service.get_ticket_by_ref(db.Session, ref)
    service.assign_ticket(db.Session, ticket, _json_body().get("assignee_id"), auth.current_user())
    return _commit_and_return(ticket)


@bp.route("/api/incidents/<ref>/status", methods=["POST"])
@auth.login_required
def api_status(ref):
    data = _json_body()
    ticket = service.get_ticket_by_ref(db.Session, ref)
    service.change_status(db.Session, ticket, data.get("status"), auth.current_user(), note=data.get("note"),
                          resolution_notes=data.get("resolution_notes"), root_cause=data.get("root_cause"))
    return _commit_and_return(ticket)


@bp.route("/api/incidents/<ref>/comments", methods=["POST"])
@auth.login_required
def api_comment(ref):
    data = _json_body()
    ticket = service.get_ticket_by_ref(db.Session, ref)
    service.add_comment(db.Session, ticket, data.get("body"), auth.current_user(),
                        kind=data.get("kind", "troubleshooting"))
    return _commit_and_return(ticket, 201)


@bp.route("/api/incidents/<ref>/investigation", methods=["PUT"])
@auth.login_required
def api_investigation(ref):
    ticket = service.get_ticket_by_ref(db.Session, ref)
    service.update_investigation(db.Session, ticket, _json_body(), auth.current_user())
    return _commit_and_return(ticket)


@bp.route("/api/incidents/<ref>/ai-analysis", methods=["POST"])
@auth.login_required
def api_ai_analysis(ref):
    """Advisory AI analysis. Read-only: nothing is stored and the ticket is not changed."""
    user = auth.current_user()
    ticket = service.get_ticket_by_ref(db.Session, ref)
    number = ticket.number
    try:
        result = ai.analyze_ticket(ticket, user)
    except ai.AIError as exc:
        db.Session.rollback()
        detail = f" ({exc.diagnostic})" if exc.diagnostic else ""
        print(f"[ai] analysis of {number} by {user.username} failed: {exc.kind}{detail}", flush=True)
        response = jsonify(error=str(exc), kind=exc.kind)
        if exc.retry_after:
            response.headers["Retry-After"] = str(exc.retry_after)
        return response, exc.status_code
    db.Session.rollback()  # the analysis never writes; discard anything loaded
    print(f"[ai] analysis of {number} by {user.username} succeeded ({result['model']}, attempts={result['attempts']})", flush=True)
    return jsonify(result)


# ---- user management ------------------------------------------------------------------

@bp.route("/api/users")
@auth.login_required
def api_users():
    include_inactive = auth.current_user().is_admin
    return jsonify([u.to_dict(private=True) for u in service.list_engineers(db.Session, include_inactive)])


@bp.route("/api/users", methods=["POST"])
@auth.admin_required
def api_create_user():
    admin = auth.current_user()
    d = _json_body()
    requested = d.get("username") if isinstance(d.get("username"), str) else None
    try:
        user = service.create_user(db.Session, d.get("username"), d.get("full_name"), d.get("password"),
                                   d.get("role", "engineer"), d.get("email"))
        db.Session.commit()
    except service.ServiceError as exc:
        db.Session.rollback()
        security.log_event("user_created", "failure", "Create user", user=admin, target=requested,
                           details=f"Rejected: {exc}")
        raise
    security.log_event("user_created", "success", "Create user", user=admin, target=user.username,
                       details=f"Created {user.role} account")
    return jsonify(user.to_dict(private=True)), 201


def _log_user_changes(admin, user, before, data):
    """One security event per sensitive change. Values of passwords are never logged."""
    if before["is_active"] != user.is_active:
        kind = "user_activated" if user.is_active else "user_deactivated"
        security.log_event(kind, "success", "Activate user" if user.is_active else "Deactivate user",
                           user=admin, target=user.username)
    if before["role"] != user.role:
        security.log_event("role_changed", "success", "Change role", user=admin, target=user.username,
                           details=f"Role changed from {before['role']} to {user.role}")
    if data.get("password"):
        security.log_event("password_reset", "success", "Reset password", user=admin, target=user.username,
                           details="Password reset by administrator; existing sessions signed out")
    changed = [f for f in ("full_name", "email") if f in data and before[f] != getattr(user, f)]
    if changed:
        security.log_event("user_updated", "success", "Update user", user=admin, target=user.username,
                           details="Changed: " + ", ".join(changed))


@bp.route("/api/users/<int:user_id>", methods=["PATCH"])
@auth.admin_required
def api_update_user(user_id):
    admin = auth.current_user()
    user = db.Session.get(User, user_id)
    if user is None:
        raise service.NotFound("User not found.")
    data = _json_body()
    before = {"is_active": user.is_active, "role": user.role, "full_name": user.full_name, "email": user.email}
    target = user.username
    try:
        service.update_user(db.Session, user, data, admin)
        db.Session.commit()
    except service.ServiceError as exc:
        db.Session.rollback()
        fields = ", ".join(sorted(k for k in data if k in ("role", "is_active", "password", "full_name", "email")))
        security.log_event("user_updated", "failure", "Update user", user=admin, target=target,
                           details=f"Rejected change to [{fields}]: {exc}")
        raise
    _log_user_changes(admin, user, before, data)
    return jsonify(user.to_dict(private=True))


# ---- security log (admin only) ---------------------------------------------------------

@bp.route("/api/security-events")
@auth.admin_required
def api_security_events():
    rows, total = security.query_events(db.Session, request.args)
    return jsonify(total=total, items=[e.to_dict() for e in rows],
                   event_types=list(SECURITY_EVENT_TYPES), results=list(SECURITY_RESULTS))
