"""Bounded durable outgoing samples; independent contiguous ACK per destination."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import sqlite3
import threading
import time
import uuid

from .coach.store import sequence, valid_id
from .remote_data import validate_snapshot


class Spool:
    MAX_SAMPLES = 100_000  # About 28 hours at 1 Hz if a destination stays offline.

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600); os.close(fd)
        if os.name != 'nt': self.path.chmod(0o600)
        self.stream = str(uuid.uuid4())
        self.queue = queue.Queue(maxsize=120)
        self.stop = threading.Event()
        self.error = None
        self.dropped = 0
        self.latest = None
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, last_seq INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS samples(stream TEXT, seq INTEGER, payload TEXT NOT NULL, PRIMARY KEY(stream,seq));
                CREATE TABLE IF NOT EXISTS subscriptions(code TEXT, stream TEXT, first_seq INTEGER NOT NULL, ack INTEGER NOT NULL,
                                                         PRIMARY KEY(code,stream));
            ''')
        with self.db() as db:
            self.queued = db.execute('SELECT count(*) FROM samples').fetchone()[0]
        self.worker = threading.Thread(target=self._run, daemon=True, name='ftms56-data-spool')
        self.worker.start()

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        try:
            with db: yield db
        finally: db.close()

    def publish(self, codes, sample):
        # Called by the trainer loop. No filesystem or network work here.
        self.latest = (time.monotonic(), sample)
        try: self.queue.put_nowait((tuple(codes), sample))
        except queue.Full: self.dropped += 1; self.error = 'Capture queue full; samples omitted'

    def _run(self):
        while not self.stop.is_set() or not self.queue.empty():
            try: codes, sample = self.queue.get(timeout=.2)
            except queue.Empty: continue
            try:
                self.append(codes, sample)
            except (OSError, ValueError, sqlite3.Error):
                self.dropped += 1
                self.error = 'Recording storage unavailable/full; samples omitted'
            finally: self.queue.task_done()

    def append(self, codes, sample):
        validate_snapshot(sample)
        if not codes: return
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT count(*) FROM samples').fetchone()[0] >= self.MAX_SAMPLES:
                raise ValueError('Spool full')
            for code in codes:
                stream = str(uuid.uuid5(uuid.UUID(self.stream), code))
                db.execute('INSERT OR IGNORE INTO sessions VALUES (?,0)', (stream,))
                seq = db.execute('SELECT last_seq+1 FROM sessions WHERE id=?', (stream,)).fetchone()[0]
                sequence(str(seq))
                db.execute('UPDATE sessions SET last_seq=? WHERE id=?', (seq, stream))
                db.execute('INSERT INTO samples VALUES (?,?,?)', (stream, seq, json.dumps(sample, separators=(',', ':'))))
                db.execute('INSERT OR IGNORE INTO subscriptions VALUES (?,?,1,0)', (code, stream))
            self.queued = db.execute('SELECT count(*) FROM samples').fetchone()[0]

    def next(self, code):
        with self.db() as db:
            row = db.execute('SELECT s.*,n.last_seq FROM subscriptions s JOIN sessions n ON n.id=s.stream '
                             'WHERE s.code=? AND s.ack<n.last_seq ORDER BY n.rowid LIMIT 1', (code,)).fetchone()
            if not row: return None
            result = dict(row)
            rows = db.execute('SELECT seq,payload FROM samples WHERE stream=? AND seq>? ORDER BY seq LIMIT 4',
                              (row['stream'], row['ack'])).fetchall()
            result['events'] = [dict(seq=str(r['seq']), payload=json.loads(r['payload'])) for r in rows]
            for key in ('ack', 'first_seq', 'last_seq'): result[key] = str(result[key])
            return result

    def ack(self, code, stream, value, maximum):
        valid_id(stream); ack = sequence(value, allow_zero=True)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT ack FROM subscriptions WHERE code=? AND stream=?', (code, stream)).fetchone()
            if not row or ack < row['ack'] or ack > int(maximum):
                raise ValueError('Coach checkpoint conflicts with retained recording')
            db.execute('UPDATE subscriptions SET ack=? WHERE code=? AND stream=?', (ack, code, stream))
            floor = db.execute('SELECT min(ack) FROM subscriptions WHERE stream=?', (stream,)).fetchone()[0]
            db.execute('DELETE FROM samples WHERE stream=? AND seq<=?', (stream, floor))
            self.queued = db.execute('SELECT count(*) FROM samples').fetchone()[0]

    def snapshot(self):
        return dict(queued_samples=self.queued, capture_queue=self.queue.qsize(), dropped_samples=self.dropped, error=self.error)

    def close(self):
        self.stop.set(); self.worker.join(timeout=3)
