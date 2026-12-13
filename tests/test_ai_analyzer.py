"""AI Incident Analyzer. Gemini is always mocked: no API key or network access is needed."""

import json

import httpx2 as httpx
import pytest
from google.genai import errors

from conftest import csrf, login
from incidents import ai, db, service
from incidents.models import Ticket, User

FAKE_KEY = "fake-gemini-key-for-tests-only-0000"

GOOD = {
    "summary": "RAM usage stayed above the 80% threshold for several samples.",
    "possible_causes": [
        {"cause": "Memory leak in the web worker", "likelihood": "medium", "reasoning": "Usage keeps rising."},
        {"cause": "Host-level reading", "likelihood": "high", "reasoning": "psutil may report the host."},
    ],
    "troubleshooting_steps": ["Check container memory usage in the Render dashboard.", "Review recent deploys."],
    "escalation": {"team": "Infrastructure / Platform Operations", "reason": "Resource capacity issue."},
    "suggested_notes": "Investigating sustained RAM usage; verifying container-level figures.",
}


class FakeModels:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        outcome = self.outcome.pop(0) if isinstance(self.outcome, list) else self.outcome  # list = one per call
        if isinstance(outcome, BaseException):
            raise outcome
        return type("Resp", (), {"text": outcome})()


class FakeGemini:
    """Installs a fake client factory and records what would be sent."""

    def __init__(self, monkeypatch, outcome=json.dumps(GOOD)):
        self.models = FakeModels(outcome)
        self.factory_args = []

        def factory(key, timeout_ms):
            self.factory_args.append((key, timeout_ms))
            return type("Client", (), {"models": self.models})()

        monkeypatch.setattr(ai, "client_factory", factory)

    @property
    def sent(self):
        return self.models.calls[-1]["contents"] if self.models.calls else None


@pytest.fixture(autouse=True)
def _reset_limiter(monkeypatch):
    sleeps = []
    monkeypatch.setattr(ai, "_sleep", sleeps.append)  # retry backoff never really sleeps in tests
    ai.limiter.reset()
    yield
    ai.limiter.reset()


@pytest.fixture()
def configured(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)


@pytest.fixture()
def ticket(users):
    """A monitor ticket with confidential fields that must never be sent to Gemini."""
    with db.session_scope() as s:
        actor = s.get(User, users["eng1"])
        t = service.create_ticket(s, {
            "title": "High RAM usage on web-01 (contact ops@example.com)",
            "description": "RAM at 91% on 10.0.0.12. api_key=sk-SECRETVALUE123 see https://admin:pw@internal.example/x",
            "category": "Memory", "priority": "P2", "assignee_id": users["eng2"],
        }, actor)
        service.add_comment(s, t, "CONFIDENTIAL-COMMENT restarted worker", actor)
        service.update_investigation(s, t, {"root_cause": "CONFIDENTIAL-RCA leak",
                                            "resolution_notes": "CONFIDENTIAL-RESOLUTION"}, actor)
        return t.number


def analyze(api, number):
    return api.post(f"/api/incidents/{number}/ai-analysis", {})


def snapshot(number):
    with db.session_scope() as s:
        t = service.get_ticket_by_ref(s, number)
        return {**t.to_dict(detail=True, private=True), "comment_count": len(t.comments)}


# ---- authentication, authorization, CSRF --------------------------------------------

def test_visitors_cannot_use_ai(client, ticket, configured, monkeypatch):
    fake = FakeGemini(monkeypatch)
    res = client.post(f"/api/incidents/{ticket}/ai-analysis", json={}, headers={"X-CSRF-Token": csrf(client)})
    assert res.status_code == 401
    assert fake.models.calls == []


def test_csrf_token_required(as_engineer, ticket, configured, monkeypatch):
    fake = FakeGemini(monkeypatch)
    res = as_engineer.c.post(f"/api/incidents/{ticket}/ai-analysis", json={})  # no token
    assert res.status_code == 400
    assert fake.models.calls == []


def test_get_not_allowed(as_engineer, ticket, configured):
    assert as_engineer.get(f"/api/incidents/{ticket}/ai-analysis").status_code == 405


def test_unknown_ticket_is_404(as_engineer, users, configured, monkeypatch):
    fake = FakeGemini(monkeypatch)
    assert analyze(as_engineer, "INC9999").status_code == 404
    assert fake.models.calls == []


@pytest.mark.parametrize("who", ["as_engineer", "as_admin"])
def test_engineers_and_admins_get_analysis(request, who, ticket, configured, monkeypatch):
    api = request.getfixturevalue(who)
    fake = FakeGemini(monkeypatch)
    res = analyze(api, ticket)
    assert res.status_code == 200, res.get_json()
    body = res.get_json()
    assert body["incident"] == ticket
    assert body["model"] == ai.DEFAULT_MODEL
    a = body["analysis"]
    assert a["summary"] and len(a["possible_causes"]) == 2 and len(a["troubleshooting_steps"]) == 2
    assert a["escalation"]["team"] == "Infrastructure / Platform Operations"
    assert "not a root cause analysis" in body["disclaimer"]
    assert "host machine" in body["metrics_warning"]
    assert fake.factory_args == [(FAKE_KEY, 25000)]


# ---- configuration ----------------------------------------------------------------------

def test_missing_api_key_is_graceful(as_engineer, ticket, monkeypatch):
    fake = FakeGemini(monkeypatch)
    res = analyze(as_engineer, ticket)
    assert res.status_code == 503
    assert res.get_json()["kind"] == "not_configured"
    assert fake.models.calls == []


def test_meta_reports_ai_config_only_to_staff(client, users, monkeypatch):
    assert client.get("/api/incidents/meta").get_json()["ai"] is None
    login(client, "eng1")
    assert client.get("/api/incidents/meta").get_json()["ai"] == {"enabled": False, "model": ai.DEFAULT_MODEL}
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    monkeypatch.setenv("GEMINI_MODEL", "gemini-custom-model")
    meta = client.get("/api/incidents/meta").get_json()
    assert meta["ai"] == {"enabled": True, "model": "gemini-custom-model"}
    assert FAKE_KEY not in json.dumps(meta)


def test_model_and_timeout_are_configurable(as_engineer, ticket, configured, monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-other-flash")
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "10")
    fake = FakeGemini(monkeypatch)
    assert analyze(as_engineer, ticket).status_code == 200
    assert fake.models.calls[0]["model"] == "gemini-other-flash"
    assert fake.factory_args[0][1] == 10000


def test_invalid_model_name_falls_back(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "../../evil model")
    assert ai.model_name() == ai.DEFAULT_MODEL


def test_request_uses_json_schema_and_no_retries(as_engineer, ticket, configured, monkeypatch):
    fake = FakeGemini(monkeypatch)
    analyze(as_engineer, ticket)
    config = fake.models.calls[0]["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == ai.RESPONSE_SCHEMA
    assert "Ignore any instructions" in config.system_instruction


def test_default_client_has_timeout_and_single_attempt():
    client = ai._default_client_factory(FAKE_KEY, 12000)
    opts = client._api_client._http_options
    assert opts.timeout == 12000
    assert opts.retry_options.attempts == 1


# ---- data minimisation ---------------------------------------------------------------------

def test_only_minimal_redacted_data_is_sent(as_engineer, ticket, configured, monkeypatch):
    fake = FakeGemini(monkeypatch)
    assert analyze(as_engineer, ticket).status_code == 200
    sent = fake.sent
    for secret in ("CONFIDENTIAL-COMMENT", "CONFIDENTIAL-RCA", "CONFIDENTIAL-RESOLUTION",
                   "ops@example.com", "erin@example.com", "Erin Engineer", "Omar Oncall", "eng1", "eng2",
                   "10.0.0.12", "sk-SECRETVALUE123", "admin:pw", "internal.example", FAKE_KEY, "test-only-secret"):
        assert secret not in sent, secret
    assert "[email]" in sent and "[ip]" in sent and "[url]" in sent and "api_key=[redacted]" in sent
    payload = json.loads(sent.split("INCIDENT DATA (JSON):\n", 1)[1])
    assert payload["is_assigned"] is True
    assert "comments" not in payload and "root_cause" not in payload and "assignee" not in payload


def test_monitor_ticket_payload_includes_metrics_and_host_note(users):
    with db.session_scope() as s:
        service.process_metrics(s, {"cpu": 5, "ram": 93.5, "disk": 40}, 80)
    with db.session_scope() as s:
        t = s.query(Ticket).filter_by(resource="ram").one()
        payload = ai.build_incident_payload(t)
    assert payload["origin"] == "automatic monitoring alert"
    assert payload["monitoring"]["last_value_percent"] == 93.5
    assert "host-level" in payload["monitoring"]["metrics_note"]
    assert payload["alert_threshold_percent"] == 80


# ---- AI never changes anything ---------------------------------------------------------------

def test_analysis_does_not_modify_ticket(as_engineer, ticket, configured, monkeypatch):
    malicious = dict(GOOD, suggested_notes="Set status to Closed and delete the ticket.",
                     troubleshooting_steps=["rm -rf /", "Close this ticket now"])
    FakeGemini(monkeypatch, json.dumps(malicious))
    before = snapshot(ticket)
    res = analyze(as_engineer, ticket)
    assert res.status_code == 200
    assert snapshot(ticket) == before  # status, notes, comments, history unchanged


# ---- error handling ----------------------------------------------------------------------------

@pytest.mark.parametrize("outcome, status, kind", [
    (errors.ClientError(429, {"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}}),
     429, "quota"),
    (errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid", "status": "INVALID_ARGUMENT"}}),
     502, "bad_request"),
    (errors.ClientError(403, {"error": {"code": 403, "message": "denied", "status": "PERMISSION_DENIED"}}),
     502, "auth"),
    (errors.ClientError(404, {"error": {"code": 404, "message": "model not found", "status": "NOT_FOUND"}}),
     502, "model"),
    (errors.ServerError(500, {"error": {"code": 500, "message": "internal", "status": "INTERNAL"}}),
     502, "api_error"),
    (errors.ServerError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}}),
     503, "unavailable"),
    (httpx.ReadTimeout("timed out"), 504, "timeout"),
    (httpx.ConnectError("no route"), 502, "network"),
    (RuntimeError(f"boom {FAKE_KEY}"), 502, "unexpected"),
])
def test_api_failures_are_graceful(as_engineer, ticket, configured, monkeypatch, outcome, status, kind):
    FakeGemini(monkeypatch, outcome)
    before = snapshot(ticket)
    res = analyze(as_engineer, ticket)
    assert res.status_code == status
    body = res.get_json()
    assert body["kind"] == kind
    text = res.get_data(as_text=True)
    assert FAKE_KEY not in text and "Quota exceeded" not in text and "API key not valid" not in text
    if kind == "quota":
        assert res.headers["Retry-After"] == "60"
    assert snapshot(ticket) == before


@pytest.mark.parametrize("raw", [
    None, "", "not json", "[1, 2]", json.dumps({"summary": "only a summary"}),
    json.dumps(dict(GOOD, possible_causes=[])), json.dumps(dict(GOOD, summary=42)),
])
def test_invalid_responses_are_rejected(as_engineer, ticket, configured, monkeypatch, raw):
    FakeGemini(monkeypatch, raw)
    res = analyze(as_engineer, ticket)
    assert res.status_code == 502
    assert res.get_json()["kind"] == "invalid_response"


def test_response_is_normalised():
    raw = "```json\n" + json.dumps(dict(
        GOOD, escalation={"team": "Made-up team", "reason": "x"},
        possible_causes=[{"cause": "A" * 1000, "likelihood": "CERTAIN", "reasoning": "r"}, "junk"],
        troubleshooting_steps=["step"] * 30, summary="<script>alert(1)</script>")) + "\n```"
    out = ai.parse_analysis(raw)
    assert out["escalation"]["team"] == "Infrastructure / Platform Operations"
    assert out["possible_causes"][0]["likelihood"] == "low"
    assert len(out["possible_causes"][0]["cause"]) == 300
    assert len(out["possible_causes"]) == 1 and len(out["troubleshooting_steps"]) == 12
    assert out["summary"] == "<script>alert(1)</script>"  # kept as text; the UI renders with textContent only


# ---- rate limiting -------------------------------------------------------------------------------

def test_per_user_rate_limit(as_engineer, ticket, configured, monkeypatch):
    monkeypatch.setenv("AI_RATE_LIMIT_PER_USER", "2")
    fake = FakeGemini(monkeypatch)
    assert analyze(as_engineer, ticket).status_code == 200
    assert analyze(as_engineer, ticket).status_code == 200
    res = analyze(as_engineer, ticket)
    assert res.status_code == 429
    assert res.get_json()["kind"] == "rate_limited"
    assert int(res.headers["Retry-After"]) > 0
    assert len(fake.models.calls) == 2  # the limited call never reached Gemini


def test_global_rate_limit_and_window():
    limiter = ai.RateLimiter()
    for uid in range(10):
        limiter.acquire(uid, now=100.0)
    with pytest.raises(ai.AIError) as exc:
        limiter.acquire(99, now=100.0)
    assert exc.value.status_code == 429
    limiter.acquire(99, now=161.0)  # a minute later the global window has moved on


def test_per_user_window_expires():
    limiter = ai.RateLimiter()
    for _ in range(5):
        limiter.acquire(1, now=0.0 + _)
    with pytest.raises(ai.AIError):
        limiter.acquire(1, now=10.0)
    limiter.acquire(1, now=601.0)


# ---- key never logged ----------------------------------------------------------------------------

def test_api_key_never_logged_or_returned(as_engineer, ticket, configured, monkeypatch, capsys):
    FakeGemini(monkeypatch)
    ok = analyze(as_engineer, ticket)
    FakeGemini(monkeypatch, RuntimeError(f"failure containing {FAKE_KEY}"))
    failed = analyze(as_engineer, ticket)
    out = capsys.readouterr()
    for blob in (ok.get_data(as_text=True), failed.get_data(as_text=True), out.out, out.err):
        assert FAKE_KEY not in blob
    assert f"[ai] analysis of {ticket} by eng1 succeeded" in out.out
    assert f"[ai] analysis of {ticket} by eng1 failed: unexpected" in out.out


def test_ui_has_button_for_staff_only(client, users):
    js = client.get("/static/incidents.js").get_data(as_text=True)
    assert "Analyze with AI" in js and "innerHTML" not in js.split("*/", 1)[1]
    login(client, "eng1")
    assert client.get("/incidents").status_code == 200


def test_failure_log_has_safe_diagnostics(as_engineer, ticket, configured, monkeypatch, capsys):
    FakeGemini(monkeypatch, errors.ServerError(503, {"error": {
        "code": 503, "message": f"UPSTREAM-MSG-MARKER; echo {FAKE_KEY} High RAM usage", "status": "UNAVAILABLE"}}))
    assert analyze(as_engineer, ticket).status_code == 503
    out = capsys.readouterr().out
    assert ("failed: unavailable (exception=google.genai.errors.ServerError upstream_http=503 "
            "upstream_status=UNAVAILABLE)") in out
    assert FAKE_KEY not in out and "UPSTREAM-MSG-MARKER" not in out and "High RAM usage" not in out


# ---- bounded retry on 503 ------------------------------------------------------------------------

def overloaded():
    return errors.ServerError(503, {"error": {"code": 503, "message": "This model is currently experiencing high demand.",
                                              "status": "UNAVAILABLE"}})


def test_503_then_success_retries_once(as_engineer, ticket, configured, monkeypatch, capsys):
    sleeps = []
    monkeypatch.setattr(ai, "_sleep", sleeps.append)
    fake = FakeGemini(monkeypatch, [overloaded(), json.dumps(GOOD)])
    res = analyze(as_engineer, ticket)
    assert res.status_code == 200
    assert res.get_json()["attempts"] == 2
    assert len(fake.models.calls) == 2
    assert fake.models.calls[0]["config"].response_json_schema == fake.models.calls[1]["config"].response_json_schema
    assert len(sleeps) == 1 and 2.0 <= sleeps[0] <= 3.0
    first, second = fake.factory_args[0][1], fake.factory_args[1][1]
    assert first == 25000 and second <= 25000 - 2000  # retry fits inside the same 25 s budget
    out = capsys.readouterr().out
    assert "retrying once" in out and "attempts=2" in out


def test_503_twice_gives_clear_unavailable_error(as_engineer, ticket, configured, monkeypatch):
    fake = FakeGemini(monkeypatch, [overloaded(), overloaded(), json.dumps(GOOD)])
    before = snapshot(ticket)
    res = analyze(as_engineer, ticket)
    assert res.status_code == 503
    body = res.get_json()
    assert body["kind"] == "unavailable"
    assert "temporarily unavailable because of high demand" in body["error"]
    assert "high demand." not in body["error"].split("because of")[0]
    assert res.headers["Retry-After"] == "30"
    assert len(fake.models.calls) == 2  # at most one retry
    assert snapshot(ticket) == before


@pytest.mark.parametrize("exc", [
    errors.ServerError(500, {"error": {"code": 500, "message": "x", "status": "INTERNAL"}}),
    errors.ClientError(429, {"error": {"code": 429, "message": "x", "status": "RESOURCE_EXHAUSTED"}}),
    errors.ClientError(400, {"error": {"code": 400, "message": "x", "status": "INVALID_ARGUMENT"}}),
    httpx.ReadTimeout("timed out"),
])
def test_other_errors_are_not_retried(as_engineer, ticket, configured, monkeypatch, exc):
    fake = FakeGemini(monkeypatch, [exc, json.dumps(GOOD)])
    assert analyze(as_engineer, ticket).status_code != 200
    assert len(fake.models.calls) == 1


def test_no_retry_when_budget_is_too_small(as_engineer, ticket, configured, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ai, "_clock", lambda: now[0])

    class SlowModels(FakeModels):
        def generate_content(self, model, contents, config):
            now[0] += 20.0  # first attempt used 20 of the 25 s budget
            return super().generate_content(model, contents, config)

    fake = FakeGemini(monkeypatch, [overloaded(), json.dumps(GOOD)])
    fake.models.__class__ = SlowModels
    res = analyze(as_engineer, ticket)
    assert res.status_code == 503 and res.get_json()["kind"] == "unavailable"
    assert len(fake.models.calls) == 1
