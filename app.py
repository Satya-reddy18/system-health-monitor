"""Flask web dashboard for System Health Monitoring and Daily Task Automation."""

import os
import secrets
import threading
from datetime import timedelta

from flask import Flask, jsonify, render_template, send_file

import incidents
import monitor

LOG_INTERVAL_SECONDS = 60
LOCK_FILE = os.path.join(monitor.LOG_DIR, "monitor.lock")

app = Flask(__name__)

# ---- security configuration (secrets come only from the environment) ----
_secret = os.environ.get("SECRET_KEY")
if not _secret:
    _secret = secrets.token_hex(32)
    print("[app] SECRET_KEY not set: using a temporary key (sign-ins reset on restart). "
          "Set SECRET_KEY in the environment for production.")
_on_render = bool(os.environ.get("RENDER"))
app.config.update(
    SECRET_KEY=_secret,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "1" if _on_render else "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_CONTENT_LENGTH=64 * 1024,  # API payloads are small text
)
if _on_render or os.environ.get("TRUST_PROXY") == "1":
    # Render terminates TLS in one proxy hop; trust it for client IP / scheme.
    from werkzeug.middleware.proxy_fix import ProxyFix
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


@app.after_request
def _security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'self'; "
        "form-action 'self'; frame-ancestors 'none'")
    return response


incidents.init_app(app)

_stop_event = threading.Event()
_start_lock = threading.Lock()
_logger_thread = None


def _try_acquire_monitor_lock():
    """Try to take an exclusive, non-blocking OS lock on LOCK_FILE.

    Returns the open file (keep it open to hold the lock) or None if another
    process already holds it. The OS releases the lock automatically when the
    holding process exits, so a crashed worker never leaves a stale lock.
    """
    handle = open(LOCK_FILE, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def background_logger():
    """Record metrics and alerts every LOG_INTERVAL_SECONDS until the app stops.

    Only the process holding the monitor lock records samples, so running several
    Gunicorn workers (or app instances on the same disk) never duplicates entries.
    Processes without the lock stay on standby and take over if the holder exits.
    """
    lock_handle = None
    while not _stop_event.is_set():
        if lock_handle is None:
            lock_handle = _try_acquire_monitor_lock()
            if lock_handle is not None:
                print(f"[logger] pid {os.getpid()} is recording metrics every {LOG_INTERVAL_SECONDS}s")
        if lock_handle is not None:
            try:
                sample = monitor.record_metrics()
            except Exception as exc:  # keep the scheduler alive on unexpected errors
                print(f"[logger] failed to record metrics: {exc}")
            else:
                # Open/update incident tickets for threshold breaches (never raises).
                incidents.handle_metrics(sample)
        _stop_event.wait(LOG_INTERVAL_SECONDS)


def start_background_logger():
    """Start the background logger thread once per process (safe to call repeatedly)."""
    global _logger_thread
    with _start_lock:
        if _logger_thread is None or not _logger_thread.is_alive():
            _logger_thread = threading.Thread(target=background_logger, name="health-logger", daemon=True)
            _logger_thread.start()
    return _logger_thread


# Start monitoring at import time so it also runs when a WSGI server such as
# Gunicorn imports `app:app` (the __main__ block below is skipped in that case).
# MONITOR_DISABLED=1 skips it (used by the test suite).
if os.environ.get("MONITOR_DISABLED") != "1":
    start_background_logger()


@app.route("/")
def index():
    return render_template("index.html", threshold=int(monitor.THRESHOLD))


@app.route("/api/metrics")
def api_metrics():
    return jsonify(monitor.get_metrics())


@app.route("/api/logs")
def api_logs():
    return jsonify(monitor.read_recent_logs())


@app.route("/report/download")
def download_report():
    path = monitor.generate_daily_report()
    return send_file(path, as_attachment=True, mimetype="text/plain")


if __name__ == "__main__":
    print("System Health Monitor running at http://127.0.0.1:5000  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=5000, debug=False)
