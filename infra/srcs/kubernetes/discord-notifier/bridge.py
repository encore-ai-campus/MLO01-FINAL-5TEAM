"""Loopback-only Alertmanager receiver for Discord cards."""

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from cards import alert, is_test, payload


def init(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS messages ("
        "k TEXT PRIMARY KEY, mid TEXT, stamp REAL, closed INTEGER, body_hash TEXT)"
    )
    return db


def _identity(event):
    items = event["alerts"]
    if event.get("truncatedAlerts") or not items or not event["groupKey"]:
        raise ValueError("incomplete alert group")
    states = {item["status"] for item in items}
    if not states <= {"firing", "resolved"}:
        raise ValueError("unknown alert state")
    if event["status"] != ("firing" if "firing" in states else "resolved"):
        raise ValueError("inconsistent group state")
    groups = {(a["labels"]["alertname"], is_test(a["labels"])) for a in items}
    if len(groups) != 1:
        raise ValueError("mixed group")
    return json.dumps([event["groupKey"], *groups.pop()])


def _send_card(send, mid, message, closed):
    try:
        return send(mid, message)
    except HTTPError as error:
        if not mid or error.code != 404:
            raise
        # Do not post an orphan resolution when a channel moderator removed the original.
        return mid if closed else send(None, message)


def _skip(row, closed, stamp, body_hash):
    if not row:
        return closed
    _, last, was_closed, previous_hash = row
    if was_closed:
        return closed or stamp <= last
    if closed:
        return stamp < last
    return body_hash == previous_hash and stamp == last


def process(db, event, send):
    key = hashlib.sha256(_identity(event).encode()).hexdigest()
    row = db.execute(
        "SELECT mid,stamp,closed,body_hash FROM messages WHERE k=?", (key,)
    ).fetchone()
    stamp = max(
        datetime.fromisoformat(a["startsAt"]).timestamp() for a in event["alerts"]
    )
    closed = event["status"] == "resolved"
    message = payload(alert(event))
    body_hash = hashlib.sha256(json.dumps(message, sort_keys=True).encode()).hexdigest()
    if _skip(row, closed, stamp, body_hash):
        return
    mid = row[0] if row and not row[2] else None
    result = _send_card(send, mid, message, closed)
    if not result or (mid and closed and mid != result):
        raise RuntimeError("unconfirmed delivery")
    with db:
        db.execute(
            "INSERT OR REPLACE INTO messages VALUES (?,?,?,?,?)",
            (key, result, stamp, closed, body_hash),
        )


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def discord(mid, message):
    return deliver(Path("/run/secrets/discord/url").read_text().strip(), mid, message)


def deliver(base, mid, message):
    if not re.fullmatch(
        r"https://discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/[\w-]+", base
    ):
        raise ValueError()
    if mid and not re.fullmatch(r"[0-9]{1,20}", mid):
        raise ValueError("invalid message ID")
    base = base.replace("https://discordapp.com/", "https://discord.com/")
    url = base + ("/messages/" + mid if mid else "?wait=true")
    request = Request(
        url,
        json.dumps(message).encode(),
        {"Content-Type": "application/json", "User-Agent": "team5-monitor/1"},
        method="PATCH" if mid else "POST",
    )
    with build_opener(NoRedirect()).open(request, timeout=8) as response:
        ident = json.load(response).get("id", "")
        if not ident.isdigit() or (mid and mid != ident):
            raise RuntimeError("unexpected message ID")
        return ident


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        # Never log request paths, payloads or exception text.
        return

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            if self.path != "/alerts" or not 0 < length <= 1048576:
                return self.send_error(400)
            process(self.server.db, json.loads(self.rfile.read(length)), discord)
        except (ValueError, KeyError, TypeError):
            return self.send_error(400)
        except (OSError, HTTPException, sqlite3.Error, RuntimeError) as exc:
            print("Delivery failed:", type(exc).__name__, flush=True)
            return self.send_error(503)
        self.send_response(204)
        self.end_headers()


if __name__ == "__main__":
    os.umask(0o077)
    server = HTTPServer(("127.0.0.1", 9187), Handler)
    server.db = init(sqlite3.connect("/state/cards.sqlite"))
    server.serve_forever()
