"""Loopback web management, independent of Bluetooth and the trainer bridge."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import logging
import secrets
import threading
from urllib.parse import urlsplit, parse_qs

from .directory import DirectoryError
from .link import CoachLink


def public_origin(value):
    """Canonical external HTTPS origin. Never derive trust from proxy headers."""
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
            or parts.path not in ("", "/") or parts.query or parts.fragment
            or any(c.isspace() for c in value)):
        raise ValueError("Public origin must be an HTTPS origin, without credentials, path or query")
    port = parts.port  # Validates port syntax/range.
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    authority = host if port in (None, 443) else f"{host}:{port}"
    return "https://" + authority


class CoachServer(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def __init__(self, address, store, directory, public_origins=()):
        origins = [public_origin(value) for value in public_origins]
        self.store = store
        self.directory = directory
        self.link = CoachLink(store, directory.url)
        self.csrf = secrets.token_urlsafe(32)
        self.nonce = secrets.token_urlsafe(24)
        self.registration_lock = threading.Lock()
        super().__init__(address, Handler)
        local_hosts = {f"{address[0]}:{self.server_port}", f"localhost:{self.server_port}"}
        self.host_origins = {host: "http://" + host for host in local_hosts}
        for origin in origins:
            authority = urlsplit(origin).netloc
            self.host_origins[authority] = origin
            if urlsplit(origin).port is None:
                self.host_origins[authority + ":443"] = origin


class Handler(BaseHTTPRequestHandler):
    server_version = "ftms56-coach"

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, fmt, *args):
        # Avoid logging bodies, names, query strings or codes.
        pass

    def reply(self, status, body, content_type="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; "
                         f"script-src 'self' 'nonce-{self.server.nonce}'; "
                         "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() not in self.server.host_origins:
            self.reply(403, {"error": "Unrecognized management host"})
            return False
        return True

    def do_GET(self):
        if not self.valid_host():
            return
        if self.path == "/":
            body = files("ftms56.coach").joinpath("index.html").read_text().replace("__NONCE__", self.server.nonce)
            self.reply(200, body.encode(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            state = self.server.store.snapshot()
            state.update(csrf=self.server.csrf, registration_available=self.server.directory.configured,
                         state_dir=str(self.server.store.state_dir), directory=self.server.directory.url,
                         receiver_ready=True, links=self.server.link.snapshot())
            self.reply(200, state)
        elif self.path.startswith("/api/archive.csv?"):
            try:
                query = parse_qs(urlsplit(self.path).query, strict_parsing=True)
                code, stream = query["client"][0], query["stream"][0]
                rows = self.server.store.csv_rows(code, stream)
            except (ValueError, KeyError):
                return self.reply(400, {"error":"Unknown or invalid recording"})
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="ftms56-{code}-{stream}.csv"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                for row in rows: self.wfile.write(row)
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif self.path == "/healthz":
            self.reply(200, {"service": "ftms56-coach", "management_ready": True, "receiver_ready": True})
        else:
            self.reply(404, {"error": "Not found"})

    def do_POST(self):
        if not self.valid_host():
            return
        origin = self.headers.get("Origin")
        expected_origin = self.server.host_origins[self.headers.get("Host").lower()]
        if (origin is not None and origin != expected_origin) or not secrets.compare_digest(
                self.headers.get("X-Coach-CSRF", ""), self.server.csrf):
            self.reply(403, {"error": "Reload this page before making changes"})
            return
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json" or self.headers.get("Transfer-Encoding"):
            self.reply(415, {"error": "JSON body required"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 16384:
                raise ValueError("Invalid request size")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("Expected an object")
            if self.path == "/api/coach/profile":
                self.server.store.save_profile(body.get("name"), body.get("email"), body.get("phone", ""))
                self.reply(200, {"ok": True})
            elif self.path == "/api/coach/register":
                if not self.server.registration_lock.acquire(blocking=False):
                    self.reply(409, {"error": "Registration is already running"})
                    return
                try:
                    self.server.directory.register(self.server.store)
                finally:
                    self.server.registration_lock.release()
                self.reply(200, {"ok": True})
            elif self.path == "/api/clients":
                code = self.server.store.add_client(body.get("name"))
                self.reply(201, {"client_code": code})
            elif self.path == "/api/clients/active":
                self.server.store.set_active(body.get("code"), body.get("active"))
                self.reply(200, {"ok": True})
            elif self.path == "/api/clients/approve":
                self.server.link.approve(body.get("connection_id"))
                self.reply(200, {"ok": True})
            elif self.path == "/api/clients/reset-pairing":
                self.server.store.reset_key(body.get("code"))
                self.reply(200, {"ok": True})
            else:
                self.reply(404, {"error": "Not found"})
        except (ValueError, TypeError) as exc:
            self.reply(400, {"error": str(exc)})
        except DirectoryError as exc:
            self.reply(502, {"error": str(exc)})
        except OSError:
            self.reply(503, {"error": "Local storage or network unavailable"})
        except Exception:
            logging.exception("Coach management operation failed")
            self.reply(500, {"error": "Operation failed; see local service log"})
