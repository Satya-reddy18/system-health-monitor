"""Gunicorn settings, loaded automatically when gunicorn starts in this folder.

Run with:  gunicorn app:app
"""

import os

# Render (and most PaaS hosts) provide the port in $PORT.
bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"

# One worker process keeps a single in-memory monitor thread per deployment.
# Extra threads let that worker serve several dashboard requests at once.
# (If you raise workers, the file lock in app.py still lets only one record.)
workers = int(os.environ.get("WEB_CONCURRENCY", "1"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
timeout = 60
