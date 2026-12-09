"""Local coach identity, roster and transactional receive checkpoints.

Transport must authenticate a client before using the journal interface. There
is intentionally no public HTTP ingest endpoint in this initial management app.
"""
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import uuid


MAX_SEQUENCE = (1 << 63) - 1  # Positive range of SQLite's signed 64-bit INTEGER.


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def new_code():
    return f"{secrets.randbelow(100_000_000):08d}"


def sequence(value, *, allow_zero=False):
    if not isinstance(value, str) or not re.fullmatch(r"0|[1-9][0-9]{0,18}", value):
        raise ValueError("Sequence must be a canonical decimal string")
    number = int(value)
    if not (0 if allow_zero else 1) <= number <= MAX_SEQUENCE:
        raise ValueError("Sequence outside the signed 64-bit range")
    return number


def valid_id(value):
    if not isinstance(value, str):
        raise ValueError("Expected a UUID string")
    try:
        result = str(uuid.UUID(value))
    except ValueError:
        raise ValueError("Expected a UUID string") from None
    if result != value:
        raise ValueError("Use canonical lowercase UUIDs")
    return value


class Store:
    def __init__(self, state_dir):
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            self.state_dir.chmod(0o700)
        self.path = self.state_dir / "coach.sqlite3"
        # Restrict the file before sqlite opens it; the identity key lives here.
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        if os.name != "nt":
            self.path.chmod(0o600)
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS coach_profile (
                    id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL,
                    email TEXT NOT NULL, phone TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS coach (
                    id INTEGER PRIMARY KEY CHECK(id=1), code TEXT NOT NULL,
                    public_key TEXT NOT NULL, private_key BLOB NOT NULL,
                    directory TEXT NOT NULL, registered INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clients (
                    code TEXT PRIMARY KEY, name TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS client_keys (
                    client_code TEXT PRIMARY KEY REFERENCES clients(code),
                    public_key TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS streams (
                    client_code TEXT NOT NULL REFERENCES clients(code),
                    stream_id TEXT NOT NULL, workout_id TEXT NOT NULL,
                    first_seq INTEGER NOT NULL, ack_seq INTEGER NOT NULL,
                    PRIMARY KEY(client_code, stream_id)
                );
                CREATE TABLE IF NOT EXISTS events (
                    client_code TEXT NOT NULL, stream_id TEXT NOT NULL,
                    seq INTEGER NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(client_code, stream_id, seq),
                    FOREIGN KEY(client_code, stream_id)
                        REFERENCES streams(client_code, stream_id)
                );
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    def identity(self, directory):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM coach WHERE id=1").fetchone()
            if row:
                if row["directory"] != directory:
                    raise ValueError("This coach identity belongs to another directory; use a separate state directory")
                return dict(row)
            key = Ed25519PrivateKey.generate()
            public = base64.b64encode(key.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
            private = key.private_bytes(serialization.Encoding.Raw,
                                        serialization.PrivateFormat.Raw,
                                        serialization.NoEncryption())
            db.execute("INSERT INTO coach VALUES (1,?,?,?,?,0,?)",
                       (new_code(), public, private, directory, utc_now()))
            return dict(db.execute("SELECT * FROM coach WHERE id=1").fetchone())

    def registration_payload(self, directory):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        identity = self.identity(directory)
        message = f"ftms56:register:v1\n{identity['code']}\n{identity['public_key']}".encode()
        signature = Ed25519PrivateKey.from_private_bytes(identity["private_key"]).sign(message)
        return {"coach_code": identity["code"], "public_key": identity["public_key"],
                "signature": base64.b64encode(signature).decode()}

    def registration_collision(self):
        with self.db() as db:
            db.execute("UPDATE coach SET code=? WHERE id=1 AND registered=0", (new_code(),))

    def registered(self):
        with self.db() as db:
            db.execute("UPDATE coach SET registered=1 WHERE id=1")

    def add_client(self, name):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError("Enter a client name of 1–100 characters")
        with self.db() as db:
            for _ in range(100):
                code = new_code()
                try:
                    db.execute("INSERT INTO clients(code,name,created_at) VALUES (?,?,?)",
                               (code, name.strip(), utc_now()))
                    return code
                except sqlite3.IntegrityError:
                    continue
        raise RuntimeError("Could not allocate a unique client code")

    def set_active(self, code, active):
        if not isinstance(active, bool):
            raise ValueError("Active must be true or false")
        with self.db() as db:
            if not db.execute("UPDATE clients SET active=? WHERE code=?", (int(active), code)).rowcount:
                raise ValueError("Unknown client")

    def save_profile(self, name, email, phone=""):
        fields = ((name, 100, "Coach Name"), (email, 254, "Email"), (phone, 50, "Phone"))
        for value, limit, label in fields:
            if not isinstance(value, str) or len(value.strip()) > limit or any(ord(c) < 32 for c in value):
                raise ValueError(f"Enter a valid {label} (maximum {limit} characters)")
        name, email, phone = name.strip(), email.strip(), phone.strip()
        if not name:
            raise ValueError("Coach Name is required")
        if not re.fullmatch(r"[^\s@]+@[^\s@]+", email):
            raise ValueError("A valid Email is required")
        with self.db() as db:
            db.execute("INSERT INTO coach_profile VALUES (1,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                       "name=excluded.name,email=excluded.email,phone=excluded.phone", (name, email, phone))

    def snapshot(self):
        with self.db() as db:
            profile = db.execute("SELECT name,email,phone FROM coach_profile WHERE id=1").fetchone()
            coach = db.execute("SELECT code,public_key,directory,registered,created_at FROM coach WHERE id=1").fetchone()
            clients = [dict(row) for row in db.execute("SELECT c.*,k.public_key FROM clients c LEFT JOIN client_keys k ON k.client_code=c.code ORDER BY created_at,code")]
            streams = []
            for row in db.execute("SELECT s.*,count(e.seq) event_count FROM streams s LEFT JOIN events e "
                                  "USING(client_code,stream_id) GROUP BY s.client_code,s.stream_id"):
                value = dict(row)
                for key in ("first_seq", "ack_seq"):
                    value[key] = str(value[key])
                streams.append(value)
        return {"coach": dict(coach) if coach else None, "clients": clients, "streams": streams,
                "profile": dict(profile) if profile else {"name": "", "email": "", "phone": ""}}

    def csv_rows(self, code, stream):
        """Stream a CSV export without buffering a whole recording in memory."""
        import csv
        import io
        valid_id(stream)
        if not isinstance(code, str) or not re.fullmatch(r"[0-9]{8}", code):
            raise ValueError("Invalid client code")
        with self.db() as db:
            if not db.execute("SELECT 1 FROM streams WHERE client_code=? AND stream_id=?", (code, stream)).fetchone():
                raise ValueError("Unknown recording")
        def rows():
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            def emit(values):
                writer.writerow(values)
                result = output.getvalue().encode("utf-8")
                output.seek(0); output.truncate(0)
                return result
            yield emit(["sequence", "time_utc", "power_w", "cadence_rpm", "speed_mps", "virtual_gear", "gear_label", "gear_ratio", "gear_range"])
            with self.db() as db:
                for row in db.execute("SELECT seq,payload FROM events WHERE client_code=? AND stream_id=? ORDER BY seq", (code, stream)):
                    sample = json.loads(row["payload"])
                    devices = sample.get("devices", {})
                    ftms, shift = devices.get("ftms", {}), devices.get("vshifters", {})
                    values = [row["seq"], sample.get("time"), ftms.get("power_w"), ftms.get("cadence_rpm"), ftms.get("speed_mps"),
                              shift.get("gear"), shift.get("label"), shift.get("ratio"), shift.get("gear_range")]
                    values = ["'"+v if isinstance(v,str) and v.startswith(("=","+","-","@","\t","\r")) else v for v in values]
                    yield emit(values)
        return rows()

    def approve_key(self, code, key):
        if not isinstance(key, str) or len(base64.b64decode(key, validate=True)) != 32:
            raise ValueError("Invalid client public key")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._active_client(db, code)
            old = db.execute("SELECT public_key FROM client_keys WHERE client_code=?", (code,)).fetchone()
            if old and old["public_key"] != key:
                raise ValueError("Reset the existing device pairing first")
            db.execute("INSERT OR IGNORE INTO client_keys VALUES (?,?)", (code, key))

    def reset_key(self, code):
        with self.db() as db:
            db.execute("DELETE FROM client_keys WHERE client_code=?", (code,))

    @staticmethod
    def _active_client(db, code):
        row = db.execute("SELECT active FROM clients WHERE code=?", (code,)).fetchone()
        if not row or not row["active"]:
            raise ValueError("Client is unknown or disabled")

    def begin_stream(self, client_code, workout_id, stream_id, first_seq="1"):
        valid_id(workout_id)
        valid_id(stream_id)
        first = sequence(first_seq)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._active_client(db, client_code)
            old = db.execute("SELECT * FROM streams WHERE client_code=? AND stream_id=?",
                             (client_code, stream_id)).fetchone()
            if old:
                if old["workout_id"] != workout_id or old["first_seq"] != first:
                    raise ValueError("Stream identity or starting sequence conflict")
                return str(old["ack_seq"])
            db.execute("INSERT INTO streams VALUES (?,?,?,?,?)",
                       (client_code, stream_id, workout_id, first, first - 1))
        return str(first - 1)

    def receive(self, client_code, stream_id, events):
        """Commit a validated batch, then return the contiguous durable checkpoint.

        Call only after transport authentication. Conflicting replay rolls back
        the entire batch. Gaps are retained, but cannot advance the checkpoint.
        """
        valid_id(stream_id)
        if not isinstance(events, list) or not 1 <= len(events) <= 256:
            raise ValueError("Expected 1–256 journal events")
        prepared = []
        size = 0
        for event in events:
            if not isinstance(event, dict) or set(event) != {"seq", "payload"}:
                raise ValueError("Each journal event requires seq and payload")
            seq = sequence(event["seq"])
            if not isinstance(event["payload"], dict):
                raise ValueError("Event payload must be an object")
            payload = json.dumps(event["payload"], sort_keys=True, separators=(",", ":"), allow_nan=False)
            size += len(payload.encode())
            if size > 1024 * 1024:
                raise ValueError("Batch exceeds 1 MiB")
            prepared.append((seq, payload))
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._active_client(db, client_code)
            stream = db.execute("SELECT * FROM streams WHERE client_code=? AND stream_id=?",
                                (client_code, stream_id)).fetchone()
            if not stream:
                raise ValueError("Declare the stream before receiving events")
            for seq, payload in prepared:
                if seq < stream["first_seq"]:
                    raise ValueError("Event precedes authorized stream start")
                old = db.execute("SELECT payload FROM events WHERE client_code=? AND stream_id=? AND seq=?",
                                 (client_code, stream_id, seq)).fetchone()
                if old and old["payload"] != payload:
                    raise ValueError("Conflicting replay for an existing sequence")
                db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?)", (client_code, stream_id, seq, payload))
            ack = stream["ack_seq"]
            for row in db.execute("SELECT seq FROM events WHERE client_code=? AND stream_id=? AND seq>? ORDER BY seq",
                                  (client_code, stream_id, ack)):
                if row["seq"] != ack + 1:
                    break
                ack = row["seq"]
            db.execute("UPDATE streams SET ack_seq=? WHERE client_code=? AND stream_id=?", (ack, client_code, stream_id))
        # Context manager has committed with synchronous=FULL before returning.
        return str(ack)
