"""Receive every device byte without sending commands or sampling down.

TCP reads are chunks, not message boundaries. Connection IDs, byte offsets and
base64 payloads allow exact reconstruction, including binary and malformed data.
Controller/GPS/RC NMEA is decoded for plots, independently of control state.
"""
import base64
from copy import deepcopy
import socket
import threading
import time
import uuid

from .telemetry import decode_sentence

GPS_POSITION_KINDS = {"GPGGA", "GNGGA"}
GPS_SPEED_KINDS = {"GPVTG", "GNVTG"}
GPS_NAVIGATION_KINDS = GPS_POSITION_KINDS | GPS_SPEED_KINDS


class NativeTelemetryStreams:
    def __init__(self, endpoints, record, *, timeout=0.5, reconnect_delay=0.25,
                 max_reconnect_delay=5.0, clock=time.monotonic):
        self.endpoints = endpoints
        self.record = record
        self.timeout = timeout
        self.reconnect_delay = reconnect_delay
        self.max_reconnect_delay = max_reconnect_delay
        self._clock = clock
        self._gps_messages = {}
        self._gps_sequence = 0
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._sockets = {}
        self._threads = []
        self._states = {
            name: dict(host=endpoints.host, port=port, connected=False,
                       bytes_received=0, chunks_received=0, sentences_received=0,
                       invalid_sentences=0, connections=0, received_ns=None,
                       last_received_at=None, started_at=None, error=None)
            for name, port in endpoints.native_telemetry_ports
        }

    def start(self):
        for name, state in self._states.items():
            thread = threading.Thread(target=self._run, args=(name, state["port"]),
                                      name=f"surveyor-native-{name}", daemon=True)
            self._threads.append(thread)
            thread.start()

    def _status(self, name, **values):
        with self._lock:
            self._states[name].update(values)

    def snapshot(self):
        now = time.monotonic()
        with self._lock:
            result = {}
            for name, state in self._states.items():
                values = dict(state)
                last = values.pop("last_received_at")
                started = values.pop("started_at")
                values["age_s"] = None if last is None else now - last
                values["bytes_per_second"] = (values["bytes_received"] / (now - started)
                                               if started is not None and now > started else 0)
                result[name] = values
            return result

    def navigation_snapshot(self, *, stale_after=0.5):
        """Latest direct GPS samples; receipt age is independent of recording/polls."""
        with self._lock:
            source = self._states.get("gps", {})
            connected = source.get("connected", False)
            messages = deepcopy(self._gps_messages)
            for message in messages.values():
                message["age_s"] = max(0, self._clock() - message.pop("at"))
                message["stale"] = not connected or message["age_s"] >= stale_after
            def latest(kinds):
                return max((m for k, m in messages.items() if k in kinds),
                           key=lambda m: m["sequence"], default=None)
            position, speed = latest(GPS_POSITION_KINDS), latest(GPS_SPEED_KINDS)
            values = {}
            for message in (position, speed):
                if message is not None and message["valid"] and not message["stale"]:
                    values.update(message["values"])
            return dict(source="direct_gps", host=self.endpoints.host,
                        port=source.get("port"), configured="gps" in self._states,
                        connected=connected, ready=bool(position and position["valid"] and not position["stale"]),
                        age_s=position["age_s"] if position else None, stale_after_s=stale_after,
                        position=position, speed=speed, values=values, messages=messages,
                        error=source.get("error") if source else "Direct GPS reader is disabled")

    def _decode(self, source, connection_id, chunk, buffer, received_ns, *,
                received_at=None, received_monotonic_ns=None):
        received_at = self._clock() if received_at is None else received_at
        received_monotonic_ns = time.monotonic_ns() if received_monotonic_ns is None else received_monotonic_ns
        buffer.extend(chunk)
        while b"\n" in buffer:
            line, _, remaining = buffer.partition(b"\n")
            buffer[:] = remaining
            # The raw byte event always retains the original frame, even when
            # a corrupt frame cannot be decoded or exceeds the plotting limit.
            try:
                if len(line) > 8192:
                    raise ValueError("Native NMEA sentence exceeds maximum length")
                raw = line.rstrip(b"\r").decode("ascii")
                if not raw:
                    continue
                message = decode_sentence(raw)
            except (UnicodeError, ValueError) as exc:
                with self._lock:
                    self._states[source]["invalid_sentences"] += 1
                self.record("native_invalid_telemetry", source=source,
                            connection_id=connection_id, received_ns=received_ns, error=str(exc))
                continue
            with self._lock:
                self._states[source]["sentences_received"] += 1
                if source == "gps" and message.sentence_type in GPS_NAVIGATION_KINDS:
                    previous = self._gps_messages.get(message.sentence_type)
                    # Repeated GGA epochs are not new position measurements.
                    duplicate = (message.sentence_type in GPS_POSITION_KINDS and previous
                                 and previous["connection_id"] == connection_id
                                 and previous["fields"] == message.fields)
                    if not duplicate:
                        self._gps_sequence += 1
                        values = message.values
                        if message.sentence_type in GPS_POSITION_KINDS:
                            valid = bool(values.get("gps_fix_quality") and
                                         values.get("latitude_deg") is not None and
                                         values.get("longitude_deg") is not None)
                        else:
                            valid = values.get("gps_mode") != "N" and values.get("speed_over_ground_knots") is not None
                        self._gps_messages[message.sentence_type] = dict(
                            source="direct_gps", host=self.endpoints.host, port=self._states[source]["port"],
                            connection_id=connection_id, sequence=self._gps_sequence,
                            sentence_type=message.sentence_type, raw=message.raw, fields=message.fields,
                            values=deepcopy(values), received_ns=received_ns,
                            received_monotonic_ns=received_monotonic_ns, at=received_at, valid=valid)
            self.record("native_telemetry", source=source, connection_id=connection_id,
                        received_ns=received_ns, sentence_type=message.sentence_type,
                        raw=message.raw, fields=message.fields, values=message.values)
        if len(buffer) > 8192:
            # Reconnect rather than join a truncated suffix to a future frame.
            raise ValueError("Native NMEA framing buffer exceeds maximum length")

    def _run(self, source, port):
        delay = self.reconnect_delay
        while not self._stop.is_set():
            sock = None
            connection_id = uuid.uuid4().hex
            offset = 0
            sequence = 0
            buffer = bytearray()
            try:
                sock = socket.create_connection((self.endpoints.host, port), timeout=self.timeout)
                sock.settimeout(self.timeout)
                with self._lock:
                    if self._stop.is_set():
                        break
                    self._sockets[source] = sock
                    state = self._states[source]
                    if source == "gps":
                        self._gps_messages.clear()
                    state.update(connected=True, error=None, connections=state["connections"] + 1)
                    if state["started_at"] is None:
                        state["started_at"] = time.monotonic()
                self.record("native_stream_connected", source=source, port=port,
                            host=self.endpoints.host, connection_id=connection_id)
                while not self._stop.is_set():
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        continue
                    received_ns = time.time_ns()
                    received_monotonic_ns = time.monotonic_ns()
                    received_at = self._clock()
                    if not chunk:
                        raise EOFError("Native telemetry stream closed")
                    with self._lock:
                        state = self._states[source]
                        state["bytes_received"] += len(chunk)
                        state["chunks_received"] += 1
                        state.update(received_ns=received_ns, last_received_at=time.monotonic())
                    self.record("native_stream_bytes", source=source, host=self.endpoints.host,
                                port=port, connection_id=connection_id, sequence=sequence,
                                byte_offset=offset, received_ns=received_ns,
                                received_monotonic_ns=received_monotonic_ns,
                                encoding="base64", payload=base64.b64encode(chunk).decode("ascii"))
                    offset += len(chunk)
                    sequence += 1
                    if source in {"controller", "gps", "rc"}:
                        self._decode(source, connection_id, chunk, buffer, received_ns,
                                     received_at=received_at, received_monotonic_ns=received_monotonic_ns)
                    delay = self.reconnect_delay
            except (OSError, EOFError, ValueError) as exc:
                if not self._stop.is_set():
                    self._status(source, connected=False, error=str(exc))
                    self.record("native_stream_disconnected", source=source, port=port,
                                connection_id=connection_id, bytes_received=offset, error=str(exc))
            finally:
                with self._lock:
                    self._sockets.pop(source, None)
                    self._states[source]["connected"] = False
                    if source == "gps":
                        self._gps_messages.clear()
                if sock is not None:
                    sock.close()
            if self._stop.wait(delay):
                break
            delay = min(delay * 2, self.max_reconnect_delay)

    def close(self):
        self._stop.set()
        with self._lock:
            sockets = list(self._sockets.values())
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        for thread in self._threads:
            thread.join(timeout=self.timeout + 1)
        if any(thread.is_alive() for thread in self._threads):
            raise RuntimeError("Surveyor native telemetry worker did not stop")
        with self._lock:
            self._gps_messages.clear()
            for state in self._states.values():
                state["connected"] = False
