"""Tiny HTTP server: the page and a JSON API. GET and HEAD only."""

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlsplit

from . import __version__
from .store import RANGES

log = logging.getLogger("pipower5-monitor")

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/i18n.js": ("i18n.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'"
)


class Handler(BaseHTTPRequestHandler):
    server_version = f"pipower5-monitor/{__version__}"
    sys_version = ""
    timeout = 10  # drop connections that browsers open and never use

    def log_message(self, *args):
        pass

    def _send(self, code, body, content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, data):
        self._send(code, json.dumps(data, separators=(",", ":")).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        try:
            if url.path in STATIC:
                name, content_type = STATIC[url.path]
                self._send(200, self.server.static[name], content_type)
            elif url.path in ("/api/status", "/healthz"):
                status = self.server.sampler.status()
                bad = status is None or status["stale"]
                if url.path == "/healthz":
                    self._json(503 if bad else 200, {"ok": not bad})
                elif bad:
                    self._json(503, {"error": "no recent data from the UPS"})
                else:
                    self._json(200, status)
            elif url.path == "/api/history":
                name = parse_qs(url.query).get("range", ["day"])[0]
                if name in RANGES:
                    self._json(200, self.server.store.history(name))
                else:
                    self._json(400, {"error": "range must be one of: " + ", ".join(RANGES)})
            else:
                self._json(404, {"error": "not found"})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            log.exception("request failed: %s", url.path)
            self._json(500, {"error": "internal error"})

    do_HEAD = do_GET


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, address, sampler, store):
        folder = resources.files(__package__) / "static"
        self.static = {name: (folder / name).read_bytes() for name, _ in STATIC.values()}
        self.sampler = sampler
        self.store = store
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        log.debug("connection error from %s", client_address[0], exc_info=True)
