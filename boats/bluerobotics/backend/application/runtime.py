"""Compose vehicle, input and execution; own application lifecycle and routing."""
import json
import queue
import threading
import time
from pathlib import Path
import requests
from boats.bluerobotics.backend.input.joystick import JoystickReader
from boats.bluerobotics.backend.input.manual_control import INPUT_LEASE_S, ManualControlStreamer
from boats.bluerobotics.backend.application.mission_editor import MissionEditor
from .manual_input import ManualInput
from .commands import CommandRouter
from boats.bluerobotics.backend.mapping.lake import LakeSafetyGeometry
from boats.bluerobotics.backend.recordings.mcap_reader import load_recording
from backend.bridge.validation import coordinates, number, file_path
from boats.bluerobotics.backend.execution.engine import ExecutionEngine

class PendingStopError(RuntimeError):
    """Keep the runtime alive until AUTO cancellation is confirmed."""


class ApplicationRuntime:
    def __init__(self, controller, tiles, *, inputs=True, geometry=None):
        self.vehicle = controller
        self.missions = MissionEditor(controller)
        self.manual = ManualInput(controller)
        self.tiles = tiles
        self.geometry = geometry if geometry is not None else LakeSafetyGeometry()
        self.logs = []
        self._commands = threading.Lock()
        self._close_lock = threading.Lock()
        self._closing = False
        self._closed = False
        self._last_ui = time.monotonic()
        self._joystick_positions = dict.fromkeys(("left_x", "left_y", "right_x", "right_y"), 0.0)
        self._joystick_connected = False
        self._last_gamepad = 0.0
        self.manual.active = False
        self._stop = threading.Event()
        self._live_joystick_lock = threading.Lock()
        self._live_joystick = dict(self._joystick_positions, connected=False, error="")
        self._live_joystick_at = 0.0
        self._input_queue = queue.Queue(maxsize=1)
        self.gamepad = JoystickReader(self._input_queue, self._publish_live_joystick) if inputs else None
        controller.mission_geometry = self.geometry
        self.streamer = ManualControlStreamer(self.manual)
        self.worker = threading.Thread(target=self._input_loop, daemon=True)
        self.desktop_location = None
        self.execution = ExecutionEngine(
            vehicle=controller, recorder=lambda: self.vehicle.recorder,
            operating_area=self.geometry, ownership=self.manual, missions=self.missions,
            command_lock=self._commands,
            execution_mode=lambda: getattr(self, "execution_mode", None),
            no_gps=lambda: bool(getattr(self, "testing_without_gps", False)),
        )
        self.commands = CommandRouter(execution=self.execution, vehicle=controller,
                                      missions=self.missions, ownership=self.manual,
                                      execution_mode=lambda: getattr(self, "execution_mode", None))

    def start(self, *, locate_desktop=True):
        self.vehicle.start()
        if self.gamepad:
            self.gamepad.start()
        self.streamer.start()
        self.worker.start()
        if locate_desktop:
            threading.Thread(target=self._locate_desktop, daemon=True).start()

    def start_simulation(self):
        """Start local simulation without a vehicle transport."""
        self.vehicle.lat, self.vehicle.lon = self.geometry._lake_outline[0]
        self.vehicle.mode_str = "DEMO"
        if self.gamepad:
            self.gamepad.start()
        self.streamer.start()
        self.worker.start()

    def _locate_desktop(self):
        try:
            response = requests.get("https://ipapi.co/json/", timeout=5)
            response.raise_for_status()
            data = response.json()
            lat, lon = coordinates(data)
            self.desktop_location = {"lat": lat, "lon": lon}
        except (requests.RequestException, ValueError, TypeError, KeyError):
            pass

    def _input_loop(self):
        while not self._stop.wait(0.02):
            with self._commands:
                try:
                    sample = self._input_queue.get_nowait()
                    self._accept_gamepad_sample(*sample, publish_live=False,
                        acquired_at=getattr(sample, "acquired_at", None))
                except queue.Empty:
                    pass
                except Exception as exc:
                    self._fail_control_worker(exc)
                try:
                    self.expire_inputs()
                    self.execution.tick()
                except Exception as exc:
                    self._fail_control_worker(exc)

    def _fail_control_worker(self, error):
        self.manual.active = False
        self.manual.zero()
        self.vehicle.emergency_stop()
        self.vehicle.set_status_msg(f"[SAFETY] Control worker failed: {error}", error=True)

    def _accept_gamepad_sample(self, throttle, yaw, source, positions=None, raw_axes=None, timestamp_ns=None, *, publish_live=True, acquired_at=None):
        """Consume only samples from the local HID reader, never UI axis commands."""
        if publish_live:
            self._publish_live_joystick(throttle, yaw, source, positions, raw_axes, timestamp_ns)
        manual = self.manual
        if not source.startswith("GAMEPAD"):
            self._last_gamepad = 0.0
            self._joystick_connected = False
            manual.zero(source="NO JOYSTICK")
            self._pause_manual("Joystick disconnected")
            self._log_joystick_sample(source, raw_axes, timestamp_ns)
            return
        now = time.monotonic()
        acquired_at = now if acquired_at is None else acquired_at
        if not 0 <= now - acquired_at < INPUT_LEASE_S:
            self._last_gamepad = 0.0
            self._joystick_connected = False
            self._pause_manual("Queued joystick sample expired")
            return
        self._last_gamepad = acquired_at
        self._joystick_connected = True
        if positions is not None:
            self._joystick_positions = dict(positions)
        if self.manual.active and self.vehicle.mode_str == "MANUAL":
            manual.set_axes(throttle, yaw, source, sampled_at=acquired_at)
        self._log_joystick_sample(source, raw_axes, timestamp_ns)

    def _publish_live_joystick(self, throttle, yaw, source, positions=None, raw_axes=None, timestamp_ns=None):
        # This lock protects only a small latest-value snapshot, never disk or Rerun.
        connected = source.startswith("GAMEPAD")
        with self._live_joystick_lock:
            values = dict(positions or dict.fromkeys(self._joystick_positions, 0.0))
            self._live_joystick = dict(values, connected=connected,
                error=self.gamepad.error if self.gamepad else "")
            self._live_joystick_at = time.monotonic() if connected else 0.0

    def joystick_state(self):
        """Direct HID display state; independent of command and recording locks."""
        with self._live_joystick_lock:
            value = dict(self._live_joystick)
            value["connected"] = value["connected"] and time.monotonic() - self._live_joystick_at <= 0.4
            if self.gamepad:
                value["calibration"] = self.gamepad.calibration.snapshot()
            return value

    def _log_joystick_sample(self, source, raw_axes=None, timestamp_ns=None):
        data = dict(self._joystick_positions, connected=self._joystick_connected,
                    active=self.manual.active and self._joystick_connected, source=source,
                    requested_throttle=self.manual.throttle,
                    requested_yaw=self.manual.yaw)
        if raw_axes is not None:
            data["raw_axes"] = raw_axes
        try:
            # SessionRecorder only admits to its queue here; all I/O is background.
            self.vehicle.recorder.log_input(data, timestamp_ns=timestamp_ns)
        except Exception as exc:
            self.vehicle.recording_error = str(exc)

    def _pause_manual(self, reason):
        if self.manual.active:
            self.vehicle.set_status_msg(f"[SAFETY] Joystick paused: {reason}", error=True)
        self.manual.active = False
        self.manual.zero()

    def expire_inputs(self, now=None):
        now = time.monotonic() if now is None else now
        m = self.manual
        ui_expired = now - self._last_ui > 0.75
        axes_expired = now - self._last_gamepad > 0.4
        if axes_expired and self._joystick_connected:
            self._joystick_connected = False
            self._log_joystick_sample("NO JOYSTICK")
        heartbeat_expired = self.vehicle._last_vehicle_heartbeat is not None and not self.vehicle.check_vehicle_link(now)
        if ui_expired or axes_expired or heartbeat_expired or self.vehicle.mode_str != "MANUAL":
            if m.throttle or m.yaw:
                m.zero()
            if self.manual.active and (ui_expired or axes_expired or heartbeat_expired):
                reason = ("UI state polling stopped for 750 ms" if ui_expired else
                          "Joystick samples stopped for 400 ms" if axes_expired else
                          "Vehicle heartbeat expired")
                self._pause_manual(reason)

    def state(self, *, refresh_ui=True):
        with self._commands:
            if refresh_ui:
                self._last_ui = time.monotonic()
            c = self.vehicle
            waypoints = [dict(wp) for wp in self.missions.waypoints_snapshot()]
            messages = c._log_queue[:]
            del c._log_queue[:len(messages)]
            self.logs = (self.logs + messages)[-100:]
            locked = c.is_armed or c.mission_started or self.execution.busy
            editing_locked = locked or c.is_uploading_mission or c.is_starting_mission
            first, last = (waypoints[0], waypoints[-1]) if waypoints else ({}, {})
            snapshot = {
                "connected": c.connected, "armed": c.is_armed, "mode": c.mode_str,
                "emergency_stopped": c.emergency_stopped,
                "vehicle_confirmed": {"armed": c._confirmed_armed, "mode": c._confirmed_mode},
                "lat": c.lat, "lon": c.lon, "alt": c.alt, "heading": c.heading,
                "speed": c.groundspeed, "satellites": c.satellites, "fix": c.fix_type,
                "mission_speed": c.mission_speed,
                "battery_v": c.battery_v, "battery_pct": c.battery_pct,
                "current_wp": c.current_wp_seq, "waypoints": waypoints,
                "uploaded": c.mission_uploaded, "uploading": c.is_uploading_mission,
                "started": c.mission_started, "starting": c.is_starting_mission,
                "simulating": c.simulating_mission,
                "clear_available": not editing_locked,
                "close_available": not editing_locked and len(waypoints) >= 3 and
                    (first["lat"], first["lon"]) != (last["lat"], last["lon"]),
                "padding_enabled": not (locked or c.mission_uploaded or waypoints),
                "padding": self.geometry.safety_padding_m,
                "lake": self.geometry.lake_geojson(),
                "status": c.last_status_msg, "status_error": c.status_is_error,
                "logs": self.logs, "tile_error": self.tiles.last_error,
                "manual": {"throttle": self.manual.throttle,
                           "yaw": self.manual.yaw,
                           "source": self.manual.input_source,
                           "active": self.manual.active,
                           "joystick_connected": time.monotonic() - self._last_gamepad <= 0.4},
                "joystick": self.joystick_state(),
                "control_output": c.last_manual_send,
                "thruster_limits": c.thruster_limits.state(),
                "health": {"heartbeat_age": (time.monotonic() - c._last_vehicle_heartbeat if c._last_vehicle_heartbeat is not None else None),
                           "recording_error": c.recording_error or ("; ".join(c.recorder.errors[-3:]) if isinstance(c.recorder.errors, list) else ""), "receive_errors": c.receive_errors,
                           "manual_stream_alive": self.streamer.is_alive()},
                "desktop_location": self.desktop_location,
                "sdk": self.execution.state(),
            }
            return self.execution.display_state(snapshot)

    def command(self, action, data):
        if action == "mode":
            mode = data.get("mode")
            if getattr(self,"testing_without_gps",False) and mode == "AUTO":
                raise ValueError("AUTO mode is disabled in no-GPS motor test mode")
            if mode not in {"MANUAL", "HOLD", "AUTO"}:
                raise ValueError("Unsupported mode")
            with self._commands:
                if self._closing:
                    raise ValueError("Ground station is shutting down")
                if self.vehicle.emergency_stopped or self.execution.stopping:
                    raise ValueError("Wait for stop completion and reset before changing modes")
                self.execution.takeover("Operator mode change")
                self.manual.active = False
                self.manual.zero()
                if not self.vehicle.set_mode(mode):
                    raise ValueError(f"Could not select {mode}")
            return {"ok": True}
        # File decoding must not block state polling or the manual-input lease.
        if action == "load_mcap":
            return load_recording(file_path(data))
        with self._commands:
            if self._closing:
                raise ValueError("Ground station is shutting down")
            c, s = self.vehicle, self.missions
            if self.execution.stopping and (action in {"arm", "manual", "upload", "start", "reset_stop"}
                    or action == "manual_active" and data.get("active") is True):
                raise ValueError("Wait for confirmed AUTO stop before enabling controls")
            if c.thruster_limits.busy and (action in {"arm", "manual", "upload", "start", "sdk"}
                    or action == "manual_active" and data.get("active") is True):
                if action != "sdk" or data.get("operation") not in {"cancel", "release", "record_end"}:
                    raise ValueError("Wait for thruster limit confirmation before driving")
            if action in {"thruster_limits_read", "thruster_limits_apply"}:
                if self.execution.busy or self.execution.recording:
                    raise ValueError("Finish the experiment before adjusting thruster limits")
                c.thruster_limits.start(data if action == "thruster_limits_apply" else None)
                self._pause_manual("Adjusting thruster limits")
                return {"ok": True}
            if c.emergency_stopped and (action in {"arm", "manual", "upload", "start"} or
                    action == "manual_active" and data.get("active") is True):
                raise ValueError("Kill switch is engaged; reset it before driving")
            if action == "reset_stop":
                if c.is_starting_mission or c.is_uploading_mission or c._stop_in_progress or self.execution.stopping:
                    raise ValueError("Wait for mission and stop workers to finish before resetting")
                if c.master is not None or c.vehicle_system is not None:
                    if c.last_heartbeat_at is None or not c.check_vehicle_link():
                        raise ValueError("Reset requires a fresh vehicle heartbeat")
                    if c.confirmed_armed:
                        output = c.last_manual_send or {}
                        if (c.confirmed_mode != "MANUAL" or output.get("sent") is not True
                                or output.get("throttle") != 0 or output.get("yaw") != 0
                                or output.get("time", 0) < c.stop_requested_at):
                            raise ValueError("Confirm MANUAL and delivered neutral before resetting the kill switch")
                c.emergency_stopped = False
                c.set_status_msg("[SAFETY] Kill switch reset. Controls remain idle until explicitly enabled.")
                return {"ok": True}
            if action in {"arm", "disarm"} and (getattr(self, "execution_mode", None) == "live" or c.has_connection):
                return self.commands.command("vehicle_action", {"command": action})
            if action == "sdk":
                try:
                    return self.commands.command(data.get("operation"), data)
                except (KeyError, TypeError) as exc:
                    raise ValueError(f"Invalid SDK request: {exc}") from exc
            if getattr(self,"testing_without_gps",False) and action in {"upload","start"}:
                raise ValueError("Waypoint missions are disabled in no-GPS motor test mode")
            if action == "stop":
                # Latch before revoking SDK ownership or waiting on neutral output.
                c.emergency_stop()
                self.manual.active = False
                self.manual.zero(send_neutral=False)
                self.execution.takeover("Operator kill switch")
                return {"ok": True}
            if action in {"manual", "arm", "disarm", "upload", "start", "calibrate_joystick"} or (action == "manual_active" and data.get("active") is True):
                self.execution.takeover("Operator command: " + action)
            if self.execution.busy and action in {"clear", "close_loop", "add_waypoint", "move_waypoint", "remove_waypoint", "load", "padding", "mission_speed"}:
                raise ValueError("Release SDK control before changing the route or operating area")
            if (action == "manual" or action == "manual_active" and data.get("active") is True):
                if self.gamepad and self.gamepad.calibration.snapshot()["pending"]:
                    raise ValueError("Wait for joystick calibration to finish before enabling controls")
            if action == "manual_axes":
                raise ValueError("Driving input is joystick-only; UI axis commands are disabled")
            elif action == "calibrate_joystick":
                if not self.gamepad or not self.joystick_state()["connected"]:
                    raise ValueError("Connect a joystick before calibrating")
                self.manual.active = False
                self.manual.zero()
                self.gamepad.calibration.request()
            elif action == "manual_active":
                if not isinstance(data.get("active"), bool):
                    raise ValueError("active must be a boolean")
                if data["active"] and c.mode_str == "MANUAL":
                    self.manual.active = True
                else:
                    self._pause_manual(data.get("reason") or "Joystick disabled by operator")
            elif action == "arm":
                c.set_arm(True)
            elif action == "disarm":
                self.manual.active = False
                self.manual.zero()
                c.set_arm(False)
            elif action == "manual":
                c.set_mode("MANUAL")
                self.manual.active = c.mode_str == "MANUAL"
            elif action in {"upload", "start"}:
                self.manual.active = False
                self.manual.zero()
                if action == "upload":
                    c.upload_mission_async()
                else:
                    c.start_mission_async()
            elif action == "mission_speed":
                c.set_mission_speed(number(data.get("meters_per_second"), 0.1, 10.0))
            elif action == "clear":
                if c.is_uploading_mission or c.is_starting_mission:
                    raise ValueError("Wait for mission upload/start to finish before editing")
                s.clear_waypoints()
            elif action == "close_loop":
                if c.is_uploading_mission or c.is_starting_mission:
                    raise ValueError("Wait for mission upload/start to finish before editing")
                c.close_waypoint_loop()
            elif action in {"add_waypoint", "move_waypoint", "remove_waypoint", "load"}:
                if c.is_uploading_mission or c.is_starting_mission:
                    raise ValueError("Wait for mission upload/start to finish before editing")
                if action == "add_waypoint":
                    lat, lon = coordinates(data)
                    c.add_waypoint(lat, lon, number(data.get("alt", 2), -1000, 10000))
                elif action == "load":
                    if not s.load_waypoints(file_path(data)):
                        raise ValueError("Could not load mission file")
                else:
                    index = data.get("index")
                    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(c.waypoints):
                        raise ValueError("Invalid waypoint index")
                    if action == "move_waypoint":
                        c.update_waypoint_pos(index, *coordinates(data))
                    else:
                        c.remove_waypoint(index)
            elif action == "save":
                if not s.save_waypoints(file_path(data)):
                    raise ValueError("Could not save mission file")
            elif action == "padding":
                if c.is_armed or c.mission_started or c.mission_uploaded or c.waypoints:
                    raise ValueError("Lake padding is locked during missions")
                self.geometry.safety_padding_m = number(data.get("meters"), 0, 10)
            elif action == "export_lake":
                path = Path(file_path(data)).with_suffix(".geojson")
                path.write_text(json.dumps(self.geometry.lake_geojson(), indent=2) + "\n", encoding="utf-8")
                c.set_status_msg(f"Exported lake safety GeoJSON: {path}")
            else:
                raise ValueError("Unknown command")
        return {"ok": True}

    def prepare_quit(self):
        """Pause manual input while the native quit confirmation is visible."""
        with self._commands:
            self.manual.active = False
            self.manual.zero()
            return {"armed": self.vehicle.quit_is_armed}

    def request_shutdown(self, confirmed_armed=False):
        """Recheck arming at the shutdown boundary, after the native dialog."""
        with self._commands:
            with self.vehicle._mav_send_lock:
                if self.vehicle.quit_is_armed and not confirmed_armed:
                    return False
            self.execution.takeover("Backend shutting down")
            if self.execution.stopping:
                self.execution.tick()
                if self.execution.stopping:
                    raise PendingStopError("Waiting for vehicle to confirm AUTO stop before shutdown")
            with self.vehicle._mav_send_lock:
                self.vehicle.running = False
            self._closing = True
            self.manual.active = False
            self.manual.zero()
            self.vehicle.simulating_mission = False
            return True

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            deadline = time.monotonic() + 8
            while True:
                try:
                    self.request_shutdown(confirmed_armed=True)
                    break
                except PendingStopError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            self._closed = True
            self._close_resources()

    def _close_resources(self):
        self._stop.set()
        if self.vehicle.thruster_limits.worker:
            self.vehicle.thruster_limits.worker.join(timeout=6)
        self.execution.close()
        self.manual.active = False
        self.manual.zero()
        # Neutral is sent before tearing down the MAVLink transport.
        for _ in range(5):
            self.vehicle.send_manual_control(0, 0)
            time.sleep(0.02)
        self.streamer.stop()
        if self.gamepad:
            self.gamepad.running = False
        self.vehicle.running = False
        self.vehicle.simulating_mission = False
        try:
            self.vehicle.transport.close()
        except Exception as exc:
            self.vehicle.log(f"[MAVLink] Transport close failed: {exc}")
        if self.vehicle.thread.is_alive():
            self.vehicle.thread.join(timeout=4.5)
        if self.worker.is_alive():
            self.worker.join(timeout=1)
        if self.gamepad and self.gamepad.is_alive():
            self.gamepad.join(timeout=1)
        try:
            self.vehicle.recorder.close()
        finally:
            self.tiles.close()
