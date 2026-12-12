"""Incident Management and Ticket Tracking module.

    init_app(app)            register routes, database and bootstrap hooks
    handle_metrics(metrics)  called by the background monitor after each sample
"""

import os

from . import db, security, service
from .models import Ticket

__all__ = ["init_app", "handle_metrics"]


@db.on_init
def _bootstrap_admin(s):
    """Create the first admin from ADMIN_USERNAME / ADMIN_PASSWORD when no admin account exists."""
    from sqlalchemy import func, select
    from .models import User

    if s.scalar(select(func.count()).select_from(User).where(User.role == "admin")):
        return
    username = os.environ.get("ADMIN_USERNAME", "").strip()
    password = os.environ.get("ADMIN_PASSWORD", "")
    if not username or not password:
        print("[incidents] no admin account yet; set ADMIN_USERNAME and ADMIN_PASSWORD (or run manage.py "
              "create-user) to enable editing. The dashboard is read-only until then.")
        return
    try:
        user = service.create_user(s, username, os.environ.get("ADMIN_FULL_NAME", "Administrator"), password, "admin")
        security.record(s, "user_created", "success", "Create initial admin", actor="system", target=user.username,
                        details="Bootstrapped from ADMIN_USERNAME/ADMIN_PASSWORD environment variables")
        print(f"[incidents] created initial admin account '{username}'")
    except service.ServiceError as exc:
        print(f"[incidents] could not create initial admin: {exc}")


@db.on_init
def _seed_demo(s):
    """Optionally load sample tickets for a public demo (SEED_DEMO_DATA=1, empty database only)."""
    from sqlalchemy import func, select

    if os.environ.get("SEED_DEMO_DATA") != "1" or s.scalar(select(func.count()).select_from(Ticket)):
        return
    from .demo import seed
    seed(s)
    print("[incidents] loaded demo tickets")


def init_app(app):
    from .routes import bp

    db.configure()
    app.register_blueprint(bp)

    @app.teardown_appcontext
    def _remove_session(_exc=None):
        db.Session.remove()

    db.ensure_ready()


def handle_metrics(metrics):
    """Create/update incidents for a metrics sample. Never raises into the monitor loop."""
    import monitor

    if not db.ensure_ready():
        return []
    try:
        with db.session_scope() as s:
            actions = service.process_metrics(s, metrics, monitor.THRESHOLD)
        for action, number in actions:
            if action != "updated":
                print(f"[incidents] {number} {action} by monitoring", flush=True)
        return actions
    except Exception as exc:
        print(f"[incidents] failed to process metrics: {type(exc).__name__}", flush=True)
        return []
