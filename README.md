# System Health Monitoring and Daily Task Automation

A lightweight Python web application that monitors a machine's CPU, RAM and disk usage in real time, raises alerts when resources cross a threshold, logs health data automatically, produces a daily health report, and **tracks incidents through a full ticket lifecycle**: tickets open automatically on threshold breaches or are raised by hand, then move through assignment, investigation, resolution and closure.

Built as a portfolio project to demonstrate core **Site Reliability Engineering (SRE)** and **Application Support** skills: monitoring, alerting, logging, reporting, incident management and automating routine operational tasks.

## Features

### Monitoring (original)
- **Real-time monitoring** of CPU, RAM and disk usage using `psutil`
- **System uptime** and live **date/time** display
- **Responsive web dashboard** with progress bars and color-coded health indicators (healthy / warning / critical)
- **Auto-refresh** of metrics every 5 seconds
- **Threshold alerts** when CPU, RAM or disk usage reaches the threshold (default 80%)
- **Automated logging** of metrics and alerts every 60 seconds (background thread)
- **Daily health report** with average, maximum and minimum resource usage plus alert count
- **Recent alerts and monitoring logs** shown on the dashboard

### Incident Management and Ticket Tracking
- **Automatic incidents** when CPU, RAM or disk usage breaches the threshold, with **duplicate prevention** (one active ticket per resource, enforced by a unique database key)
- Continuing breaches **update the existing incident** (occurrence count, last/peak value, priority escalation); a breach on a *Resolved* ticket **reopens** it; recovery only adds a note and **never closes a ticket automatically**
- **Manual tickets** with title, description, category, priority and assignee
- **Unique incident numbers** (`INC0001`, `INC0002`, ...)
- **Statuses:** Open, Assigned, In Progress, Pending, Resolved, Closed, Reopened, with enforced transitions and full **status history**
- **Priorities:** P1 Critical, P2 High, P3 Medium, P4 Low
- **Assignment and reassignment** to support engineers with **assignment history**
- **Investigation:** troubleshooting comments, root cause analysis, resolution notes, resolution and closure timestamps
- **Ticket dashboard:** totals per status, MTTR, search, and filters by status, priority, category and assignee (responsive layout)
- **Incident reporting:** downloadable daily incident report, **MTTR** (Mean Time to Resolve), statistics and resolution history
- **Roles:** Admin and Support Engineer; a **read-only public demo** for visitors who are not signed in

### AI Incident Analyzer (optional)
- **Analyze with AI** button in the ticket window for signed-in engineers and admins, using Google Gemini
- Suggests an incident summary, **possible** (unconfirmed) causes, troubleshooting steps, an escalation team and draft notes
- **Advisory only:** nothing is saved, and the AI cannot change status, close tickets, run commands or change settings

## Technologies

| Area      | Technology |
|-----------|------------|
| Backend   | Python 3, Flask, Gunicorn |
| Metrics   | psutil |
| Database  | SQLAlchemy 2 with SQLite (local) or PostgreSQL (cloud, via `DATABASE_URL`) |
| Security  | Werkzeug password hashing (scrypt), session auth, CSRF tokens, CSP headers |
| Frontend  | HTML, CSS, JavaScript (no framework) |
| AI (optional) | Google Gen AI Python SDK (`google-genai`) with a Gemini model |
| Testing   | pytest |

## Project Structure

```
System-Health-Monitor/
├── app.py                 # Flask app, security config, monitoring routes, 60-second background logger
├── monitor.py             # Metric collection, alerts, logging and daily health report
├── gunicorn.conf.py       # Production server settings (1 worker, binds to $PORT)
├── manage.py              # CLI: create users, reset passwords, seed demo data
├── incidents/             # Incident Management module
│   ├── __init__.py        # init_app() and handle_metrics() (monitor integration)
│   ├── db.py              # Engine/session setup from DATABASE_URL, resilient startup
│   ├── models.py          # SQLAlchemy models and domain rules (statuses, transitions, priorities)
│   ├── service.py         # Business logic: validation, tickets, workflow, auto-incidents, MTTR, reports
│   ├── auth.py            # Login sessions, roles, CSRF, login throttling
│   ├── routes.py          # Incident pages and JSON API (Flask blueprint)
│   ├── security.py        # Security event logging and search
│   ├── ai.py              # AI Incident Analyzer (Gemini): data minimisation, rate limits, validation
│   └── demo.py            # Optional sample tickets for a public demo
├── templates/
│   ├── index.html         # Health dashboard
│   ├── incidents.html     # Incident dashboard
│   ├── login.html
│   └── unavailable.html   # Shown if the incident database is unreachable
├── static/
│   ├── style.css
│   ├── script.js          # Health dashboard refresh
│   └── incidents.js       # Incident dashboard
├── tests/                 # pytest suite (no real load is put on the machine)
├── logs/  reports/        # Generated files (not committed)
├── instance/              # Local SQLite database (not committed)
├── requirements.txt
└── requirements-dev.txt   # + pytest
```

## How It Works

1. `monitor.py` reads CPU, RAM, disk and uptime data through `psutil`.
2. Any metric at or above the **threshold** (default **80%**) produces an alert.
3. A background thread in `app.py` (started at import, so it runs under `python app.py` and Gunicorn) records a sample every **60 seconds** to `logs/health_monitor.log` and `logs/metrics_YYYY-MM-DD.csv`, then passes the sample to `incidents.handle_metrics()`.
4. `handle_metrics()` opens or updates incident tickets (see below). Any database error is logged and swallowed, so **monitoring keeps running even if the database is down**.
5. The dashboards poll the JSON APIs (`/api/metrics` and `/api/logs` every 5 s, incident data every 30 s).

### Automatic incident rules

| Situation | What happens |
|-----------|--------------|
| Breach, no active ticket for that resource | New ticket, category CPU / Memory / Disk, priority by value: ≥95% → P1, ≥90% → P2, otherwise P3 |
| Breach continues | Same ticket updated: occurrence count, last and peak value; priority **escalates** (never auto-downgrades) |
| Metric drops below threshold | A system note says the metric recovered; the ticket **stays open** for an engineer to verify |
| Breach on a *Resolved* ticket | Ticket is **reopened** by "System Monitor", since the fix did not hold |
| Breach after the ticket was *Closed* | A **new** ticket is opened |

Duplicates are prevented twice: the code looks up the active ticket, and a unique `dedup_key` column (`monitor:cpu`, cleared when the ticket closes) makes the database reject a second active ticket even under concurrency.

### Status workflow

```
Open ──► Assigned ──► In Progress ◄──► Pending
  │          │             │              │
  └──────────┴─────────────┴──────────────┴──► Resolved ──► Closed
                                                  │           │
                                                  └──► Reopened ◄┘ ──► Assigned / In Progress / Pending / Resolved
```

- Assigning an Open or Reopened ticket moves it to **Assigned** automatically.
- **Assigned / In Progress** require an assignee; **Pending** and **Reopened** require a reason.
- **Resolved** requires resolution notes and records `resolved_at`. **Closed** is only reachable from Resolved (verification step) and records `closed_at`.
- Closed tickets are read-only until reopened.

### Roles

| Action | Public (not signed in) | Support Engineer | Admin |
|--------|:---:|:---:|:---:|
| View dashboards, tickets, stats, reports | ✓ | ✓ | ✓ |
| See engineer email addresses |  | ✓ | ✓ |
| Create, edit, assign, change status, comment, RCA |  | ✓ | ✓ |
| Delete tickets |  |  | ✓ |
| Create / deactivate users |  |  | ✓ |
| View security logs |  |  | ✓ |
| Analyze with AI |  | ✓ | ✓ |

### Security event logging

Security events are stored in the `security_events` table and also printed to the server log with a `[security]` prefix (visible in Render's logs). Admins see them in the **Security Logs** panel on `/incidents`, with search, event type, result and date filters.

| Event type | When |
|------------|------|
| `login_success`, `login_failure` | Sign-in attempts (the failure reason is recorded: unknown username, incorrect password, account deactivated) |
| `account_locked`, `login_blocked` | 5 failed attempts lock sign-in for 15 minutes; later attempts during the lock |
| `logout` | Sign-out |
| `unauthorized_access` | A protected action attempted without signing in (HTTP 401) |
| `permission_denied` | An admin-only action attempted by a non-admin (HTTP 403) |
| `csrf_rejected` | A change request with a missing or invalid CSRF token |
| `user_created`, `user_activated`, `user_deactivated`, `role_changed`, `password_reset`, `user_updated` | Account changes from the web UI, `manage.py` (actor `cli`) or startup bootstrap (actor `system`); rejected changes are logged with result `failure` |

Each event records a UTC timestamp, event type, result (`success`, `failure`, `denied`, `locked`), actor, action (HTTP method and path, or a short description), target, details and client IP. **Passwords, session cookies, CSRF tokens, secret keys, request bodies and query strings are never logged.** Text is cleaned of control characters, so log lines can't be forged.

### AI Incident Analyzer

Signed-in staff see an **AI Incident Analyzer** section in the ticket window. **Analyze with AI** sends a short, redacted description of the incident to Google Gemini and shows:

- an incident **summary**;
- **possible causes**, each with a likelihood. These are hypotheses, **not a confirmed root cause analysis**, and are shown separately from the ticket's own *Root Cause Analysis* field;
- suggested **troubleshooting steps** for an engineer to carry out by hand;
- a suggested **escalation team** (from a fixed list);
- **draft incident notes**.

**What it never does:** the result is not stored, and the endpoint never writes to the database. The AI cannot change status, assign, close or delete tickets, add comments, run commands or change settings. An engineer decides what to copy into the ticket.

**What is sent to Gemini:** incident number, title, description, category, priority, status, origin (manual or monitoring), timestamps, reopen count, whether it is assigned, the sequence of statuses, the alert threshold, and for automatic incidents the resource, occurrences and last/peak values. Before sending, emails, IP addresses, URLs, `key=value` secrets and long token-like strings in the title and description are masked, and the text is length-limited.
**Never sent:** names, usernames or emails of people, comments, root cause, resolution notes, status-change notes, the API key or any server secret.

**Host-level metrics warning:** CPU, RAM and disk values come from `psutil`, which in a container (for example on Render) may report the **host machine** rather than the container's own limits. The analyzer tells Gemini this and shows the warning with every CPU, Memory or Disk analysis.

**Safeguards**

| Safeguard | Detail |
|-----------|--------|
| Access | Signed-in Support Engineer or Admin; `POST` with CSRF token. Visitors get 401 |
| API key | Read only from `GEMINI_API_KEY`; never logged, returned or shown in errors |
| Timeout and retry | `GEMINI_TIMEOUT_SECONDS` (default 25 s, max 50 s, under Gunicorn's 60 s) is the total budget. Only an HTTP 503 (model overloaded) is retried, **once**, after a 2–3 s backoff, and only if at least 8 s of the budget remain; the retry uses the remaining time as its timeout |
| Rate limits | Per user: `AI_RATE_LIMIT_PER_USER` calls per `AI_RATE_LIMIT_WINDOW_SECONDS` (default 5 per 10 min). Whole server: `AI_RATE_LIMIT_GLOBAL_PER_MINUTE` (default 10). In memory, reset on restart |
| Output | JSON schema requested; response validated, lengths capped, escalation team restricted to a fixed list. The page renders it as plain text (no HTML) |
| Prompt injection | Ticket text is passed as JSON data, and the model is told to ignore instructions inside it. Since the output is only displayed, injected text cannot trigger actions |
| Errors | Missing key → 503; Gemini overloaded after the retry → 503 `unavailable` with `Retry-After: 30` and a "temporarily unavailable, try again in a minute" message; quota/rate limit → 429 with `Retry-After`; timeout → 504; invalid credentials, unknown model, API or network failure, or invalid output → 502. Messages are generic and never include the raw API response |

Each call is logged to the server log as `[ai] analysis of INC0001 by <username> succeeded (model, attempts=N)` or `failed: <reason> (exception=..., upstream_http=..., upstream_status=...)`. Only the exception class, HTTP code and Google status word are logged, never the upstream message, incident content or the key.

**Getting a key (free):** create an API key in Google AI Studio and set it as `GEMINI_API_KEY`. Free-tier quotas are small and change over time; check AI Studio's rate-limit page. On the free tier, Google may use prompts to improve its products, which is another reason only minimal, redacted data is sent.

## API Endpoints

### Monitoring (unchanged)
| Endpoint | Description |
|----------|-------------|
| `GET /` | Health dashboard |
| `GET /api/metrics` | Current metrics, status and alerts |
| `GET /api/logs` | Recent log entries and alerts |
| `GET /report/download` | Today's health report |

### Incidents
`<ref>` is a ticket number such as `INC0001` (or a numeric id). Changes need a signed-in session and the `X-CSRF-Token` header (the token is in the page's `csrf-token` meta tag). Errors return `{"error": "..."}` with status 400, 401, 403, 404, 409 or 503 (the AI endpoint can also return 429, 502 and 504).

| Method & path | Access | Description |
|---------------|--------|-------------|
| `GET /incidents` | public | Incident dashboard |
| `GET/POST /login`, `POST /logout` | public | Sign in / out |
| `GET /incidents/report/download?date=YYYY-MM-DD` | public | Daily incident report (UTC day, default today) |
| `GET /api/incidents/meta` | public | Statuses, transitions, priorities, categories, engineers, current user |
| `GET /api/incidents?status=&priority=&category=&assignee=&source=&q=&limit=&offset=` | public | List and search (`status=active`, `assignee=unassigned` supported) |
| `GET /api/incidents/stats` | public | Counts by status/priority/category, MTTR, resolution history |
| `GET /api/incidents/<ref>` | public | Ticket detail with comments and histories |
| `POST /api/incidents` | engineer | Create: `title`, `description`, `category`, `priority`, `assignee_id` |
| `PATCH /api/incidents/<ref>` | engineer | Edit title, description, category, priority |
| `POST /api/incidents/<ref>/assign` | engineer | `{"assignee_id": 3}` (or `null` to unassign) |
| `POST /api/incidents/<ref>/status` | engineer | `{"status": "Resolved", "note": "...", "root_cause": "...", "resolution_notes": "..."}` |
| `POST /api/incidents/<ref>/comments` | engineer | `{"body": "...", "kind": "troubleshooting" \| "note"}` |
| `PUT /api/incidents/<ref>/investigation` | engineer | `{"root_cause": "...", "resolution_notes": "..."}` |
| `POST /api/incidents/<ref>/ai-analysis` | engineer | Advisory AI analysis (body `{}`); read-only, not stored. 429/502/503/504 on limits or AI failures |
| `DELETE /api/incidents/<ref>` | admin | Delete a ticket and its history |
| `GET /api/users` | engineer | Engineers with contact details |
| `POST /api/users`, `PATCH /api/users/<id>` | admin | Create user; update name, email, role, active flag, password |
| `GET /api/security-events?event_type=&result=&actor=&q=&date_from=&date_to=&limit=&offset=` | admin | Security log search and filters (newest first) |

## Database Schema

Tables are created automatically on startup (`create_all`). All timestamps are stored in UTC.

| Table | Key columns |
|-------|-------------|
| `users` | `id`, `username` (unique), `full_name`, `email`, `role` (`admin`/`engineer`), `password_hash`, `is_active`, `created_at` |
| `tickets` | `id`, `number` (unique, `INC0001`), `title`, `description`, `category`, `priority`, `status`, `assignee_id` → users, `created_by_id` → users, `source` (`manual`/`monitor`), `resource`, `dedup_key` (unique while active), `occurrence_count`, `last_detected_at`, `last_metric_value`, `peak_metric_value`, `recovered_at`, `root_cause`, `resolution_notes`, `reopen_count`, `created_at`, `updated_at`, `resolved_at`, `closed_at` |
| `ticket_status_history` | `ticket_id` → tickets (cascade), `from_status`, `to_status`, `changed_by`, `note`, `changed_at` |
| `ticket_assignment_history` | `ticket_id` → tickets (cascade), `from_user`, `to_user`, `changed_by`, `changed_at` |
| `ticket_comments` | `ticket_id` → tickets (cascade), `author_id` → users, `author_name`, `kind` (`troubleshooting`/`note`/`system`), `body`, `created_at` |
| `security_events` | `created_at`, `event_type`, `result`, `actor`, `actor_id`, `action`, `target`, `details`, `ip_address` (append-only; admin-readable only) |

**MTTR** = average of `resolved_at − created_at` over tickets that are currently Resolved or Closed. Reopening a ticket clears `resolved_at`, so it stops counting until it is resolved again.

## Running Locally (Windows)

```powershell
venv\Scripts\activate
pip install -r requirements-dev.txt

# Create your admin account (password is prompted, not echoed)
python manage.py create-user yourname "Your Name" --admin

python app.py
```

Open **http://127.0.0.1:5000** (health) and **http://127.0.0.1:5000/incidents** (tickets). Without `DATABASE_URL`, data is stored in `instance/incidents.db` (SQLite). Run `python manage.py seed-demo` to load sample tickets into an empty database.

> On macOS/Linux, activate with `source venv/bin/activate`.

## Configuration (environment variables)

| Variable | Default | Purpose |
|----------|---------|---------|
| `DATABASE_URL` | SQLite file in `instance/` | PostgreSQL URL for persistent storage (`postgres://` and `postgresql://` both work) |
| `SECRET_KEY` | random per start | Signs session cookies. **Set it in production**, or users are signed out on every restart |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | unset | Creates the first admin on startup **only if no admin account exists** |
| `ADMIN_FULL_NAME` | `Administrator` | Display name for that admin |
| `ALERT_THRESHOLD` | `80` | Alert/incident threshold in percent (1–100) |
| `SEED_DEMO_DATA` | unset | `1` loads sample tickets into an empty database |
| `SESSION_COOKIE_SECURE` | `1` on Render | Send the session cookie over HTTPS only |
| `TRUST_PROXY` | auto on Render | Trust one reverse proxy for client IP/scheme |
| `MONITOR_DISABLED` | unset | `1` disables the background monitor (used by tests) |
| `GEMINI_API_KEY` | unset | Enables the AI Incident Analyzer. **Secret**: set it only as an environment variable |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model ID (letters, digits, `.`, `-`, `_`) |
| `GEMINI_TIMEOUT_SECONDS` | `25` | Request timeout (5–50) |
| `AI_RATE_LIMIT_PER_USER`, `AI_RATE_LIMIT_WINDOW_SECONDS` | `5`, `600` | Per-user AI call limit and window |
| `AI_RATE_LIMIT_GLOBAL_PER_MINUTE` | `10` | AI calls per minute for the whole server |

Also: logging interval `LOG_INTERVAL_SECONDS` in `app.py`, dashboard refresh `REFRESH_MS` in `static/script.js`.

## Deploying on Render

The existing service settings stay the same:

- **Build command:** `pip install -r requirements.txt`
- **Start command:** `gunicorn app:app`

`gunicorn.conf.py` binds to `$PORT` and runs **one worker** with 4 threads. If more workers do run, the file lock (`logs/monitor.lock`) still lets only one record metrics, and the unique `dedup_key` stops duplicate incidents.

### Environment variables to add (Render dashboard → service → Environment)
1. `SECRET_KEY`: a long random string (for example the output of `python -c "import secrets; print(secrets.token_hex(32))"`).
2. `ADMIN_USERNAME` and `ADMIN_PASSWORD`: your first admin. After the first successful start you can remove `ADMIN_PASSWORD`; it is only used while no admin account exists.
3. `DATABASE_URL`: see below. Optionally `SEED_DEMO_DATA=1` for a populated public demo.
4. Optional: `GEMINI_API_KEY` to enable the AI Incident Analyzer (and `GEMINI_MODEL` to change the model). Without it, the button is shown disabled and everything else works as before.

### Database for persistent tickets
Without `DATABASE_URL`, tickets go to SQLite on Render's **temporary filesystem and are lost on every deploy or restart**. For persistence, point `DATABASE_URL` at PostgreSQL. Free options (no purchase required; check each provider's current limits):

- **Render PostgreSQL (free instance):** create it in the Render dashboard, then copy its **Internal Database URL** into the web service's `DATABASE_URL`. Render's free databases have an expiry date and a storage cap; check the current limits on Render's pricing page before relying on one.
- **An external free tier** such as Neon or Supabase: create a database and paste its connection string (with `?sslmode=require` if the provider asks for it) into `DATABASE_URL`.

The app creates its tables automatically on first start. Credentials live only in the environment variable, never in the code. If the database is unreachable, the health dashboard keeps working and the incident pages show a "temporarily unavailable" message until it is back.

**Free web service limits:** the service sleeps after about 15 minutes without traffic, so no samples or automatic incidents are recorded while it sleeps. Metrics come from Render's machine, not your own computer. Because `psutil` reads machine-wide figures, they may describe the **host** rather than your container's limits (for example a total RAM far above the plan's allowance).

## Testing

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
```

The suite (109 tests) uses a fresh temporary SQLite database per test and **simulated metrics**, so it never stresses the machine. It covers manual ticket creation and validation, automatic incident creation, duplicate prevention (including a concurrent-sample test and the database unique constraint), escalation, recovery without auto-close, reopen/new-ticket rules, assignment and status transitions, authentication, authorization, CSRF, login throttling, persistence across a restart, MTTR and reports, security event logging (events recorded, no secrets logged, admin-only access, filters), the AI Incident Analyzer with a **mocked** Gemini client (no API key or network needed: access control, CSRF, data minimisation and redaction, no ticket changes, quota/timeout/API/invalid-response handling, rate limits, key never logged), and regression tests for the original monitoring, logging, report and Gunicorn config.

To run the same suite against PostgreSQL, set `TEST_DATABASE_URL` to a **throwaway** database (tests drop all tables in it).

## Known Limitations

**Host-level metrics in containers.** `psutil` reads machine-wide Linux sources (`/proc/meminfo`, `/proc/stat`, `statvfs("/")`, boot time) and does not apply the container's cgroup limits. On Render the dashboard can therefore show the **host's** totals (for example about 30 GB RAM and about 387 GB disk) rather than the plan's allowance (about 512 MB RAM and 0.1 CPU on the free tier; check Render's pricing page for current figures). Consequences:

- A host disk reading above the threshold can open an automatic **Disk** incident that the service cannot act on.
- Real memory pressure or CPU throttling inside the container may **not** be detected.
- Uptime is the host's uptime.

The AI Incident Analyzer warns about this in every CPU, Memory or Disk analysis. A fix (reading cgroup v1/v2 limits for RAM and CPU, and optionally switching off disk incidents in containers) has been designed but **not implemented yet**. Local Windows readings are not affected.

**Intermittent concurrency test.** `tests/test_monitor_incidents.py::test_concurrent_samples_do_not_duplicate` sometimes fails, on `main` as well (7 of 15 runs in one measurement). Duplicate prevention holds, and only one ticket is ever created. What fails is the final assertion on `occurrence_count`: when 4 threads update the same ticket at the same moment under SQLite, read-modify-write updates can be lost, for example 2 instead of 4. In normal operation only one monitor thread records a sample at a time (one Gunicorn worker plus the `logs/monitor.lock` file lock), so the practical impact is at most a slightly low occurrence count. Re-run the suite if this single test fails. An atomic SQL increment would fix it.

**Other limitations**

- Login throttling and AI rate limits are kept in memory, so they reset on restart and are counted per worker process.
- The security event log has no automatic retention or size limit.
- On Render's free tier the service sleeps after about 15 minutes without traffic, and no samples or automatic incidents are recorded while it sleeps. Without `DATABASE_URL`, tickets are lost on every deploy or restart.
- Gemini free-tier quotas are small and change over time. Google may use free-tier prompts to improve its products. At times of high demand, analyses can fail with "temporarily unavailable" even after the single retry.
- The automated tests run on Windows with SQLite, so they don't start Gunicorn or use PostgreSQL (set `TEST_DATABASE_URL` to run them against a throwaway PostgreSQL database).

## Possible Enhancements

- Email or chat notifications for P1/P2 incidents
- Historical charts of resource usage
- SLA targets and breach tracking per priority
- Alembic migrations for future schema changes
