# System Health Monitoring and Daily Task Automation

A lightweight Python web application that monitors a machine's CPU, RAM and disk usage in real time, raises alerts when resources cross a threshold, logs health data automatically and produces a daily health report.

Built as a portfolio project to demonstrate core **Site Reliability Engineering (SRE)** and **Application Support** skills: monitoring, alerting, logging, reporting and automating routine operational tasks.

## Features

- **Real-time monitoring** of CPU, RAM and disk usage using `psutil`
- **System uptime** and live **date/time** display
- **Responsive web dashboard** with progress bars and color-coded health indicators (healthy / warning / critical)
- **Auto-refresh** of metrics every 5 seconds
- **Threshold alerts** when CPU, RAM or disk usage goes above 80%
- **Automated logging** of metrics and alerts every 60 seconds while the app runs (background thread)
- **Daily health report** with average, maximum and minimum resource usage plus alert count
- **One-click report download** from the dashboard
- **Recent alerts and monitoring logs** shown on the dashboard

## Technologies

| Area      | Technology              |
|-----------|-------------------------|
| Backend   | Python 3, Flask         |
| Metrics   | psutil                  |
| Frontend  | HTML, CSS, JavaScript   |
| Storage   | Plain text log + CSV files (no database) |

## Project Structure

```
System-Health-Monitor/
├── app.py              # Flask app, API routes and 60-second background logger
├── gunicorn.conf.py    # Production server settings (1 worker, binds to $PORT)
├── monitor.py          # Metric collection, alerts, logging and report generation
├── templates/
│   └── index.html      # Dashboard page
├── static/
│   ├── style.css       # Dashboard styling
│   └── script.js       # Auto-refresh and UI updates
├── logs/               # Generated: health_monitor.log, metrics_YYYY-MM-DD.csv
├── reports/            # Generated: health_report_YYYY-MM-DD.txt
├── requirements.txt
└── README.md
```

## How It Works

1. `monitor.py` reads CPU, RAM, disk and uptime data from the operating system through `psutil`.
2. Any metric at or above **80%** produces an alert.
3. A background thread in `app.py` (started when the app is imported, so it runs under both `python app.py` and Gunicorn) writes a metrics sample (and any alerts) every **60 seconds** to:
   - `logs/health_monitor.log` – human-readable log (`INFO` and `WARNING` entries)
   - `logs/metrics_YYYY-MM-DD.csv` – structured data used for the daily report
4. The dashboard calls `/api/metrics` and `/api/logs` every **5 seconds** to update the page.
5. **Download Daily Report** builds `reports/health_report_YYYY-MM-DD.txt` from today's samples and downloads it.

### API Endpoints

| Endpoint            | Description                              |
|---------------------|------------------------------------------|
| `/`                 | Dashboard                                |
| `/api/metrics`      | Current metrics, status and alerts (JSON) |
| `/api/logs`         | Recent log entries and alerts (JSON)     |
| `/report/download`  | Generate and download today's report     |

## Running the Project (Windows)

1. Open a terminal in the project folder.
2. Activate the virtual environment:
   ```powershell
   venv\Scripts\activate
   ```
3. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
4. Start the application:
   ```powershell
   python app.py
   ```
5. Open **http://127.0.0.1:5000** in your browser. Press `Ctrl+C` in the terminal to stop.

> On macOS/Linux, activate the environment with `source venv/bin/activate`.

## Deploying (Render / Gunicorn)

- **Build command:** `pip install -r requirements.txt`
- **Start command:** `gunicorn app:app`

`gunicorn.conf.py` is picked up automatically. It binds to `$PORT` and runs **one worker** with 4 threads, so the deployment has a single monitoring thread. Avoid passing `-w`/`--workers` on the command line, because it overrides the config file. If more than one worker does run, a file lock (`logs/monitor.lock`) lets only one of them record metrics; the others stand by and take over if that worker stops.

**Limitations on Render's free plan:**
- The filesystem is temporary: `logs/` and `reports/` are wiped on every deploy or restart. Attach a persistent disk or use a database to keep history.
- The service sleeps after about 15 minutes without web traffic. No samples are recorded while it sleeps, so a daily report covers only the time the service was awake.
- Metrics describe the Render container/host the app runs on, not your own computer.

## Configuration

- Alert threshold: `THRESHOLD` in `monitor.py` (default `80`)
- Logging interval: `LOG_INTERVAL_SECONDS` in `app.py` (default `60`)
- Dashboard refresh rate: `REFRESH_MS` in `static/script.js` (default `5000`)

## Possible Enhancements

- Email or chat notifications for alerts
- Historical charts of resource usage
- Monitoring of specific processes or services
- Scheduled report generation at the end of each day
