import os


bind = f"0.0.0.0:{os.environ.get('PORT', '5000')}"

# Keep this service single-worker until Socket.IO state and background threads
# are redesigned for multi-process coordination.
workers = 1
worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS", "8"))

timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = int(os.environ.get("GUNICORN_GRACEFUL_TIMEOUT", "30"))
keepalive = int(os.environ.get("GUNICORN_KEEPALIVE", "5"))

accesslog = "-"
errorlog = "-"
capture_output = True
loglevel = os.environ.get("LOG_LEVEL", "info").lower()


_why = "Asked to stop"


def worker_abort(worker):
    """The watchdog: no answer for `timeout` seconds. Runs inside a signal, so only noted."""
    global _why
    _why = "Did not answer in time"


def worker_exit(server, worker):
    """The worker ends, after the requests it was serving. A kill does not get here."""
    try:
        from telemetry import run_life

        run_life.stopping(_why, broken=_why != "Asked to stop")
    except Exception:  # nothing here may keep the worker from stopping
        pass
