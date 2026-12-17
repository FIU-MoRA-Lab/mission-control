"""An immutable replication journal. SQLite commit is the acceptance boundary.

The active transport decides forwarding. No automatic archive eviction: capacity
exhaustion is explicit, and accepted original samples remain available locally.
"""
import hashlib
from contextlib import contextmanager
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

MAX_SAMPLE = 1024 * 1024
MAX_PAGE = 2 * 1024 * 1024
MAX_PAGE_ITEMS = 1024
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError("Node IDs must contain 1–64 letters, digits, underscores or hyphens")
    return value


class Store:
    def __init__(self, path, node, *, quota_bytes=1024**3):
        self.node = identifier(node)
        if quota_bytes < MAX_SAMPLE:
            raise ValueError("Journal quota must be at least 1 MiB")
        self.quota_bytes = quota_bytes
        self.lock = threading.RLock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA cache_size=-32768;
            PRAGMA wal_autocheckpoint=8192;
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS journal (
                idx INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL, origin TEXT NOT NULL, session TEXT NOT NULL,
                stream TEXT NOT NULL, seq INTEGER NOT NULL, destination TEXT NOT NULL,
                body BLOB NOT NULL, UNIQUE(kind, origin, session, stream, seq));
            CREATE TABLE IF NOT EXISTS receipts (
                target TEXT NOT NULL, sink TEXT NOT NULL, PRIMARY KEY(target, sink));
            CREATE TABLE IF NOT EXISTS cursors (
                peer TEXT NOT NULL, epoch TEXT NOT NULL, position INTEGER NOT NULL,
                PRIMARY KEY(peer, epoch));
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('node', ?)", (self.node,))
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('epoch', ?)", (uuid.uuid4().hex,))
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('bytes', '0')")
        if self.setting("node") != self.node:
            self.db.close()
            raise ValueError("Database belongs to a different node")
        self.epoch = self.setting("epoch")
        self.session = uuid.uuid4().hex

    def setting(self, key):
        with self.lock:
            return self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()[0]

    @contextmanager
    def transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    @property
    def tip(self):
        with self.lock:
            return self.db.execute("SELECT coalesce(max(idx), 0) FROM journal").fetchone()[0]

    def _insert(self, item, *, emit_receipt=True):
        if not isinstance(item, dict) or set(item) != {"id", "body"}:
            raise ValueError("Malformed journal item")
        body, key = item["body"], item["id"]
        if not isinstance(body, dict) or key != digest(body):
            raise ValueError("Journal checksum mismatch")
        encoded = canonical(body)
        if len(encoded) > MAX_SAMPLE:
            raise ValueError("A sample exceeds the 1 MiB encoded limit")
        if body.get("kind") not in {"sample", "position", "mission", "receipt"}:
            raise ValueError("Unknown message kind")
        for name in ("origin", "destination"):
            identifier(body.get(name))
        for name in ("session", "stream"):
            if not isinstance(body.get(name), str) or not 1 <= len(body[name]) <= 256:
                raise ValueError("Invalid stream/session")
        if type(body.get("seq")) is not int or not 1 <= body["seq"] <= 2**63 - 1:
            raise ValueError("Invalid sample sequence")
        if body["kind"] == "receipt":
            if set(body) != {"kind", "origin", "destination", "session", "stream", "seq", "target"}:
                raise ValueError("Invalid receipt")
            if not isinstance(body["target"], str) or not re.fullmatch(r"[0-9a-f]{64}", body["target"]):
                raise ValueError("Invalid receipt target")
        else:
            if set(body) != {"kind", "origin", "destination", "session", "stream", "seq", "sample", "expires_ns"}:
                raise ValueError("Invalid sample envelope")
            if not isinstance(body["sample"], dict):
                raise ValueError("Sample must be an object")
            expiry = body["expires_ns"]
            if expiry is not None and (type(expiry) is not int or not 0 < expiry <= 2**63 - 1):
                raise ValueError("Invalid expiry")
            if body["kind"] == "mission" and (expiry is None or type(body["sample"].get("revision")) is not int):
                raise ValueError("Mission updates need an expiry and integer revision")
        existing = self.db.execute("SELECT id FROM journal WHERE id=?", (key,)).fetchone()
        if existing:
            return False
        size = int(self.db.execute("SELECT value FROM settings WHERE key='bytes'").fetchone()[0])
        if size + len(encoded) > self.quota_bytes:
            raise OSError("Fleet journal quota exhausted; sample not accepted")
        # A reused source sequence with different contents is an error, not data loss.
        self.db.execute("INSERT INTO journal (id, kind, origin, session, stream, seq, destination, body) VALUES (?,?,?,?,?,?,?,?)",
                        (key, body["kind"], body["origin"], body["session"], body["stream"], body["seq"], body["destination"], encoded))
        self.db.execute("UPDATE settings SET value=? WHERE key='bytes'", (str(size + len(encoded)),))
        if body["kind"] == "receipt":
            self.db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)", (body["target"], body["origin"]))
        elif body["destination"] == self.node and emit_receipt:
            # The sample and final receipt are committed together, never on arrival alone.
            receipt = dict(kind="receipt", origin=self.node, destination=body["origin"],
                           session=body["session"], stream=key, seq=1, target=key)
            self._insert(dict(id=digest(receipt), body=receipt))
        return True

    def append(self, stream, sample, *, destination="gcs", kind="sample", expires_ns=None):
        return self.append_many(stream, [sample], destination=destination, kind=kind, expires_ns=expires_ns)[0]

    def append_many(self, stream, samples, *, destination="gcs", kind="sample", expires_ns=None):
        """Commit up to 128 samples atomically; none are accepted before commit."""
        if not isinstance(samples, list) or not 1 <= len(samples) <= 128:
            raise ValueError("A durable batch needs 1–128 samples")
        items = []
        with self.transaction():
            seq = self.db.execute("SELECT coalesce(max(seq),0)+1 FROM journal WHERE kind=? AND origin=? AND session=? AND stream=?",
                                  (kind, self.node, self.session, stream)).fetchone()[0]
            for offset, sample in enumerate(samples):
                body = dict(kind=kind, origin=self.node, session=self.session, stream=stream,
                            seq=seq + offset, destination=destination, sample=sample, expires_ns=expires_ns)
                item = dict(id=digest(body), body=body)
                self._insert(item)
                items.append(item)
        return items

    def cursor(self, peer, epoch):
        with self.lock:
            row = self.db.execute("SELECT position FROM cursors WHERE peer=? AND epoch=?", (peer, epoch)).fetchone()
            return row[0] if row else 0

    def page(self, after, *, max_bytes=256 * 1024, limit=128):
        if type(after) is not int or after < 0 or not 1 <= limit <= MAX_PAGE_ITEMS or not 0 < max_bytes <= MAX_PAGE:
            raise ValueError("Invalid journal page request")
        items, total = [], 0
        with self.lock:
            for row in self.db.execute("SELECT idx,id,body FROM journal WHERE idx>? ORDER BY idx LIMIT ?", (after, limit)):
                # Always allow one valid sample; Zenoh handles transport fragmentation.
                if items and total + len(row["body"]) > max_bytes:
                    break
                items.append([row["idx"], dict(id=row["id"], body=json.loads(row["body"]))])
                total += len(row["body"])
        return dict(epoch=self.epoch, after=after, through=items[-1][0] if items else after, items=items)

    def accept_page(self, peer, page):
        identifier(peer)
        epoch, after, through, items = (page[k] for k in ("epoch", "after", "through", "items"))
        if not isinstance(epoch, str) or not 1 <= len(epoch) <= 64 or type(after) is not int or after < 0:
            raise ValueError("Invalid page cursor")
        if type(through) is not int or not isinstance(items, list) or len(items) > MAX_PAGE_ITEMS:
            raise ValueError("Invalid page")
        with self.transaction():
            if after != self.cursor(peer, epoch):
                return False
            previous = after
            for index, item in items:
                if type(index) is not int or index <= previous:
                    raise ValueError("Non-increasing journal page")
                self._insert(item)
                previous = index
            if through != previous:
                raise ValueError("Page cursor does not match contents")
            self.db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?)", (peer, epoch, through))
        return True

    def accept_live(self, items):
        if not isinstance(items, list) or len(items) > 16:
            raise ValueError("Invalid live message batch")
        with self.transaction():
            for item in items:
                if item.get("body", {}).get("kind") not in {"position", "mission"}:
                    raise ValueError("Only positions and mission updates use the live lane")
                self._insert(item)

    def live_items(self):
        # Originated messages only: relay replicas must not amplify live broadcasts.
        with self.lock:
            rows = self.db.execute("""SELECT id,body FROM journal WHERE idx IN (
                SELECT max(idx) FROM journal WHERE origin=? AND kind IN ('position','mission')
                GROUP BY kind,stream,destination) ORDER BY idx DESC LIMIT 16""", (self.node,)).fetchall()
        now = time.time_ns()
        items, size = [], 0
        for row in rows:
            body = json.loads(row["body"])
            if body["expires_ns"] is not None and body["expires_ns"] <= now:
                continue
            if size + len(row["body"]) > 16384:
                continue  # Large mission objects still arrive through durable replication.
            items.append(dict(id=row["id"], body=body))
            size += len(row["body"])
        return items

    def records(self, *, after=0, origin=None, stream=None, limit=1000):
        clauses, params = ["kind != 'receipt'", "idx > ?"], [after]
        for field, value in (("origin", origin), ("stream", stream)):
            if value is not None:
                clauses.append(f"{field}=?")
                params.append(value)
        with self.lock:
            rows = self.db.execute("SELECT idx,id,body FROM journal WHERE " + " AND ".join(clauses) + " ORDER BY idx LIMIT ?", (*params, limit)).fetchall()
        return [dict(index=row["idx"], id=row["id"], **json.loads(row["body"])) for row in rows]

    def status(self):
        with self.lock:
            counts = dict(self.db.execute("SELECT kind,count(*) FROM journal GROUP BY kind").fetchall())
            pending = self.db.execute("""SELECT count(*) FROM journal j WHERE kind!='receipt' AND NOT EXISTS
                (SELECT 1 FROM receipts r WHERE r.target=j.id AND r.sink=j.destination)""").fetchone()[0]
            oldest = self.db.execute("SELECT min(idx) FROM journal WHERE kind!='receipt'").fetchone()[0]
            return dict(node=self.node, epoch=self.epoch, tip=self.tip, counts=counts,
                        pending=pending, logical_bytes=int(self.setting("bytes")),
                        quota_bytes=self.quota_bytes, oldest_index=oldest)

    def close(self):
        with self.lock:
            self.db.close()
