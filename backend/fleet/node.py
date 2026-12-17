"""Zenoh peer synchronization. Lost packets are recovered by durable cursors.

This is a small application protocol, not an implementation of BPv7. Enrollment
and payload storage are bounded. All enrolled nodes replicate the entire journal;
there is no physical radio discovery, automatic IP routing, or automatic deletion.
"""
import json
import logging
import math
import queue
import threading
import time

from .store import identifier
from .wire import decode, encode

LOG = logging.getLogger(__name__)


class Node:
    def __init__(self, store, key, *, peers, listen=(), connect=(), prefix="mission/fleet/v1",
                 interval=2.0, bytes_per_second=16384, page_bytes=32768, page_items=128):
        if not math.isfinite(interval) or not math.isfinite(bytes_per_second) or interval <= 0 or bytes_per_second <= 0 or not 1024 <= page_bytes <= 256 * 1024:
            raise ValueError("Invalid sync interval, rate or batch size")
        if type(page_items) is not int or not 1 <= page_items <= 1024:
            raise ValueError("Choose 1–1024 items per transfer page")
        if len(key) < 32:
            raise ValueError("Fleet key must contain at least 32 bytes")
        if not prefix or any(c in prefix for c in "*?#$") or prefix.startswith("/") or prefix.endswith("/"):
            raise ValueError("Invalid Zenoh topic prefix")
        self.store, self.key, self.prefix = store, key, prefix
        self.allowed = {identifier(peer) for peer in peers} - {store.node}
        if not self.allowed or len(self.allowed) > 64:
            raise ValueError("Enroll between 1 and 64 other peers")
        self.listen, self.connect = list(listen), list(connect)
        self.interval, self.rate, self.page_bytes = interval, bytes_per_second, page_bytes
        self.page_items = page_items
        # SD-card commits/checkpoints can pause processing for several seconds.
        # Leave bounded headroom for incoming pages and periodic inventories.
        self.inbox = queue.Queue(maxsize=64)
        self.outbox = queue.PriorityQueue(maxsize=32)
        self.stop = threading.Event()
        self.peers = {}
        self.errors = 0
        self.dropped_packets = 0
        self.sent_bytes = 0
        self.received_bytes = 0
        self._order = 0
        self._next_data = 0.0
        self.session = None
        self.worker = None
        self.subscribers = []

    def _receive(self, sample):
        try:
            payload = sample.payload.to_bytes()
            # Decode on the worker; the network callback only enqueues bounded bytes.
            from .wire import MAX_PACKET
            if len(payload) > MAX_PACKET + 4096:
                raise ValueError("Oversized packet")
            self.inbox.put_nowait(payload)
        except (queue.Full, ValueError):
            self.dropped_packets += 1

    def _send(self, target, message, *, bulk=False):
        message = dict(message, version=1, sender=self.store.node)
        packet = encode(message, self.key)
        self._order += 1
        try:
            self.outbox.put_nowait((1 if bulk else 0, self._order, target, packet))
        except queue.Full:
            self.dropped_packets += 1  # Durable data is retried; it is not removed.

    def _flush(self):
        import zenoh
        for _ in range(8):
            try:
                entry = self.outbox.get_nowait()
            except queue.Empty:
                return
            priority, _, target, packet = entry
            now = time.monotonic()
            if priority and now < self._next_data:
                self.outbox.put_nowait(entry)
                return
            topic = f"{self.prefix}/hello" if target is None else f"{self.prefix}/inbox/{target}"
            self.session.put(topic, packet, congestion_control=zenoh.CongestionControl.DROP,
                             priority=zenoh.Priority.DATA_LOW if priority else zenoh.Priority.INTERACTIVE_HIGH)
            self.sent_bytes += len(packet)
            if priority:
                # Application payload pacing, excluding TCP/Zenoh/network overhead.
                self._next_data = max(now, self._next_data) + len(packet) / self.rate

    def _handle(self, packet):
        message = decode(packet, self.key)
        peer = message.get("sender")
        if peer == self.store.node:
            return
        if message.get("version") != 1 or peer not in self.allowed:
            raise ValueError("Unknown peer or protocol")
        kind = message.get("type")
        if kind == "hello":
            epoch, tip = message["epoch"], message["tip"]
            if not isinstance(epoch, str) or not 1 <= len(epoch) <= 64 or type(tip) is not int or tip < 0:
                raise ValueError("Invalid peer inventory")
            previous = self.peers.get(peer, {})
            self.peers[peer] = dict(epoch=epoch, tip=tip, seen=time.monotonic(),
                                    requested=previous.get("requested", 0) if previous.get("epoch") == epoch else 0)
        elif kind == "live":
            self.store.accept_live(message["items"])
        elif kind == "pull":
            if message["epoch"] != self.store.epoch:
                return
            # A legacy requester omits limit and continues receiving 128-item pages.
            self._send(peer, dict(type="page", **self.store.page(message["after"], max_bytes=self.page_bytes,
                                                               limit=message.get("limit", 128))), bulk=True)
        elif kind == "page":
            state = self.peers.get(peer)
            if state is None or message["epoch"] != state["epoch"]:
                return
            if self.store.accept_page(peer, message):
                state["requested"] = 0
        else:
            raise ValueError("Unknown fleet message")

    def _run(self):
        announce = 0.0
        while not self.stop.is_set():
            try:
                timeout = min(.05, max(.001, self._next_data - time.monotonic())) if not self.outbox.empty() else .05
                packet = self.inbox.get(timeout=timeout)
                self.received_bytes += len(packet)
                self._handle(packet)
            except queue.Empty:
                pass
            except Exception as exc:
                self.errors += 1
                LOG.warning("Fleet packet rejected: %s", exc)
            try:
                now = time.monotonic()
                if now >= announce:
                    self._send(None, dict(type="hello", epoch=self.store.epoch, tip=self.store.tip))
                    live = self.store.live_items()
                    if live:
                        self._send(None, dict(type="live", items=live))
                    announce = now + self.interval
                for peer, state in list(self.peers.items()):
                    if now - state["seen"] > self.interval * 5:
                        continue
                    after = self.store.cursor(peer, state["epoch"])
                    if after < state["tip"] and now - state["requested"] >= max(5, self.page_bytes / self.rate * 4):
                        self._send(peer, dict(type="pull", epoch=state["epoch"], after=after, limit=self.page_items))
                        state["requested"] = now
                self._flush()
            except Exception as exc:
                self.errors += 1
                LOG.warning("Fleet synchronization failed: %s", exc)

    def start(self):
        import zenoh
        config = zenoh.Config()
        for name, value in {"mode": "peer", "listen/endpoints": self.listen,
                            "connect/endpoints": self.connect, "connect/timeout_ms": 1000,
                            "connect/exit_on_failure": False,
                            "open/return_conditions/connect_scouted": False,
                            "open/return_conditions/declares": False,
                            "scouting/multicast/enabled": False,
                            "scouting/gossip/enabled": False}.items():
            config.insert_json5(name, json.dumps(value))
        self.session = zenoh.open(config)
        try:
            for topic in (f"{self.prefix}/hello", f"{self.prefix}/inbox/{self.store.node}"):
                self.subscribers.append(self.session.declare_subscriber(topic, self._receive))
            self.worker = threading.Thread(target=self._run, name="fleet-sync", daemon=True)
            self.worker.start()
        except BaseException:
            self.close()
            raise

    def status(self):
        # A snapshot is informational; journal state is read transactionally in Store.
        return dict(self.store.status(), errors=self.errors, dropped_packets=self.dropped_packets,
                    sent_bytes=self.sent_bytes, received_bytes=self.received_bytes,
                    peers={peer: dict(state) for peer, state in self.peers.copy().items()})

    def close(self):
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=5)
        for subscriber in self.subscribers:
            subscriber.undeclare()
        self.subscribers.clear()
        if self.session:
            self.session.close()
            self.session = None
