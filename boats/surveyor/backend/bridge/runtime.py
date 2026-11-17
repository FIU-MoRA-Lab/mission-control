"""Surveyor API contract and exclusive, expiring control capabilities.

Reading state never renews control. Stop/release revoke ownership before sending
standby. Expired or replaced clients cannot renew, command, or stop a new owner.
"""
from collections import OrderedDict
import hashlib
import hmac
import json
import secrets
import threading
import time
import uuid

from backend.paths import log_directory

from ..controller import ControllerRuntime, SurveyorController
from ..controller.missions import MissionSession, Route
from ..searobotics.commands import power_body


class SurveyorBackend:
    def __init__(self, controller=None, *, record=True, clock=time.monotonic, sensors=None):
        self.controller = controller if controller is not None else SurveyorController()
        self._clock = clock
        self._lock = threading.RLock()
        self._owner = None
        self._ended = OrderedDict()
        self._closing = False
        self._recording_batch = None
        self.missions = MissionSession(self.controller, clock=clock)
        self.runtime = ControllerRuntime(self.controller, record=record, on_tick=self._tick)
        self.recording = None
        if self.controller.recorder is not None:
            # Keep all durable Surveyor formats available in standalone and
            # workspace runs; the native viewer can attach to this adapter.
            from ..visualization import SurveyorVisualization
            self.recording = SurveyorVisualization(self.controller.recorder)
        self.sensors = sensors
        if self.sensors is not None:
            self.sensors.recorder = self.controller.recorder
        self.tiles = self  # The shared HTTP server can reject unsupported tile URLs.

    def png(self, *_):
        raise ValueError("Surveyor map tiles are not configured yet")

    def start(self):
        self.runtime.start()
        if self.sensors is not None:
            try:
                self.sensors.start()
            except Exception:
                self.runtime.close()
                raise
        return self

    def sensor_response(self, path):
        if path != "/sensors/camera.jpg":
            raise ValueError("Unknown Surveyor sensor resource")
        if self.sensors is None:
            raise OSError("Surveyor sensor collection is disabled")
        jpeg, metadata = self.sensors.camera_frame()
        return jpeg, "image/jpeg", {"X-Acquired-Timestamp-Ns": metadata["acquired_ns"],
                                     "X-Frame-Sequence": metadata["sequence"]}

    def _log(self, event, **data):
        return self.controller._record(event, **data)

    @staticmethod
    def _digest(identifier):
        return hashlib.sha256(identifier.encode()).hexdigest()

    def _revoke(self, reason):
        owner, self._owner = self._owner, None
        if owner is not None:
            self._ended[self._digest(owner["id"])] = reason
            while len(self._ended) > 128:
                self._ended.popitem(last=False)
            self._log("control_released", owner=owner["public_id"], reason=reason)
            return self.missions.owner_lost(owner["public_id"], reason)
        return False

    def _tick(self):
        with self._lock:
            self._expire_owner()
            self.missions.tick()

    def _expire_owner(self):
        with self._lock:
            if self._owner is None:
                return
            state = self.controller.snapshot()
            reason = ("owner_lease_expired" if self._clock() >= self._owner["until"] else
                      "disconnected" if not state["connected"] else
                      "stop_latched" if state["stop_latched"] else
                      "status_stale" if not state["status_fresh"] else
                      "control_authority_lost" if state.get("link_has_control") is False else
                      "recording_failed" if state["recording_error"] else None)
            if reason:
                mission_active = self._revoke(reason)
                if state["connected"] and (state["control_lease_remaining_s"] is not None or mission_active):
                    self.controller.stop(reason=f"control_lost:{reason}")

    def state(self, refresh_ui=False):
        # refresh_ui is accepted for the shared HTTP contract; observation
        # intentionally has no ownership/lease side effects.
        with self._lock:
            result = self.controller.snapshot()
            owner = self._owner
            result.update(boat="surveyor", api_version=1, closing=self._closing,
                          mission=self.missions.snapshot(),
                          sensors=self.sensors.snapshot() if self.sensors is not None else {},
                          control=None if owner is None else dict(
                              owner=owner["public_id"], label=owner["label"],
                              lease_remaining_s=max(0, owner["until"] - self._clock()),
                          ))
            return result

    def _identifier(self, data):
        identifier = data.get("id")
        if not isinstance(identifier, str) or not 1 <= len(identifier) <= 128:
            raise ValueError("A control id is required")
        return identifier

    def _owned(self, data):
        identifier = self._identifier(data)
        if self._owner is None or not hmac.compare_digest(identifier, self._owner["id"]):
            raise RuntimeError("Control ownership is unavailable or belongs to another client")
        return self._owner

    def _ready(self):
        state = self.controller.snapshot()
        if not state["commands_enabled"]:
            raise RuntimeError("Surveyor backend is read-only; restart with --allow-commands for control")
        if not state["connected"] or not state["status_fresh"]:
            raise RuntimeError("Fresh Surveyor control status is required")
        if state.get("link_has_control") is False:
            raise RuntimeError("This Surveyor link is not the operator in control; use the primary command port (8001 on this boat) or hand over authority")
        if state["stop_latched"]:
            raise RuntimeError("Surveyor stop is latched; reset it explicitly")
        if state["recording_error"]:
            raise RuntimeError(f"Surveyor recording failed: {state['recording_error']}")

    def _release(self, data):
        identifier = self._identifier(data)
        if self._digest(identifier) in self._ended:
            return {"ok": True, "already_released": True}
        self._owned(data)
        mission_active = self._revoke("released_by_client")
        if self.controller.snapshot()["control_lease_remaining_s"] is not None or mission_active:
            result = self.controller.set_standby_mode()
            return {"ok": True, "command": result}
        return {"ok": True}

    def _start_recording_batch(self, label):
        self._ready()
        if (self._owner is not None or self.missions.active or self._recording_batch is not None
                or self.controller.snapshot()["control_lease_remaining_s"] is not None):
            raise RuntimeError("Release control and finish the current batch before starting an experiment recording")
        if self.controller.recorder is None:
            raise RuntimeError("Experiment batches require a recording-enabled backend")
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            raise ValueError("Experiment label must contain 1 to 80 characters")
        from ..recording import SurveyorRecorder
        from ..visualization import SurveyorVisualization
        identifier = uuid.uuid4().hex
        directory = log_directory() / "surveyor" / "batches" / identifier
        recorder = SurveyorRecorder(directory / "events.jsonl")
        visualization = None
        try:
            recorder.open()
            visualization = SurveyorVisualization(recorder)
            from boats.heron.backend.mapping.lake import LakeSafetyGeometry
            visualization.geometry(LakeSafetyGeometry().lake_geojson())
            recorder.set_recording(True)
            if not recorder.record("experiment_started", label=label, batch_id=identifier):
                raise RuntimeError(recorder.error or "Could not start experiment recording")
            self.controller.recorder.set_batch(recorder)
            info = dict(batch_id=identifier, label=label, directory=str(directory),
                        status="recording", started_ns=time.time_ns())
            (directory / "manifest.json").write_text(json.dumps(info, indent=2) + "\n")
            self._recording_batch = (info, recorder, visualization)
            return dict(info)
        except BaseException:
            self.controller.recorder.set_batch(None)
            recorder.close()
            if visualization is not None:
                visualization.close()
            raise

    def _finish_recording_batch(self, status, reason=None):
        info, recorder, visualization = self._recording_batch
        self.controller.recorder.set_batch(None)
        self._recording_batch = None
        recorder.record("experiment_finished", status=status, reason=reason)
        try:
            try:
                recorder.close()  # Drain events before finalizing MCAP/RRD subscribers.
            finally:
                visualization.close()
        except Exception as exc:
            recorder.error = recorder.error or f"Recording finalization failed: {exc}"
        info.update(status="recording_failed" if recorder.error else status,
                    reason=reason, recording_error=recorder.error, finished_ns=time.time_ns())
        from pathlib import Path
        (Path(info["directory"]) / "manifest.json").write_text(json.dumps(info, indent=2) + "\n")
        if recorder.error:
            raise RuntimeError(f"Experiment recording failed: {recorder.error}")
        return dict(info)

    def command(self, action, data):
        if not isinstance(action, str):
            raise ValueError("A command action is required")
        with self._lock:
            try:
                if self._closing:
                    raise RuntimeError("Surveyor backend is closing")
                if action == "recording_batch_start":
                    return self._start_recording_batch(data.get("label"))
                if action == "recording_batch_finish":
                    if self._recording_batch is None or data.get("batch_id") != self._recording_batch[0]["batch_id"]:
                        raise RuntimeError("Experiment recording batch is unavailable")
                    if self._owner is not None:
                        raise RuntimeError("Release experiment control before finishing its recording")
                    status = data.get("status")
                    if status not in {"completed", "failed", "interrupted"}:
                        raise ValueError("Invalid experiment recording result")
                    return self._finish_recording_batch(status, data.get("reason"))
                if action == "power":
                    # Validate before revoking ownership or touching the controller.
                    power_body(data.get("device"), data.get("enabled"))
                    if data["device"] == "thrusters" and data["enabled"] is False:
                        try:
                            self._revoke("thrusters_off")
                        finally:
                            result = self.controller.set_power("thrusters", False)
                        return {"ok": True, "command": result}
                self._expire_owner()
                if action == "stop":
                    self._revoke("global_stop")
                    return {"ok": True, "command": self.controller.stop(reason="operator_global_stop")}
                if action == "reset_stop":
                    if self._owner is not None:
                        raise RuntimeError("Release control before resetting stop")
                    self.controller.reset_stop()
                    return {"ok": True}
                if action == "acquire":
                    self._ready()
                    if self._owner is not None:
                        raise RuntimeError("Surveyor control is already owned")
                    label = data.get("label", "sdk")
                    if not isinstance(label, str) or not label.strip() or len(label) > 80:
                        raise ValueError("Control label must contain 1 to 80 characters")
                    public_id = uuid.uuid4().hex
                    recorder = self.controller.recorder
                    if (recorder is not None and recorder.recording and
                            not self._log("control_acquired", owner=public_id, label=label)):
                        raise RuntimeError("Could not record control acquisition")
                    self._owner = dict(id=secrets.token_urlsafe(32), public_id=public_id,
                                       label=label, until=self._clock() + self.controller.control_lease)
                    return {"id": self._owner["id"], "owner": public_id,
                            "lease_s": self.controller.control_lease}
                if action == "release":
                    return self._release(data)
                owner = self._owned(data)
                if action == "renew":
                    self._ready()
                    if self.controller.snapshot()["control_lease_remaining_s"] is not None:
                        self.controller.renew_control()
                    owner["until"] = self._clock() + self.controller.control_lease
                    return {"ok": True, "lease_s": self.controller.control_lease}
                if action == "route_upload":
                    route = Route.from_dict(data)
                    self._ready()
                    result = self.missions.upload(route, owner["public_id"])
                    owner["until"] = self._clock() + self.controller.control_lease
                    return {"ok": True, "mission": result}
                if action == "mission_start":
                    self._ready()
                    result = self.missions.start(data.get("mission_id"), owner["public_id"],
                                                 arrival_radius_m=data.get("arrival_radius_m", 2),
                                                 timeout_s=data.get("timeout_s", 300),
                                                 mode_timeout_s=data.get("mode_timeout_s", 10))
                    owner["until"] = self._clock() + self.controller.control_lease
                    return {"ok": True, "mission": result}
                if action == "mission_cancel":
                    result = self.missions.cancel(data.get("mission_id"))
                    return {"ok": True, "mission": result}
                if action == "power":
                    if self.missions.active:
                        raise RuntimeError("Stop the active mission before switching device power")
                    result = self.controller.set_power(data["device"], data["enabled"])
                    owner["until"] = self._clock() + self.controller.control_lease
                    self._log("api_command", owner=owner["public_id"], action=action, command_id=result["id"])
                    return {"ok": True, "command": result}
                if self.missions.active:
                    raise RuntimeError("Cancel the current mission before issuing another control mode")
                methods = {
                    "standby": lambda: self.controller.set_standby_mode(),
                    "thruster": lambda: self.controller.set_thruster_mode(data.get("thrust"), data.get("thrust_diff")),
                    "heading": lambda: self.controller.set_heading_mode(data.get("thrust"), data.get("degrees")),
                    "speed": lambda: self.controller.set_speed_mode(data.get("speed_knots"), data.get("degrees")),
                    "compass_cal": self.controller.set_compass_cal_mode,
                    "station_keep": self.controller.set_station_keep_mode,
                    "waypoint": self.controller.set_waypoint_mode,
                    "hypack": self.controller.set_hypack_mode,
                    "erp": self.controller.set_erp_mode,
                }
                if action not in methods:
                    raise ValueError(f"Unknown Surveyor action: {action}")
                result = methods[action]()
                owner["until"] = self._clock() + self.controller.control_lease
                self._log("api_command", owner=owner["public_id"], action=action, command_id=result["id"])
                return {"ok": True, "command": result}
            except (ValueError, RuntimeError, OSError) as exc:
                self._log("api_rejected", action=action, error=str(exc))
                raise

    def prepare_quit(self):
        with self._lock:
            mission_active = self._revoke("prepare_quit")
            if self.controller.snapshot()["control_lease_remaining_s"] is not None or mission_active:
                self.controller.set_standby_mode()
            return {"armed": False, "arming_supported": False, "controls_active": False}

    def request_shutdown(self, confirmed_armed=False):
        with self._lock:
            self.prepare_quit()
            self._closing = True
            return True

    def close(self):
        try:
            with self._lock:
                self._closing = True
                mission_active = self._revoke("backend_closed")
                state = self.controller.snapshot()
                if state["connected"] and (mission_active or state["control_lease_remaining_s"] is not None):
                    self.controller.set_standby_mode()
                if self._recording_batch is not None:
                    self._finish_recording_batch("interrupted", "Backend closed")
        finally:
            # Release the API lock before joining its runtime tick worker.
            try:
                if self.sensors is not None:
                    self.sensors.close()
            finally:
                try:
                    self.runtime.close()
                finally:
                    if self.recording is not None:
                        self.recording.close()
