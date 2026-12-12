"""Database engine and session handling.

The connection string comes from the DATABASE_URL environment variable:

* not set           -> SQLite file at instance/incidents.db (local development)
* postgres://...    -> PostgreSQL through the psycopg (v3) driver (Render, Neon, ...)

Credentials are never hardcoded: they live only in DATABASE_URL.
"""

import os
import threading
import time
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import scoped_session, sessionmaker

from .models import Base

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SQLITE_PATH = os.path.join(BASE_DIR, "instance", "incidents.db")

_engine = None
_factory = sessionmaker(expire_on_commit=False)
# One session per thread for web requests; removed after every request.
Session = scoped_session(_factory)

_ready = False
_init_lock = threading.Lock()
_last_attempt = 0.0
_RETRY_SECONDS = 15
_init_hooks = []


def normalize_url(url):
    """Return a SQLAlchemy URL, mapping postgres:// URLs to the psycopg v3 driver."""
    url = (url or "").strip()
    if not url:
        os.makedirs(os.path.dirname(DEFAULT_SQLITE_PATH), exist_ok=True)
        return f"sqlite:///{DEFAULT_SQLITE_PATH}"
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def safe_url_description(url):
    """Describe a database URL without its username or password (for logs)."""
    if url.startswith("sqlite"):
        return "SQLite"
    host = url.split("@")[-1].split("/")[0].split(":")[0]
    return f"PostgreSQL ({host})" if url.startswith("postgresql") else "external database"


def configure(url=None):
    """Create the engine. Call once at startup (tests may call it again)."""
    global _engine, _ready, _last_attempt
    url = normalize_url(url if url is not None else os.environ.get("DATABASE_URL"))
    if _engine is not None:
        Session.remove()
        _engine.dispose()

    if url.startswith("sqlite"):
        engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            if ":memory:" not in url:
                cur.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer
            cur.close()
    else:
        engine = create_engine(url, pool_pre_ping=True, pool_recycle=280, pool_size=5, max_overflow=5)

    _engine = engine
    _factory.configure(bind=engine)
    _ready = False
    _last_attempt = 0.0
    print(f"[incidents] database: {safe_url_description(url)}")
    return engine


def get_engine():
    return _engine


def on_init(func):
    """Register a function(session) to run once after tables are created."""
    _init_hooks.append(func)
    return func


def ensure_ready():
    """Create tables (once) and run init hooks. Returns True when the DB is usable.

    If the database is unreachable the app keeps serving the monitoring pages;
    the incident module retries at most every _RETRY_SECONDS.
    """
    global _ready, _last_attempt
    if _ready:
        return True
    with _init_lock:
        if _ready:
            return True
        if time.monotonic() - _last_attempt < _RETRY_SECONDS and _last_attempt:
            return False
        _last_attempt = time.monotonic()
        try:
            Base.metadata.create_all(_engine)
            with session_scope() as s:
                for hook in _init_hooks:
                    hook(s)
            _ready = True
        except Exception as exc:  # do not take the whole site down
            print(f"[incidents] database not available yet: {type(exc).__name__}")
        return _ready


@contextmanager
def session_scope():
    """Independent session for background work; commits or rolls back."""
    s = _factory()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
