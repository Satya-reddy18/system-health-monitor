"""Regression tests: existing monitoring, logging, reports, routes and deployment config."""

import csv
import os
import runpy

import pytest

import app as app_module
import monitor
from incidents import db


@pytest.fixture()
def tmp_dirs(tmp_path, monkeypatch):
    logs, reports = tmp_path / "logs", tmp_path / "reports"
    logs.mkdir()
    reports.mkdir()
    monkeypatch.setattr(monitor, "LOG_DIR", str(logs))
    monkeypatch.setattr(monitor, "REPORT_DIR", str(reports))
    monkeypatch.setattr(monitor, "LOG_FILE", str(logs / "health_monitor.log"))
    return logs, reports


def test_get_metrics_shape():
    m = monitor.get_metrics()
    for key in ("timestamp", "cpu", "ram", "disk", "ram_used_gb", "ram_total_gb", "disk_used_gb",
                "disk_total_gb", "disk_path", "uptime", "status", "alerts"):
        assert key in m
    for key in ("cpu", "ram", "disk"):
        assert 0 <= m[key] <= 100
        assert m["status"][key] in ("healthy", "warning", "critical")


def test_status_and_alert_rules():
    assert monitor._status(monitor.THRESHOLD) == "critical"
    assert monitor._status(monitor.THRESHOLD - 1) == "warning"
    assert monitor._status(10) == "healthy"
    alerts = monitor.get_alerts({"cpu": 95.0, "ram": 10.0, "disk": 80.0})
    assert len(alerts) == 2 and alerts[0].startswith("CPU usage is 95.0%")


def test_threshold_env(monkeypatch):
    monkeypatch.setenv("ALERT_THRESHOLD", "70")
    assert monitor._threshold_from_env() == 70.0
    for bad in ("abc", "0", "150"):
        monkeypatch.setenv("ALERT_THRESHOLD", bad)
        assert monitor._threshold_from_env() == 80.0


def test_record_metrics_writes_log_and_csv(tmp_dirs):
    logs, _ = tmp_dirs
    m = monitor.record_metrics()
    log = (logs / "health_monitor.log").read_text(encoding="utf-8")
    assert "| INFO | CPU=" in log
    rows = list(csv.DictReader(open(logs / f"metrics_{m['timestamp'][:10]}.csv", encoding="utf-8")))
    assert rows[-1]["cpu"] == str(m["cpu"])


def test_read_recent_logs(tmp_dirs):
    logs, _ = tmp_dirs
    (logs / "health_monitor.log").write_text(
        "2026-12-12 10:00:00 | INFO | CPU=10% RAM=20% DISK=30%\n"
        "2026-12-12 10:00:00 | WARNING | CPU usage is 91%\n", encoding="utf-8")
    data = monitor.read_recent_logs()
    assert len(data["logs"]) == 2 and len(data["alerts"]) == 1


def test_daily_report_generation(tmp_dirs):
    logs, reports = tmp_dirs
    with open(logs / "metrics_2026-12-01.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "cpu", "ram", "disk", "alerts"])
        w.writerow(["2026-12-01 10:00:00", 10, 50, 60, 0])
        w.writerow(["2026-12-01 10:01:00", 90, 70, 60, 1])
    path = monitor.generate_daily_report("2026-12-01")
    text = open(path, encoding="utf-8").read()
    assert os.path.dirname(path) == str(reports)
    assert "Samples         : 2" in text and "ATTENTION REQUIRED" in text
    assert "CPU               50.0        90.0        10.0" in text


def test_existing_routes(client, tmp_dirs):
    assert client.get("/").status_code == 200
    assert "Incidents" in client.get("/").get_data(as_text=True)
    m = client.get("/api/metrics").get_json()
    assert {"cpu", "ram", "disk", "alerts"} <= m.keys()
    assert client.get("/api/logs").get_json() == {"logs": [], "alerts": []}
    r = client.get("/report/download")
    assert r.status_code == 200 and b"SYSTEM HEALTH DAILY REPORT" in r.data


def test_monitoring_routes_work_without_incident_db(client, tmp_path):
    db.configure("postgresql://user:secret@127.0.0.1:1/nothing")
    try:
        assert client.get("/").status_code == 200
        assert client.get("/api/metrics").status_code == 200
        r = client.get("/api/incidents")
        assert r.status_code == 503 and b"secret" not in r.data
    finally:
        db.configure(f"sqlite:///{tmp_path / 'x.db'}")


def test_security_headers(client):
    h = client.get("/").headers
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in h["Content-Security-Policy"]


def test_session_cookie_flags():
    cfg = app_module.app.config
    assert cfg["SESSION_COOKIE_HTTPONLY"] and cfg["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert cfg["SECRET_KEY"] == "test-only-secret"


def test_database_url_handling():
    assert db.normalize_url("postgres://u:p@h:5432/d") == "postgresql+psycopg://u:p@h:5432/d"
    assert db.normalize_url("postgresql://u:p@h/d") == "postgresql+psycopg://u:p@h/d"
    assert db.normalize_url("").startswith("sqlite:///")
    desc = db.safe_url_description("postgresql+psycopg://admin:hunter2@db.example.com:5432/x")
    assert desc == "PostgreSQL (db.example.com)" and "hunter2" not in desc


def test_gunicorn_config(monkeypatch):
    monkeypatch.setenv("PORT", "12345")
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    cfg = runpy.run_path(os.path.join(os.path.dirname(monitor.__file__), "gunicorn.conf.py"))
    assert cfg["bind"] == "0.0.0.0:12345" and cfg["workers"] == 1 and cfg["threads"] == 4


def test_wsgi_entrypoint_is_flask_app():
    assert callable(app_module.app.wsgi_app)
    rules = {r.rule for r in app_module.app.url_map.iter_rules()}
    assert {"/", "/api/metrics", "/api/logs", "/report/download", "/incidents", "/api/incidents"} <= rules
