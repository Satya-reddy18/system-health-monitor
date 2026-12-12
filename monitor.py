"""System metric collection, health logging and daily report generation."""

import csv
import os
import time
from datetime import datetime

import psutil

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
REPORT_DIR = os.path.join(BASE_DIR, "reports")
LOG_FILE = os.path.join(LOG_DIR, "health_monitor.log")


def _threshold_from_env(default=80.0):
    """Alert threshold in percent; override with ALERT_THRESHOLD (1-100)."""
    try:
        value = float(os.environ.get("ALERT_THRESHOLD", default))
    except ValueError:
        return default
    return value if 1 <= value <= 100 else default


THRESHOLD = _threshold_from_env()  # percent
DISK_PATH = os.path.abspath(os.sep)  # e.g. C:\ on Windows, / on Linux

os.makedirs(LOG_DIR, exist_ok=True)
os.makedirs(REPORT_DIR, exist_ok=True)


def _format_uptime(seconds):
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _ = divmod(rem, 60)
    return f"{days}d {hours}h {minutes}m"


def _status(value):
    if value >= THRESHOLD:
        return "critical"
    if value >= THRESHOLD - 20:
        return "warning"
    return "healthy"


def get_metrics():
    """Return a snapshot of current system health."""
    cpu = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(DISK_PATH)
    uptime_seconds = time.time() - psutil.boot_time()

    metrics = {
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cpu": round(cpu, 1),
        "ram": round(mem.percent, 1),
        "disk": round(disk.percent, 1),
        "ram_used_gb": round(mem.used / 1024**3, 2),
        "ram_total_gb": round(mem.total / 1024**3, 2),
        "disk_used_gb": round(disk.used / 1024**3, 2),
        "disk_total_gb": round(disk.total / 1024**3, 2),
        "disk_path": DISK_PATH,
        "uptime": _format_uptime(uptime_seconds),
    }
    metrics["status"] = {k: _status(metrics[k]) for k in ("cpu", "ram", "disk")}
    metrics["alerts"] = get_alerts(metrics)
    return metrics


def get_alerts(metrics):
    """Return a list of alert messages for any resource above the threshold."""
    names = {"cpu": "CPU", "ram": "RAM", "disk": "Disk"}
    return [
        f"{names[key]} usage is {metrics[key]}% (threshold {THRESHOLD:.0f}%)"
        for key in names
        if metrics[key] >= THRESHOLD
    ]


def _metrics_csv(date_str):
    return os.path.join(LOG_DIR, f"metrics_{date_str}.csv")


def record_metrics():
    """Write one metrics sample (and any alerts) to the log file and daily CSV."""
    m = get_metrics()
    line = f"{m['timestamp']} | INFO | CPU={m['cpu']}% RAM={m['ram']}% DISK={m['disk']}%"
    lines = [line] + [f"{m['timestamp']} | WARNING | {a}" for a in m["alerts"]]
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    csv_path = _metrics_csv(m["timestamp"][:10])
    new_file = not os.path.exists(csv_path)
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new_file:
            writer.writerow(["timestamp", "cpu", "ram", "disk", "alerts"])
        writer.writerow([m["timestamp"], m["cpu"], m["ram"], m["disk"], len(m["alerts"])])
    return m


def read_recent_logs(limit=20):
    """Return the most recent log lines, newest first, split into logs and alerts."""
    if not os.path.exists(LOG_FILE):
        return {"logs": [], "alerts": []}
    with open(LOG_FILE, encoding="utf-8") as f:
        lines = [ln.rstrip("\n") for ln in f if ln.strip()]
    alerts = [ln for ln in lines if "| WARNING |" in ln]
    return {"logs": lines[-limit:][::-1], "alerts": alerts[-limit:][::-1]}


def generate_daily_report(date_str=None):
    """Build a text report for the given day (default today) and save it. Returns the file path."""
    date_str = date_str or datetime.now().strftime("%Y-%m-%d")
    rows = []
    csv_path = _metrics_csv(date_str)
    if os.path.exists(csv_path):
        with open(csv_path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

    out = [
        "=" * 60,
        "  SYSTEM HEALTH DAILY REPORT",
        "=" * 60,
        f"Report date     : {date_str}",
        f"Generated at    : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Host uptime     : {_format_uptime(time.time() - psutil.boot_time())}",
        f"Alert threshold : {THRESHOLD:.0f}%",
        f"Samples         : {len(rows)}",
        "",
    ]

    if rows:
        out.append(f"{'Resource':<10}{'Average %':>12}{'Maximum %':>12}{'Minimum %':>12}")
        out.append("-" * 46)
        for key, label in (("cpu", "CPU"), ("ram", "RAM"), ("disk", "Disk")):
            values = [float(r[key]) for r in rows]
            out.append(
                f"{label:<10}{sum(values) / len(values):>12.1f}{max(values):>12.1f}{min(values):>12.1f}"
            )
        total_alerts = sum(int(r["alerts"]) for r in rows)
        out += ["", f"Total alerts    : {total_alerts}",
                f"First sample    : {rows[0]['timestamp']}",
                f"Last sample     : {rows[-1]['timestamp']}"]
        out.append("Overall status  : " + ("ATTENTION REQUIRED" if total_alerts else "HEALTHY"))
    else:
        out.append("No metrics recorded for this date yet.")

    out.append("=" * 60)
    report_path = os.path.join(REPORT_DIR, f"health_report_{date_str}.txt")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return report_path
