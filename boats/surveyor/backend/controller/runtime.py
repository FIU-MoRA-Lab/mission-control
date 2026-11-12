"""Own a single receive/reconnect worker and its Surveyor controller."""
import socket
import threading

from .vehicle_control import SurveyorController


class ControllerRuntime:
    def __init__(self, controller=None, *, reconnect_delay=0.25, max_reconnect_delay=5.0, record=True, on_tick=None):
        if not 0 < reconnect_delay <= max_reconnect_delay < float("inf"):
            raise ValueError("Reconnect delays must be positive, finite, and ordered")
        self.controller = controller if controller is not None else SurveyorController()
        if record and self.controller.recorder is None:
            from ..recording import SurveyorRecorder
            self.controller.recorder = SurveyorRecorder()
        self.reconnect_delay = reconnect_delay
        self.max_reconnect_delay = max_reconnect_delay
        self._stop = threading.Event()
        self._thread = None
        self._lifecycle = threading.Lock()
        self._closed = False
        self.on_tick = on_tick

    def start(self):
        with self._lifecycle:
            if self._closed:
                raise RuntimeError("Surveyor runtime is closed")
            if self._thread is not None:
                return self
            if self.controller.recorder:
                self.controller.recorder.open()
            self._thread = threading.Thread(target=self._run, name="surveyor-telemetry", daemon=True)
            self._thread.start()
        return self

    def _run(self):
        delay = self.reconnect_delay
        connected = False
        while not self._stop.is_set():
            try:
                if self.on_tick is not None:
                    self.on_tick()
                if not connected:
                    self.controller.connect()
                    connected = True
                self.controller.expire_controls()
                if self.controller.link_expired():
                    raise TimeoutError("Surveyor telemetry is stale")
                try:
                    raw = self.controller.transport.receive(max_wait=0.2)
                except socket.timeout:
                    continue
                if self.controller.accept_sentence(raw):
                    delay = self.reconnect_delay
            except (OSError, EOFError, ValueError, RuntimeError) as exc:
                if self._stop.is_set():
                    break
                self.controller.disconnect(exc)
                connected = False
                if self._stop.wait(delay):
                    break
                delay = min(delay * 2, self.max_reconnect_delay)

    def snapshot(self):
        return self.controller.snapshot()

    def close(self):
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            try:
                self.controller.close()
            finally:
                if self._thread is not None:
                    self._thread.join(timeout=5)
                if self.controller.recorder:
                    self.controller.recorder.close()
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("Surveyor receive worker did not stop")

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()
