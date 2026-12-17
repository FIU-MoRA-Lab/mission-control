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
        self._watchdog = None
        self._lifecycle = threading.Lock()
        self._closed = False
        self.on_tick = on_tick
        self.native_telemetry = None
        from ..searobotics.transport import SurveyorTransport
        if isinstance(self.controller.transport, SurveyorTransport):
            from ..searobotics.native_telemetry import NativeTelemetryStreams
            self.native_telemetry = NativeTelemetryStreams(
                self.controller.transport.endpoints, self.controller._record,
                reconnect_delay=reconnect_delay, max_reconnect_delay=max_reconnect_delay)

    def start(self, *, defer_files=False):
        with self._lifecycle:
            if self._closed:
                raise RuntimeError("Surveyor runtime is closed")
            if self._thread is not None:
                return self
            if self.controller.recorder:
                try:
                    self.controller.recorder.open(defer_files=defer_files)
                except Exception as exc:
                    self.controller.recorder.error = f"Surveyor recording failed: {type(exc).__name__}: {exc}"
            self._thread = threading.Thread(target=self._run, name="surveyor-telemetry", daemon=True)
            self._watchdog = threading.Thread(target=self._watch_controls,
                name="surveyor-control-watchdog", daemon=True)
            self._watchdog.start()
            self._thread.start()
            if self.native_telemetry is not None:
                self.native_telemetry.start()
        return self

    def _handle_failure(self, error):
        try:
            if self.controller.snapshot()["control_lease_remaining_s"] is not None:
                self.controller.stop(reason="runtime_failure")
        except Exception as stop_error:
            self.controller._record("runtime_stop_failed", error=str(stop_error))
        finally:
            try:
                self.controller.disconnect(error)
            except Exception as close_error:
                self.controller._record("runtime_disconnect_failed", error=str(close_error))

    def _watch_controls(self):
        # This thread never takes the API/backend lock or invokes callbacks.
        # A blocked mission tick must not hold an active motion lease forever.
        interval = min(0.05, self.controller.control_lease / 4)
        while not self._stop.wait(interval):
            try:
                self.controller.expire_controls()
            except Exception as exc:
                if not self._stop.is_set():
                    self._handle_failure(exc)

    def _run(self):
        delay = self.reconnect_delay
        connected = False
        while not self._stop.is_set():
            try:
                if self.on_tick is not None:
                    self.on_tick()
                if self._stop.is_set():
                    break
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
            except Exception as exc:
                if self._stop.is_set():
                    break
                self._handle_failure(exc)
                connected = False
                if self._stop.wait(delay):
                    break
                delay = min(delay * 2, self.max_reconnect_delay)

    def snapshot(self):
        state = self.controller.snapshot()
        state["telemetry_sources"] = self.native_telemetry.snapshot() if self.native_telemetry is not None else {}
        state["navigation"] = self.native_telemetry.navigation_snapshot() if self.native_telemetry is not None else dict(
            source="direct_gps", configured=False, connected=False, ready=False,
            age_s=None, position=None, speed=None, values={}, messages={},
            error="Direct GPS reader is unavailable")
        return state

    def close(self):
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
            try:
                try:
                    # Active motion must stop before waiting on optional readers.
                    self.controller.close()
                finally:
                    if self.native_telemetry is not None:
                        self.native_telemetry.close()
            finally:
                if self._thread is not None:
                    self._thread.join(timeout=5)
                if self._watchdog is not None:
                    self._watchdog.join(timeout=5)
                if self.controller.recorder:
                    self.controller.recorder.close()
            if self._watchdog is not None and self._watchdog.is_alive():
                raise RuntimeError("Surveyor control watchdog did not stop")
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("Surveyor receive worker did not stop")

    def __enter__(self):
        return self.start()

    def __exit__(self, *_):
        self.close()
