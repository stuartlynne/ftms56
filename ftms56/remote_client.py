"""Saved coach destinations and independent idle connection workers.

Also runnable without a trainer, including on Windows, for handshake testing.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time

from . import remote_protocol as protocol


def default_path():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ftms56" / "coaches.json"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "ftms56" / "coaches.json"


class RemoteClients:
    def __init__(self, path=None, directory="https://ftms.wimsey.co"):
        self.path = Path(path or default_path())
        self.directory = protocol.validate_url(directory)
        self.lock = threading.RLock()
        self.entries = json.loads(self.path.read_text()) if self.path.exists() else []
        # Validate the entire file before starting any background workers.
        try:
            if not isinstance(self.entries, list) or len(self.entries) > 16:
                raise ValueError()
            seen = set()
            for entry in self.entries:
                code = "-".join(protocol.split_code(entry["code"]))
                if code in seen or code != entry["code"] or type(entry["enabled"]) is not bool:
                    raise ValueError()
                seen.add(code)
                protocol.validate_url(entry["directory"])
                for name in ("private_key", "public_key", "coach_key"):
                    if name == "coach_key" and entry.get(name) is None:
                        continue
                    if len(base64.b64decode(entry[name], validate=True)) != 32:
                        raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise ValueError("Invalid saved coach connection settings") from None
        self.spool = None
        self.next_capture = 0
        self.workers = {}
        self.closed = False
        for entry in self.entries:
            if entry["enabled"]:
                self._start(entry)

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, name = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(self.entries, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _start(self, entry):
        if self.spool is None:
            from .remote_spool import Spool
            self.spool = Spool(self.path.with_suffix(".sqlite3"))
        worker = ClientLink(self, entry)
        self.workers[entry["code"]] = worker
        worker.start()

    def action(self, settings):
        with self.lock:
            if not isinstance(settings, dict):
                raise ValueError("JSON object required")
            if self.closed:
                raise ValueError("Connection manager is shutting down")
            action = settings.get("action")
            code = "-".join(protocol.split_code(settings.get("code")))
            entry = next((e for e in self.entries if e["code"] == code), None)
            if action == "add":
                if entry:
                    raise ValueError("This connection is already saved")
                if len(self.entries) >= 16:
                    raise ValueError("At most 16 saved coach connections")
                try:
                    identity = protocol.new_identity()
                    import websockets.sync.client  # Check optional dependencies before saving.
                    import nacl.public
                except ImportError:
                    raise RuntimeError("Install remote support: python -m pip install '.[remote]'") from None
                entry = dict(identity, code=code, enabled=True, directory=self.directory, coach_key=None)
                self.entries.append(entry)
                self._save()
                self._start(entry)
            elif action == "enable":
                if not entry or type(settings.get("enabled")) is not bool:
                    raise ValueError("Select a saved connection and enabled true/false")
                old = self.workers.pop(code, None)
                if old:
                    old.stop.set()
                entry["enabled"] = settings["enabled"]
                self._save()
                if entry["enabled"]:
                    self._start(entry)
            else:
                raise ValueError("Unknown coaching action")

    def pin(self, entry, key):
        with self.lock:
            if entry.get("coach_key") and entry["coach_key"] != key:
                raise ValueError("Coach identity changed; connection blocked")
            if not entry.get("coach_key"):
                entry["coach_key"] = key
                self._save()

    def snapshot(self):
        with self.lock:
            return {"mode": "trainer-data", "recording": self.spool.snapshot() if self.spool else None, "connections": [
                dict(code=e["code"], enabled=e["enabled"], **(
                    self.workers[e["code"]].snapshot() if e["code"] in self.workers else
                    {"status": "Disabled", "ok": False, "heartbeat_age_s": None})) for e in self.entries]}

    def publish(self, bridge, now):
        if not self.spool or now < self.next_capture:
            return
        self.next_capture = now + 1
        codes = [e["code"] for e in list(self.entries) if e["enabled"]]
        if codes:
            from .remote_data import trainer_snapshot
            self.spool.publish(codes, trainer_snapshot(bridge, now))

    def close(self):
        with self.lock:
            workers = list(self.workers.values())
            self.closed = True
            for worker in workers:
                worker.stop.set()
        deadline = time.monotonic() + 3
        for worker in workers:
            worker.join(timeout=max(0, deadline-time.monotonic()))
        if self.spool:
            self.spool.close()


class ClientLink(threading.Thread):
    def __init__(self, owner, entry):
        super().__init__(daemon=True, name="ftms56-coach-link")
        self.owner, self.entry = owner, entry
        self.stop = threading.Event()
        self.status = "Connecting"
        self.last_pong = None
        self.ws = None
        self.data_status = "Waiting for encrypted session"
        self.last_ack = None

    def snapshot(self):
        age = None if self.last_pong is None else time.monotonic() - self.last_pong
        ok = self.status == "OK" and age is not None and age < protocol.STALE
        return {"status": self.status if not (self.status == "OK" and not ok) else "Heartbeat overdue",
                "ok": ok, "heartbeat_age_s": None if age is None else round(age, 1),
                "data_status": self.data_status, "last_ack": self.last_ack}

    def run(self):
        delay = 1
        while not self.stop.is_set():
            self.last_pong = None
            try:
                self.status = "Connecting"
                coach, client = protocol.split_code(self.entry["code"])
                route = protocol.resolve(self.entry["directory"], coach)
                self.owner.pin(self.entry, route["coach_public_key"])
                with protocol.connect(route["relay"] + "/v1/client/" + coach) as ws:
                    self.ws = ws
                    session = protocol.authenticate(ws, "client", coach, self.entry, client)
                    self.status = "Waiting for coach approval"
                    welcomed = False
                    data = None
                    data_request = None
                    opened = set()
                    last_data = 0
                    pending = {}
                    last_send = 0
                    started = time.monotonic()
                    delay = 1
                    while not self.stop.is_set():
                        now = time.monotonic()
                        if not welcomed and now - last_send >= protocol.INTERVAL:
                            protocol.send(ws, {"type": "ping", "nonce": secrets.token_hex(16)})
                            last_send = now
                        if welcomed and now - last_send >= protocol.INTERVAL:
                            nonce = secrets.token_hex(16)
                            pending[nonce] = now
                            protocol.send(ws, {"type": "peer", "message": protocol.signed(self.entry["private_key"],
                                {"type": "ping", "session": session, "nonce": nonce})})
                            last_send = now
                        if welcomed and now - (self.last_pong or started) > protocol.STALE:
                            raise TimeoutError("Coach heartbeat timed out")
                        if data and data.box and self.owner.spool:
                            if data_request and now-data_request["sent"] > protocol.STALE:
                                raise TimeoutError("Coach recording acknowledgement timed out")
                            if data_request is None and now-last_data >= 1:
                                spool = self.owner.spool
                                record = spool.next(self.entry["code"])
                                payload = {"type":"sync", "live":None, "archive":None}
                                latest = spool.latest
                                if latest and now-latest[0] <= 3:
                                    payload["live"] = latest[1]
                                if record:
                                    stream = record["stream"]
                                    if stream not in opened:
                                        payload["archive"] = {"type":"open", "stream":stream, "first_seq":record["first_seq"]}
                                        maximum = record["last_seq"]
                                    else:
                                        if not record["events"]:
                                            raise ValueError("Recording backlog is missing samples")
                                        payload["archive"] = {"type":"batch", "stream":stream, "events":record["events"]}
                                        maximum = record["events"][-1]["seq"]
                                else:
                                    maximum = None
                                protocol.send(ws, {"type":"peer", "message":protocol.signed(self.entry["private_key"], data.encrypt(payload))})
                                data_request = dict(sent=now, archive=payload["archive"], maximum=maximum)
                                last_data = now
                        try:
                            message = json.loads(ws.recv(timeout=.5))
                        except TimeoutError:
                            continue
                        if message["type"] == "error":
                            raise ValueError(message.get("error", "Connection rejected"))
                        if message["type"] != "peer":
                            continue
                        body = protocol.verified(self.entry["coach_key"], message["message"], session)
                        if body["type"] == "welcome":
                            if body.get("client_code") != client or body.get("coach_code") != coach:
                                raise ValueError("Wrong coach/client identity")
                            welcomed = True
                            started = now
                            self.status = "Checking heartbeat"
                            if body.get("data_protocol") == "ftms56-data-v1":
                                from .remote_data import DataSession
                                data = DataSession(session, "client")
                                data.establish(body["data_key"])
                                protocol.send(ws, {"type":"peer", "message":protocol.signed(self.entry["private_key"],
                                    {"type":"data-key", "session":session, "protocol":"ftms56-data-v1", "public_key":data.public})})
                                self.data_status = "Encrypted trainer data connected"
                            else:
                                self.data_status = "Coach update required for trainer data"
                        elif body["type"] == "encrypted":
                            if data is None or data_request is None:
                                raise ValueError("Unexpected recording acknowledgement")
                            reply = data.decrypt(body)
                            if reply.get("type") != "ack":
                                raise ValueError("Invalid recording acknowledgement")
                            archive = data_request["archive"]
                            if archive:
                                if reply.get("stream") != archive["stream"]:
                                    raise ValueError("Wrong recording acknowledgement")
                                self.owner.spool.ack(self.entry["code"], archive["stream"], reply["ack"], data_request["maximum"])
                                opened.add(archive["stream"])
                                self.last_ack = reply["ack"]
                            data_request = None
                        elif welcomed and body["type"] == "ping":
                            protocol.send(ws, {"type": "peer", "message": protocol.signed(self.entry["private_key"],
                                {"type": "pong", "session": session, "nonce": body["nonce"]})})
                        elif welcomed and body["type"] == "pong" and body.get("nonce") in pending:
                            sent = pending.pop(body["nonce"])
                            if now - sent <= protocol.STALE:
                                self.last_pong = now
                                self.status = "OK"
                        pending = {n:t for n,t in pending.items() if now - t <= protocol.STALE}
            except Exception as exc:
                # No packet/key material or raw handshake headers in status/logs.
                self.status = str(exc) if isinstance(exc, (ValueError, TimeoutError)) else "Coach unavailable; retrying"
            finally:
                self.ws = None
                self.last_pong = None
                self.data_status = "Offline; recorded samples retained"
            if self.stop.wait(delay):
                break
            delay = min(15, delay * 2)


def main(argv=None):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from importlib.resources import files
    import signal
    parser = argparse.ArgumentParser(description="Portable ftms56 coach connection test (no trainer required)")
    parser.add_argument("--port", type=int, default=36865)
    parser.add_argument("--state-file", type=Path, default=default_path())
    parser.add_argument("--directory", default="https://ftms.wimsey.co")
    args = parser.parse_args(argv)
    manager = RemoteClients(args.state_file, args.directory)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def response(self, code, body, mime="application/json"):
            data = json.dumps(body).encode() if mime == "application/json" else body
            self.send_response(code); self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data))); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(data)
        def trusted(self):
            return self.headers.get("Host") in (f"localhost:{args.port}", f"127.0.0.1:{args.port}")
        def do_GET(self):
            if not self.trusted(): return self.response(403, {"error": "Invalid host"})
            if self.path == "/": return self.response(200, files("ftms56").joinpath("remote.html").read_bytes(), "text/html; charset=utf-8")
            if self.path == "/api/coaching": return self.response(200, manager.snapshot())
            self.response(404, {"error": "Not found"})
        def do_POST(self):
            if not self.trusted() or self.headers.get("Origin", "http://"+self.headers.get("Host", "")) != "http://"+self.headers.get("Host", ""):
                return self.response(403, {"error": "Invalid origin"})
            if self.path != "/api/coaching": return self.response(404, {"error": "Not found"})
            try:
                n=int(self.headers.get("Content-Length",0))
                if not 0<n<8192 or self.headers.get("Content-Type") != "application/json": raise ValueError("JSON body required")
                manager.action(json.loads(self.rfile.read(n)))
                self.response(200, manager.snapshot())
            except (ValueError, RuntimeError, OSError) as exc: self.response(400, {"error": str(exc)})
    server = ThreadingHTTPServer(("127.0.0.1",args.port),Handler)
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,lambda *a:threading.Thread(target=server.shutdown,daemon=True).start())
    print(f"ftms56 connection setup: http://localhost:{args.port}",flush=True)
    try: server.serve_forever()
    finally: server.server_close();manager.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
