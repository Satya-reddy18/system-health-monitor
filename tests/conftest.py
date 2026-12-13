"""Shared fixtures. Each test gets its own temporary SQLite database.

The background monitor thread is disabled (MONITOR_DISABLED=1), so tests never
load the machine: automatic incidents are driven with simulated metrics.
"""

import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["MONITOR_DISABLED"] = "1"
os.environ["SECRET_KEY"] = "test-only-secret"
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "import.db")
for var in ("ADMIN_USERNAME", "ADMIN_PASSWORD", "SEED_DEMO_DATA", "ALERT_THRESHOLD", "RENDER",
            "GEMINI_API_KEY", "GOOGLE_API_KEY", "GEMINI_MODEL"):  # tests never call the real Gemini API
    os.environ.pop(var, None)

import pytest  # noqa: E402

import app as app_module  # noqa: E402
from incidents import auth, db, service  # noqa: E402
from incidents.models import Base  # noqa: E402

PASSWORD = "Str0ng-pass!"


@pytest.fixture()
def db_url(tmp_path):
    # Set TEST_DATABASE_URL to run the suite against PostgreSQL.
    # WARNING: every test drops all tables there, so use a throwaway database.
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'incidents.db'}"
    db.configure(url)
    Base.metadata.drop_all(db.get_engine())
    assert db.ensure_ready()
    auth._failures.clear()
    yield url
    db.Session.remove()


@pytest.fixture()
def users(db_url):
    with db.session_scope() as s:
        admin = service.create_user(s, "admin", "Ada Admin", PASSWORD, "admin", "admin@example.com")
        eng1 = service.create_user(s, "eng1", "Erin Engineer", PASSWORD, "engineer", "erin@example.com")
        eng2 = service.create_user(s, "eng2", "Omar Oncall", PASSWORD, "engineer")
        ids = {"admin": admin.id, "eng1": eng1.id, "eng2": eng2.id}
    return ids


@pytest.fixture()
def client(db_url):
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c


def csrf(client):
    """Fetch a page so the session has a CSRF token, then return it."""
    page = client.get("/login").get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)


def login(client, username, password=PASSWORD):
    token = csrf(client)
    return client.post("/login", data={"username": username, "password": password, "csrf_token": token})


class Api:
    """Small helper that sends JSON with the session's CSRF token."""

    def __init__(self, client):
        self.c = client

    def _token(self):
        with self.c.session_transaction() as sess:
            return sess.get("csrf") or ""

    def get(self, path, **kw):
        return self.c.get(path, **kw)

    def send(self, method, path, body=None):
        return self.c.open(path, method=method, json=body, headers={"X-CSRF-Token": self._token()})

    def post(self, path, body=None):
        return self.send("POST", path, body)


@pytest.fixture()
def as_engineer(client, users):
    assert login(client, "eng1").status_code == 302
    return Api(client)


@pytest.fixture()
def as_admin(client, users):
    assert login(client, "admin").status_code == 302
    return Api(client)
