"""Surveyor TCP transport; commands require an explicit send_body() call."""
import socket
import threading
import time

from .network import SurveyorEndpoints


class SurveyorTransport:
    """One caller receives telemetry; close() can interrupt a blocked receive.

    TCP chunks are not message boundaries. Preserve partial lines across reads,
    including timeouts, and reject unbounded or corrupt input. Reconnect is
    explicit so callers can decide when to replace stale vehicle state.
    """

    def __init__(self, endpoints=None, *, timeout=3.0, max_line_bytes=8192):
        if timeout <= 0 or max_line_bytes < 1:
            raise ValueError("timeout and max_line_bytes must be positive")
        self.endpoints = endpoints or SurveyorEndpoints()
        self.timeout = timeout
        self.max_line_bytes = max_line_bytes
        self._socket = None
        self._buffer = bytearray()
        self._lock = threading.Lock()

    def connect(self):
        with self._lock:
            if self._socket is not None:
                raise RuntimeError("Surveyor transport is already connected")
            self._buffer.clear()
            sock = socket.create_connection(
                (self.endpoints.host, self.endpoints.port), timeout=self.timeout
            )
            try:
                # Small control sentences must not wait for TCP's Nagle batch
                # timer/delayed ACK interaction. Apply on every reconnection.
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                sock.close()
                raise
            self._socket = sock
        return self

    def send_body(self, body):
        """Frame once and serialize a complete write; never retry failed commands."""
        from .commands import encode_sentence
        packet = encode_sentence(body)
        try:
            with self._lock:
                if self._socket is None:
                    raise RuntimeError("Surveyor transport is not connected")
                self._socket.sendall(packet)
        except OSError:
            self.close()
            raise
        return packet.decode("ascii")

    def receive(self, *, max_wait=None):
        """Return one ASCII sentence, raising timeout, EOFError or ValueError.

        Invalid/oversized frames close the connection; a caller must reconnect
        before reading again. Ordinary socket timeouts preserve partial data.
        """
        sock = self._socket
        if sock is None:
            raise RuntimeError("Surveyor transport is not connected")
        deadline = time.monotonic() + max_wait if max_wait is not None else None
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                raise socket.timeout("No complete Surveyor sentence within the receive budget")
            newline = self._buffer.find(b"\n")
            if newline >= 0:
                raw = bytes(self._buffer[:newline]).rstrip(b"\r")
                del self._buffer[:newline + 1]
                if len(raw) > self.max_line_bytes:
                    self.close()
                    raise ValueError("Surveyor sentence exceeds maximum length")
                if not raw:
                    continue
                try:
                    return raw.decode("ascii")
                except UnicodeDecodeError:
                    self.close()
                    raise ValueError("Surveyor sentence is not ASCII") from None
            if len(self._buffer) > self.max_line_bytes:
                self.close()
                raise ValueError("Surveyor sentence exceeds maximum length")
            chunk = sock.recv(4096)
            if not chunk:
                self.close()
                raise EOFError("Surveyor closed the telemetry connection")
            self._buffer.extend(chunk)

    def close(self):
        with self._lock:
            sock, self._socket = self._socket, None
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                sock.close()

    def __enter__(self):
        return self.connect()

    def __exit__(self, *_):
        self.close()
