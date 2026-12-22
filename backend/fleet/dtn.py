"""DTN7/BPv7 adapter. DTN7 owns network retention, routing and retransmission.

SQLite holds the application archive, local API-handoff intentions and delivered
payload reassembly. There is no peer journal exchange or network retry engine.
"""
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import cbor2

from . import bpv7
from .store import identifier
from .wire import MAX_PACKET, decode, encode

LOG = logging.getLogger(__name__)
CHUNK_BYTES = 44000
MAX_PARTS = 64
HANDOFF_TIMEOUT = 10
DAEMON_LOG_BYTES = 2 * 1024**2


def _drain_daemon_log(output, path, limit=DAEMON_LOG_BYTES):
    """Keep a rolling diagnostic log while always draining the daemon pipe."""
    chunk_size = min(64 * 1024, limit)
    previous = path.with_suffix(".log.1")
    log = None
    with output:
        try:
            for candidate in (path, previous):
                if candidate.exists() and candidate.stat().st_size > limit:
                    with candidate.open("r+b") as oversized:
                        oversized.seek(-limit, 2)
                        tail = oversized.read(limit)
                        oversized.seek(0)
                        oversized.write(tail)
                        oversized.truncate()
            log = path.open("ab", buffering=0)
            size = log.tell()
            while chunk := output.read1(chunk_size):
                if size + len(chunk) > limit:
                    log.close()
                    path.replace(previous)
                    log = path.open("wb", buffering=0)
                    size = 0
                size += log.write(chunk)
        except OSError as exc:
            LOG.warning("DTN7 diagnostic log unavailable: %s", exc)
            while output.read1(chunk_size):
                pass
        finally:
            if log is not None:
                log.close()


class Api:
    def __init__(self, port):
        self.url = f"http://[::1]:{port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, path, data=None, *, limit=4 * 1024**2):
        request = urllib.request.Request(self.url + path, data=data,
                                         headers={"Content-Type": "application/cbor"} if data is not None else {})
        with self.opener.open(request, timeout=15) as response:
            body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("DTN7 API response exceeded bound")
        return body

    def json(self, path):
        return json.loads(self.call(path))


def daemon_args(config):
    dtn = config["dtn7"]
    for name in ("api_port", "cla_port"):
        if type(dtn[name]) is not int or not 1 <= dtn[name] <= 65535:
            raise ValueError("Invalid DTN7 port")
    if dtn.get("cla_bind", "127.0.0.1") not in {"127.0.0.1", "0.0.0.0"}:
        raise ValueError("cla_bind must be loopback or 0.0.0.0; use VPN/firewall for remote links")
    lifetime = dtn.get("lifetime_seconds", 86400)
    if type(lifetime) is not int or not 60 <= lifetime <= 30 * 86400:
        raise ValueError("Choose a DTN lifetime between one minute and 30 days")
    if not isinstance(dtn.get("peers", []), list):
        raise ValueError("DTN7 peers must be a list")
    args = [dtn["binary"], "-n", config["node"], "-D", "sled", "-W", dtn["workdir"],
            "-r", "epidemic", "--disable_nd", "-i", "0", "-j", "500ms", "-6",
            "-w", str(dtn["api_port"]), "-C", f"tcp:port={dtn['cla_port']}:bind={dtn.get('cla_bind', '127.0.0.1')}:refuse-existing-bundles=true"]
    for peer in dtn.get("peers", []):
        if not isinstance(peer, str) or not peer.startswith("tcp://"):
            raise ValueError("DTN7 peers must be tcp://host:port/node URLs")
        args += ["-s", peer]
    return args


class DtnNode:
    def __init__(self, store, key, config):
        self.store, self.key, self.config = store, key, config
        self.settings = config["dtn7"]
        self.allowed = set(config.get("peers", [])) - {store.node}
        self.endpoint = f"dtn://{store.node}/fleet"
        self.api = Api(self.settings["api_port"])
        self.stop = threading.Event()
        self.worker = None
        self.process = None
        self.log_worker = None
        self.errors = 0
        self.last_error = ""
        self._batch_since = 0.0
        self._next_data = 0.0
        self._count = dict(submitted_bundles=0, imported_bundles=0, imported_records=0, application_acks=0)
        daemon_args(config)
        rate = config.get("bytes_per_second", 16384)
        if type(rate) is not int or not 1024 <= rate <= 100 * 1024**2:
            raise ValueError("Choose bytes_per_second between 1 KiB/s and 100 MiB/s")
        with store.lock:
            store.db.executescript("""
                CREATE TABLE IF NOT EXISTS dtn_state (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
                INSERT OR IGNORE INTO dtn_state VALUES ('cursor',0);
                INSERT OR IGNORE INTO dtn_state VALUES ('sequence',0);
                CREATE TABLE IF NOT EXISTS dtn_outbox (
                    id INTEGER PRIMARY KEY, batch TEXT NOT NULL, part INTEGER NOT NULL,
                    destination TEXT NOT NULL, bid TEXT NOT NULL UNIQUE, packet BLOB,
                    handed_off INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(batch,part));
                CREATE TABLE IF NOT EXISTS dtn_parts (
                    batch TEXT NOT NULL, sender TEXT NOT NULL, part INTEGER NOT NULL,
                    total INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY(batch,sender,part));
                CREATE TABLE IF NOT EXISTS dtn_completed (
                    batch TEXT NOT NULL, sender TEXT NOT NULL, PRIMARY KEY(batch,sender));
            """)

    def _queue(self, message):
        """Called inside the archive transaction; intents and archive commit together."""
        destination = identifier(message["destination"])
        if destination not in self.allowed:
            raise ValueError("Destination is not enrolled in this fleet")
        wire = encode(message, self.key)
        batch = hashlib.sha256(wire).hexdigest()
        count = (len(wire) + CHUNK_BYTES - 1) // CHUNK_BYTES
        if count > MAX_PARTS:
            raise ValueError("Application batch exceeds reassembly limit")
        sequence = self.store.db.execute("SELECT value FROM dtn_state WHERE key='sequence'").fetchone()[0]
        for part in range(count):
            if self.store.db.execute("SELECT 1 FROM dtn_outbox WHERE batch=? AND part=?", (batch, part)).fetchone():
                continue
            sequence += 1
            payload = cbor2.dumps(["mission-fleet", 1, batch, part, count, wire[part * CHUNK_BYTES:(part + 1) * CHUNK_BYTES]])
            bid, packet = bpv7.create(f"dtn://{self.store.node}/", f"dtn://{destination}/fleet", sequence, payload,
                                     lifetime_ms=self.settings.get("lifetime_seconds", 86400) * 1000)
            self.store.db.execute("INSERT INTO dtn_outbox (batch,part,destination,bid,packet) VALUES (?,?,?,?,?)",
                                  (batch, part, destination, bid, packet))
        self.store.db.execute("UPDATE dtn_state SET value=? WHERE key='sequence'", (sequence,))

    def stage(self):
        """Only own, unacknowledged samples enter DTN; relays are native DTN7 nodes."""
        with self.store.transaction():
            cursor = self.store.db.execute("SELECT value FROM dtn_state WHERE key='cursor'").fetchone()[0]
            rows = self.store.db.execute("""SELECT j.idx,j.id,j.body,j.destination FROM journal j
                WHERE j.idx>? AND j.origin=? AND j.kind!='receipt' AND j.destination!=?
                AND NOT EXISTS (SELECT 1 FROM receipts r WHERE r.target=j.id AND r.sink=j.destination)
                ORDER BY j.idx LIMIT 128""", (cursor, self.store.node, self.store.node)).fetchall()
            if not rows:
                self.store.db.execute("UPDATE dtn_state SET value=? WHERE key='cursor'", (self.store.tip,))
                self._batch_since = 0
                return False
            now = time.monotonic()
            if not self._batch_since:
                self._batch_since = now
            if len(rows) < 128 and now - self._batch_since < .1:
                return False
            destination = rows[0]["destination"]
            chosen = []
            size = 0
            for row in rows:
                if row["destination"] != destination or (chosen and size + len(row["body"]) > 256 * 1024):
                    break
                chosen.append(row)
                size += len(row["body"])
            message = dict(version=1, type="records", sender=self.store.node, destination=destination,
                           items=[dict(id=row["id"], body=json.loads(row["body"])) for row in chosen])
            self._queue(message)
            self.store.db.execute("UPDATE dtn_state SET value=? WHERE key='cursor'", (chosen[-1]["idx"],))
            self._batch_since = 0
        return True

    def _confirmed(self, bid):
        # /insert returns before its async disk write. Require durable metadata
        # plus a readable, CRC-valid retained body, or a completed tombstone.
        def state():
            return next((line[len(bid) + 1:] for line in self.api.json('/status/store?' + urllib.parse.urlencode({'bid': bid})) if line.startswith(bid + ' ')), '')
        status = state()
        if 'Deleted' in status:
            return True
        if 'ForwardPending' not in status:
            return False
        try:
            return bpv7.decode(self.api.call('/download?' + bid, limit=bpv7.MAX_BUNDLE_BYTES))['id'] == bid
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            return 'Deleted' in state()

    def _renew_handoff(self, row):
        """Renew only an unconfirmed LOCAL API intent, never a handed-off packet.

        A partial sled write can leave an ID that /insert rejects forever. Keep
        the authenticated frame and record identities, but use a fresh BPv7 ID.
        Application deduplication handles any eventual duplicate arrival.
        """
        original = bpv7.decode(row['packet'])
        with self.store.transaction():
            current = self.store.db.execute('SELECT handed_off,bid FROM dtn_outbox WHERE id=?', (row['id'],)).fetchone()
            if current['handed_off'] or current['bid'] != row['bid']:
                return
            sequence = self.store.db.execute("SELECT value FROM dtn_state WHERE key='sequence'").fetchone()[0] + 1
            bid, packet = bpv7.create(original['source'], original['destination'], sequence, original['payload'],
                                     lifetime_ms=self.settings.get('lifetime_seconds', 86400) * 1000)
            self.store.db.execute("UPDATE dtn_state SET value=? WHERE key='sequence'", (sequence,))
            self.store.db.execute('UPDATE dtn_outbox SET bid=?,packet=?,attempts=attempts+1 WHERE id=?', (bid, packet, row['id']))

    def submit(self):
        with self.store.lock:
            row = self.store.db.execute("SELECT id,bid,packet FROM dtn_outbox WHERE handed_off=0 ORDER BY id LIMIT 1").fetchone()
        if row is None or time.monotonic() < self._next_data:
            return False
        if not self._confirmed(row["bid"]):
            self.api.call("/insert", row["packet"])
            deadline = time.monotonic() + HANDOFF_TIMEOUT
            while not self.stop.is_set() and time.monotonic() < deadline:
                if self._confirmed(row["bid"]):
                    break
                self.stop.wait(.01)
            else:
                if not self.stop.is_set():
                    self._renew_handoff(row)
                raise RuntimeError("DTN7 local handoff unconfirmed; retrying with a fresh local bundle ID")
        with self.store.transaction():
            self.store.db.execute("UPDATE dtn_outbox SET handed_off=1,packet=NULL,attempts=attempts+1 WHERE id=?", (row["id"],))
        self._next_data = time.monotonic() + len(row["packet"]) / self.config.get("bytes_per_second", 16384)
        self._count["submitted_bundles"] += 1
        return True

    def _accept_payload(self, bundle):
        source = bundle["source"]
        if not source.startswith("dtn://"):
            raise ValueError("Unexpected BPv7 source")
        sender = source[6:].split("/", 1)[0]
        if sender not in self.allowed or bundle["destination"] != self.endpoint:
            raise ValueError("Unexpected BPv7 source/destination")
        frame = cbor2.loads(bundle["payload"])
        if not isinstance(frame, list) or len(frame) != 6 or frame[:2] != ["mission-fleet", 1]:
            raise ValueError("Unknown DTN application frame")
        _, _, batch, part, total, chunk = frame
        if not isinstance(batch, str) or len(batch) != 64 or type(part) is not int or type(total) is not int or not 0 <= part < total <= MAX_PARTS or not isinstance(chunk, bytes) or len(chunk) > CHUNK_BYTES:
            raise ValueError("Malformed DTN application fragment")
        with self.store.transaction():
            if self.store.db.execute("SELECT 1 FROM dtn_completed WHERE batch=? AND sender=?", (batch, sender)).fetchone():
                return
            old = self.store.db.execute("SELECT total,data FROM dtn_parts WHERE batch=? AND sender=? AND part=?", (batch, sender, part)).fetchone()
            if old and (old["total"] != total or old["data"] != chunk):
                raise ValueError("Conflicting DTN fragment")
            self.store.db.execute("INSERT OR IGNORE INTO dtn_parts VALUES (?,?,?,?,?)", (batch, sender, part, total, chunk))
            parts = self.store.db.execute("SELECT part,total,data FROM dtn_parts WHERE batch=? AND sender=? ORDER BY part", (batch, sender)).fetchall()
            if len(parts) != total:
                return
            if any(row["part"] != index or row["total"] != total for index, row in enumerate(parts)):
                raise ValueError("Invalid fragment sequence")
            wire = b"".join(row["data"] for row in parts)
            if len(wire) > MAX_PACKET + 4096 or hashlib.sha256(wire).hexdigest() != batch:
                raise ValueError("DTN batch digest mismatch")
            message = decode(wire, self.key)
            if message.get("version") != 1 or message.get("sender") != sender or message.get("destination") != self.store.node:
                raise ValueError("Application envelope does not match BPv7 addressing")
            if message.get("type") == "records":
                items = message.get("items")
                if not isinstance(items, list) or not 1 <= len(items) <= 128:
                    raise ValueError("Invalid DTN record batch")
                ids = []
                for item in items:
                    body = item["body"]
                    if body.get("origin") != sender or body.get("destination") != self.store.node or body.get("kind") == "receipt":
                        raise ValueError("Invalid record addressing")
                    self.store._insert(item, emit_receipt=False)
                    ids.append(item["id"])
                    self.store.db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)", (item["id"], self.store.node))
                # This receipt means application archive commit, not mere DTN arrival.
                self._queue(dict(version=1, type="stored", sender=self.store.node, destination=sender, ids=ids))
                self._count["imported_records"] += len(items)
            elif message.get("type") == "stored":
                ids = message.get("ids")
                if not isinstance(ids, list) or not 1 <= len(ids) <= 128:
                    raise ValueError("Invalid application receipt")
                for key in ids:
                    row = self.store.db.execute("SELECT origin,destination FROM journal WHERE id=?", (key,)).fetchone()
                    if row is None or row["origin"] != self.store.node or row["destination"] != sender:
                        raise ValueError("Receipt does not match a local sample")
                    self.store.db.execute("INSERT OR IGNORE INTO receipts VALUES (?,?)", (key, sender))
                self._count["application_acks"] += len(ids)
            else:
                raise ValueError("Unknown DTN application message")
            self.store.db.execute("INSERT INTO dtn_completed VALUES (?,?)", (batch, sender))
            self.store.db.execute("DELETE FROM dtn_parts WHERE batch=? AND sender=?", (batch, sender))

    def receive(self):
        # Do not register /fleet as an AA or pop /endpoint: those APIs remove
        # before our archive commit. Unregistered local EIDs stay in sled with
        # DispatchPending; download is non-destructive, then delete after commit.
        ids = self.api.json("/status/bundles/filtered?" + urllib.parse.urlencode(dict(addr=self.endpoint)))
        processed = 0
        for bid in ids[:32]:
            packet = self.api.call("/download?" + bid, limit=bpv7.MAX_BUNDLE_BYTES)
            bundle = bpv7.decode(packet)
            if bundle["destination"] != self.endpoint:
                continue
            self._accept_payload(bundle)
            self.api.call("/delete?" + bid)
            processed += 1
            self._count["imported_bundles"] += 1
        return processed

    def _spawn_daemon(self):
        workdir = Path(self.settings["workdir"])
        workdir.mkdir(parents=True, exist_ok=True)
        workdir.chmod(0o700)
        if self.log_worker:
            self.log_worker.join()
        self.process = subprocess.Popen(daemon_args(self.config), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        self.log_worker = threading.Thread(target=_drain_daemon_log,
                                           args=(self.process.stdout, workdir / "dtnd.log"),
                                           name="fleet-dtn7-log", daemon=True)
        self.log_worker.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("DTN7 daemon exited; inspect dtnd.log")
            try:
                actual = self.api.call("/status/nodeid").decode().strip().rstrip("/")
                if actual != f"dtn://{self.store.node}":
                    raise ValueError("DTN7 API belongs to another node")
                eids = self.api.json("/status/eids")
                if self.endpoint in eids:
                    raise ValueError("The archive endpoint must not be registered as a destructive AA")
                return
            except (OSError, urllib.error.URLError):
                time.sleep(.05)
        raise RuntimeError("DTN7 API did not start")

    def _run(self):
        while not self.stop.is_set():
            try:
                if self.process.poll() is not None:
                    LOG.warning("Restarting DTN7; pending bundles remain in its sled store")
                    self._spawn_daemon()
                self.receive()
                for _ in range(4):
                    if not self.stage():
                        break
                for _ in range(8):
                    if not self.submit():
                        break
                self.last_error = ""
            except Exception as exc:
                self.errors += 1
                self.last_error = str(exc)
                LOG.warning("DTN7 adapter: %s", exc)
                self.stop.wait(.5)
            self.stop.wait(.05)

    def start(self):
        try:
            self._spawn_daemon()
            self.worker = threading.Thread(target=self._run, name="fleet-dtn7", daemon=True)
            self.worker.start()
        except BaseException:
            self.close()
            raise

    def status(self):
        with self.store.lock:
            outbox = self.store.db.execute("SELECT count(*) FROM dtn_outbox WHERE handed_off=0").fetchone()[0]
            handed = self.store.db.execute("SELECT count(*) FROM dtn_outbox WHERE handed_off=1").fetchone()[0]
        result = dict(self.store.status(), transport="dtn7-bpv7", dtnd_pid=self.process.pid if self.process else None,
                      dtnd_alive=self.process is not None and self.process.poll() is None,
                      local_handoff_pending=outbox, local_handoff_confirmed=handed,
                      adapter_errors=self.errors, last_adapter_error=self.last_error, **self._count)
        try:
            result["dtn7"] = self.api.json("/status/info")
            result["dtn7_retained_bundles"] = len(self.api.json("/status/bundles"))
        except Exception as exc:
            result["dtn7_api_error"] = str(exc)
        return result

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=35)
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.log_worker:
            self.log_worker.join(timeout=5)
