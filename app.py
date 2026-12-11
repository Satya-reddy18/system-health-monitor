"""Flask web dashboard for System Health Monitoring and Daily Task Automation."""

import threading

from flask import Flask, jsonify, render_template, send_file

import monitor

LOG_INTERVAL_SECONDS = 60

app = Flask(__name__)
_stop_event = threading.Event()


def background_logger():
    """Record metrics and alerts every LOG_INTERVAL_SECONDS until the app stops."""
    while not _stop_event.is_set():
        try:
            monitor.record_metrics()
        except Exception as exc:  # keep the scheduler alive on unexpected errors
            print(f"[logger] failed to record metrics: {exc}")
        _stop_event.wait(LOG_INTERVAL_SECONDS)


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
    threading.Thread(target=background_logger, daemon=True).start()
    print("System Health Monitor running at http://127.0.0.1:5000  (Ctrl+C to stop)")
    app.run(host="127.0.0.1", port=5000, debug=False)
