"""Adapt the shared vehicle runtime to ROS without exposing onboard file paths."""
from collections import deque
import json
from pathlib import Path
import secrets
import tempfile
import time

from backend.bridge.validation import number
from .archive import is_mavlink
from boats.bluerobotics.backend.input.manual_control import INPUT_LEASE_S, MAX_MANUAL_INPUT

MISSION_FILES = {"load", "save", "export_lake"}


class MavlinkSession:
    def __init__(self, runtime):
        self.runtime = runtime
        self.records = deque(maxlen=512)
        self.challenge = None
        self.owner = None
        runtime.vehicle.recorder.subscribe_live(self.records.append)

    def frame(self, body):
        # Only the desktop asks for source records. SDK and GPS polls stay small.
        records = []
        for _ in range(min(128, len(self.records))):
            r = self.records.popleft()
            if not is_mavlink(r) and r.topic != "/input/JOYSTICK":
                continue
            row = [r.topic, r.payload, r.receive_timestamp_ns, r.timestamp_ns]
            try:
                json.dumps(row, allow_nan=False)
            except (ValueError, TypeError):
                continue
            records.append(row)
        return {"records": records}

    def input(self, body):
        # Use the boat's monotonic clock, never a timestamp from another host.
        # Each challenge predates the next HID sample and can be consumed once.
        now = time.monotonic()
        owner = body.get("owner")
        if not isinstance(owner, str) or len(owner) != 32:
            raise ValueError("Expected a joystick session")
        if self.runtime.manual.active and owner != self.owner:
            raise ValueError("Another joystick is active")
        previous = self.challenge
        token = secrets.token_hex(16)
        self.challenge = (token, now, owner)
        if previous and previous[2] == owner and body.get("token") == previous[0] and now - previous[1] < INPUT_LEASE_S:
            throttle, yaw = (number(body.get(k), -MAX_MANUAL_INPUT, MAX_MANUAL_INPUT)
                             for k in ("throttle", "yaw"))
            runtime = self.runtime
            with runtime._commands:
                if runtime.vehicle.emergency_stopped or runtime.execution.busy:
                    raise ValueError("Joystick input unavailable during stop or SDK control")
                self.owner = owner
                runtime._last_ui = previous[1]
                runtime._accept_gamepad_sample(throttle, yaw, "GAMEPAD", acquired_at=previous[1])
        return {"token": token}

    def command(self, action, body):
        if action == "viewer_records":
            return self.frame(body)
        if action == "viewer_gamepad":
            return self.input(body)
        if action == "manual" or (action == "manual_active" and body.get("active") is True):
            if (not self.challenge or self.challenge[2] != body.get("owner")
                    or self.owner != body.get("owner") or time.monotonic() - self.runtime._last_gamepad >= INPUT_LEASE_S):
                raise ValueError("Connect a joystick and wait for fresh input")
        if action == "prepare_quit":
            return self.runtime.prepare_quit()
        if action == "load_mcap" or "output_dir" in body or body.get("operation") in {"record_begin", "record_end"}:
            raise ValueError("Use the desktop viewer or onboard recorder for recording files")
        if action in MISSION_FILES:
            with tempfile.TemporaryDirectory() as folder:
                suffix = body.get("suffix", ".geojson") if action == "load" else ".geojson"
                if suffix not in {".json", ".geojson", ".txt", ".waypoints", ".csv", ".plan"}:
                    raise ValueError("Unsupported waypoint file type")
                path = Path(folder) / ("mission" + suffix)
                if action == "load":
                    content = body.get("content")
                    if not isinstance(content, str) or len(content) > 2**20:
                        raise ValueError("Expected mission text up to 1 MiB")
                    path.write_text(content, encoding="utf-8")
                result = self.runtime.command(action, {"path": str(path)})
                if action != "load":
                    result["content"] = path.read_text(encoding="utf-8")
                return result
        return self.runtime.command(action, body)
