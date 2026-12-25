"""Opt-in WSGI entry point for the isolated home latency test."""
from pathlib import Path
from time import time

MARKER = Path("/ready/online")


def ready():
    try:
        return 0 <= time() - MARKER.stat().st_mtime < 2
    except OSError:
        return False


def application(environ, start_response):
    if not ready():
        start_response("503 Service Unavailable", [
            ("Retry-After", "1"), ("Content-Type", "application/json"),
        ])
        return [b'{"status":"warming"}']
    from cartsite.wsgi import application as web
    return web(environ, start_response)
