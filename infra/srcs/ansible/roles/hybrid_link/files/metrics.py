"""Expose one SSH-forwarded exporter to the existing Prometheus while training."""

import http.client
import ipaddress
import json
import subprocess
import sys
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer

PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
MAX_BYTES = 4 * 1024 * 1024


def sources(values):
    networks = [ipaddress.IPv4Network(value) for value in values]
    if not networks or not all(any(net.subnet_of(private) for private in PRIVATE) for net in networks):
        raise ValueError("Specify the private IPv4 sources used by Prometheus")
    return networks


def permitted(address, allowed):
    return any(ipaddress.IPv4Address(address) in net for net in allowed)


def tunnel_state():
    result = subprocess.run(
        ["/usr/bin/systemctl", "is-active", "hybrid-training-tunnel.service"],
        capture_output=True, text=True, timeout=2, check=False,
    )
    return result.stdout.strip()


def read_metrics():
    with closing(http.client.HTTPConnection("127.0.0.1", 19100, timeout=4)) as client:
        client.request("GET", "/metrics")
        response = client.getresponse()
        if response.status != 200:
            raise OSError("Exporter unavailable")
        data = response.read(MAX_BYTES + 1)
        if not data or len(data) > MAX_BYTES or not data.endswith(b"\n"):
            raise OSError("Invalid exporter response")
        return data


class Relay(HTTPServer):
    allow_reuse_address = True


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, format, *args):
        # Do not journal every scrape or user-supplied URLs.
        pass

    def reply(self, status, body=b"", content_type="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def discover(self, state):
        target = {
            "targets": [f"{self.server.server_address[0]}:19101"],
            "labels": {"host": "training", "service": "training", "environment": "hybrid"},
        }
        # A failed SSH unit stays visible as up=0. A normal stop is intentional.
        groups = [] if state == "inactive" else [target]
        self.reply(200, json.dumps(groups).encode(), "application/json")

    def do_GET(self):
        if not permitted(self.client_address[0], self.server.allowed):
            return self.reply(403)
        if self.path not in ("/targets", "/metrics"):
            return self.reply(404)
        try:
            state = tunnel_state()
            if self.path == "/targets":
                return self.discover(state)
            if state != "active":
                return self.reply(503)
            data = read_metrics()
        except (OSError, http.client.HTTPException, subprocess.TimeoutExpired):
            return self.reply(503)
        self.reply(200, data, "text/plain; version=0.0.4; charset=utf-8")


def main(bind, values):
    allowed = sources(values)
    if bind == "--check":
        return
    sources([bind])
    with Relay((bind, 19101), Handler) as server:
        server.allowed = allowed
        server.serve_forever()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
