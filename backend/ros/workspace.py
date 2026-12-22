"""Desktop workspace with a ROS controller instead of a local MAVLink link."""
import queue
import secrets
import threading
import time
from pathlib import Path

from backend.bridge.validation import file_path
from boats.bluerobotics.backend.application.workspace import MissionWorkspace
from boats.bluerobotics.backend.logger.records import Record
from .client import ZenohClient
from .mavlink import MISSION_FILES


class RosWorkspace(MissionWorkspace):
    """Keep files, plotting, sensors and HID on the desktop. Never start a second vehicle link."""

    def _start_controller(self):
        from boats.bluerobotics.paths import log_directory
        from .download import Downloads
        self._downloads = Downloads(log_directory() / "onboard", self._stop)
        client = ZenohClient()
        self._remote = client.sdk_transport()
        if client.namespace == "/blueboat" and client.target[0] == "192.168.2.2":
            from .clock import serve_clock
            threading.Thread(target=serve_clock, args=(client.target[0], self._stop),
                             name="blueboat-clock", daemon=True).start()
        self._owner = secrets.token_hex(16)
        self._latest = None
        self._ui_poll = 0.0
        self._input_error = ""
        self._input_thread = None
        if self.gamepad:
            self.gamepad.start()
            self._input_thread = threading.Thread(target=self._relay_input, daemon=True)
            self._input_thread.start()

    def _send(self, action, **fields):
        return self._remote.request("/command", dict(fields, action=action))

    def _relay_input(self):
        token, received = None, 0.0
        while not self._stop.is_set():
            try:
                sample = self._input_queue.get(timeout=0.1)
            except queue.Empty:
                continue
            throttle, yaw, source = sample[:3]
            if (self._latest or {}).get("emergency_stopped"):
                token = None
                continue
            if (time.monotonic() - self._ui_poll > 0.75 or not source.startswith("GAMEPAD")
                    or self.gamepad.calibration.snapshot()["pending"]
                    or not (self._latest or {}).get("commands_enabled")):
                token = None
                continue
            try:
                # A sample must have been acquired after the boat issued its challenge.
                if sample.acquired_at <= received:
                    continue
                reply = self._send("viewer_gamepad", token=token, owner=self._owner,
                                   throttle=int(throttle), yaw=int(yaw))
                if token is not None:
                    self._input_error = ""
                token, received = reply["token"], time.monotonic()
            except (OSError, RuntimeError, ValueError, KeyError) as exc:
                self._input_error = str(exc)
                token = None

    def _controller_state(self, refresh_ui):
        if not refresh_ui and self._latest is not None and threading.current_thread() is self._telemetry_worker:
            return self._latest
        state = self._remote.request("/viewer/state")
        if refresh_ui:
            self._ui_poll = time.monotonic()
        state.update(ros_telemetry=True, joystick=self.joystick_state(), joystick_relay_error=self._input_error)
        if state.get("commands_enabled"):
            for row in self._send("viewer_records")["records"]:
                self.vehicle.recorder.write(Record(*row))
        else:
            state = super()._controller_state(False) | state
        if "padding" in state:
            self.geometry.safety_padding_m = state["padding"]
        self._latest = state
        return state

    def state(self, *, refresh_ui=True):
        state = super().state(refresh_ui=refresh_ui)
        state["recording_download"] = self._downloads.status()
        remote = self._latest
        for key in ("demo", "recording_available", "recording_status", "recording_error"):
            if key in remote:
                state[key] = remote[key]
        return state

    def command(self, action, data):
        if action == "download_recordings":
            if not (self._latest or {}).get("mavlink_archive"):
                raise ValueError("The onboard MAVLink archive is unavailable")
            self._downloads.start()
            return {"ok": True}
        if action == "recording_control":
            result = self._send(action, operation=data.get("operation"))
            super().command(action, data)
            return result
        if action == "calibrate_joystick":
            if (self._latest or {}).get("commands_enabled"):
                self._send("manual_active", active=False)
            return super()._controller_command(action, data)
        return super().command(action, data)

    def _controller_command(self, action, data):
        if action in MISSION_FILES:
            path = Path(file_path(data))
            if action == "load":
                return self._send(action, suffix=path.suffix.lower(), content=path.read_text(encoding="utf-8"))
            response = self._send(action)
            path.with_suffix(".geojson").write_text(response.pop("content"), encoding="utf-8")
            return response
        if action == "manual_active" and data.get("active") is False and not (self._latest or {}).get("commands_enabled"):
            return {"ok": True}
        if action in {"manual", "manual_active"}:
            if action == "manual" and (not self.gamepad or self.gamepad.calibration.snapshot()["pending"]):
                raise ValueError("Connect and calibrate a joystick first")
            data = dict(data, owner=self._owner)
        return self._remote.request("/command", dict(data, action=action))

    def prepare_quit(self):
        self._ui_poll = 0.0
        if (self._latest or {}).get("commands_enabled"):
            return self._send("prepare_quit")
        return {"armed": bool((self._latest or {}).get("armed"))}

    def request_shutdown(self, confirmed_armed=False):
        if not confirmed_armed and self.prepare_quit()["armed"]:
            return False
        self._closing = True
        return True

    def _close_resources(self):
        self._stop.set()
        if self.gamepad:
            self.gamepad.running = False
        if getattr(self, "_input_thread", None):
            self._input_thread.join(timeout=1)
        if getattr(self, "_remote", None):
            try:
                if ((self._latest or {}).get("manual") or {}).get("active"):
                    self._send("manual_active", active=False)
            finally:
                self._remote.close()
        self.execution.close()
        try:
            self.vehicle.recorder.close()
        finally:
            self.tiles.close()
