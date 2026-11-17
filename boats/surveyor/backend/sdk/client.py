"""Synchronous Surveyor client; observation never renews a control lease."""
import json
from contextlib import contextmanager
from dataclasses import dataclass
import math
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .discovery import endpoint_path


class SurveyorAPIError(RuntimeError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class CameraFrame:
    jpeg: bytes
    acquired_ns: int
    sequence: int


class Mission:
    def __init__(self, control, info):
        self.control = control
        self.id = info["id"]

    def status(self):
        mission = self.control.client.state().get("mission")
        if mission is None or mission["id"] != self.id:
            raise RuntimeError("Mission was replaced or is no longer available")
        return mission

    def start(self, *, arrival_radius_m=2, timeout_s=300, mode_timeout_s=10):
        return self.control._call("mission_start", mission_id=self.id,
                                  arrival_radius_m=arrival_radius_m,
                                  timeout_s=timeout_s, mode_timeout_s=mode_timeout_s)["mission"]

    def cancel(self):
        return self.control._call("mission_cancel", mission_id=self.id)["mission"]

    def _wait(self, target, pending, timeout):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Mission wait timeout must be finite and positive")
        deadline = time.monotonic() + timeout
        terminal = False
        try:
            while True:
                info = self.status()
                if info["status"] == target:
                    return info
                if info["status"] not in pending:
                    terminal = info["status"] in {"completed", "cancelled", "failed"}
                    raise RuntimeError(f"Mission {info['status']}: {info.get('reason')}")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Mission wait timed out")
                self.control.renew()
                time.sleep(min(0.1, self.control.lease_s / 3, max(0, deadline - time.monotonic())))
        except BaseException as exc:
            if not terminal:
                try:
                    self.cancel()
                except Exception as cleanup:
                    exc.add_note(f"Mission cancellation also failed: {cleanup}")
            raise

    def wait_until_uploaded(self, timeout=120):
        """Renew this scope while uploading; interrupted waits cancel this mission."""
        return self._wait("uploaded", {"uploading"}, timeout)

    def wait_until_finished(self, timeout=360):
        """Renew control while executing; completion is a GPS proximity estimate."""
        return self._wait("completed", {"starting", "running"}, timeout)


class Control:
    def __init__(self, client, info):
        self.client = client
        self.id = info["id"]
        self.lease_s = info["lease_s"]
        self.released = False

    def _call(self, action, **data):
        if self.released:
            raise RuntimeError("Surveyor control has been released")
        return self.client._command(action, id=self.id, **data)

    def set_thruster_mode(self, thrust, thrust_diff):
        return self._call("thruster", thrust=thrust, thrust_diff=thrust_diff)

    def set_heading_mode(self, thrust, degrees):
        return self._call("heading", thrust=thrust, degrees=degrees)

    def set_speed_mode(self, speed_knots, degrees):
        return self._call("speed", speed_knots=speed_knots, degrees=degrees)

    def set_compass_cal_mode(self):
        return self._call("compass_cal")

    def set_power(self, device, enabled):
        """Switch a documented power circuit. Write success is not power feedback."""
        return self._call("power", device=device, enabled=enabled)

    def set_hypack_mode(self):
        return self._call("hypack")

    def set_standby_mode(self):
        return self._call("standby")

    def set_station_keep_mode(self):
        return self._call("station_keep")

    def set_waypoint_mode(self):
        """Activate the route already onboard; upload is a later mission API."""
        return self._call("waypoint")

    def set_erp_mode(self):
        return self._call("erp")

    def renew(self):
        """Explicit heartbeat. Call before lease_s elapses; sends no boat command."""
        return self._call("renew")

    def upload_route(self, route):
        """Queue a validated Route; returns immediately without starting motion."""
        from ..controller.missions import Route
        if not isinstance(route, Route):
            raise ValueError("Expected a Surveyor Route")
        info = self._call("route_upload", **route.to_dict())["mission"]
        return Mission(self, info)

    def mission(self, identifier):
        """Attach a mission handle to this scope, e.g. after uploading in another scope."""
        return Mission(self, {"id": identifier})

    def release(self):
        if self.released:
            return
        try:
            return self.client._command("release", id=self.id)
        finally:
            # No implicit retry after an uncertain HTTP/write outcome.
            self.released = True
            self.client._controls.discard(self)

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        try:
            self.release()
        except Exception as cleanup:
            if error is None:
                raise
            error.add_note(f"Surveyor control release also failed: {cleanup}")


class MissionControl:
    def __init__(self, url=None, token=None, *, endpoint_file=None, timeout=3.0):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        if url is None:
            path = Path(endpoint_file) if endpoint_file is not None else endpoint_path()
            try:
                info = json.loads(path.read_text())
            except FileNotFoundError:
                raise RuntimeError("Start the Surveyor backend first; no connection file exists") from None
            if not isinstance(info, dict) or info.get("boat") != "surveyor" or info.get("api_version") != 1:
                raise ValueError("Connection file does not describe a supported Surveyor backend")
            url, token = info.get("url"), info.get("token")
        parts = urlsplit(url) if isinstance(url, str) else None
        if parts is None or parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1") or parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
            raise ValueError("Surveyor API URL must be a loopback HTTP address")
        if not isinstance(token, str) or not token:
            raise ValueError("A backend bearer token is required")
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._controls = set()
        self._closed = False
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.headers["Authorization"] = f"Bearer {token}"
        try:
            self.state()  # Verify explicit URLs too, before any command.
        except Exception:
            self.http.close()
            raise

    def _request(self, path, data=None):
        if self._closed:
            raise RuntimeError("Surveyor SDK client is closed")
        with self.http.request("GET" if data is None else "POST", self.url + path,
                               json=data, timeout=self.timeout) as response:
            payload = response.json()
            if not isinstance(payload, dict):
                raise RuntimeError("Invalid Surveyor API response")
            if not response.ok:
                raise SurveyorAPIError(response.status_code, payload.get("error", "Surveyor API request failed"))
            return payload

    def _command(self, action, **data):
        return self._request("/command", dict(action=action, **data))

    @contextmanager
    def recording_batch(self, label):
        """Record an entire experiment, including control release, in its own files."""
        info = self._command("recording_batch_start", label=label)
        try:
            yield info
        except BaseException as exc:
            try:
                self._command("recording_batch_finish", batch_id=info["batch_id"],
                              status="interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                              reason=str(exc))
            except Exception as cleanup:
                exc.add_note(f"Experiment recording finalization also failed: {cleanup}")
            raise
        else:
            self._command("recording_batch_finish", batch_id=info["batch_id"], status="completed")

    def state(self):
        result = self._request("/sdk/state")
        if result.get("boat") != "surveyor" or result.get("api_version") != 1:
            raise RuntimeError("Backend is not a supported Surveyor API")
        return result

    def sensors(self):
        """Return cached sensor samples/health; never polls hardware or renews control."""
        return self.state()["sensors"]

    def camera_frame(self):
        """Fetch the latest fresh JPEG and its acquisition timestamp/sequence."""
        if self._closed:
            raise RuntimeError("Surveyor SDK client is closed")
        with self.http.get(self.url + "/sensors/camera.jpg", timeout=self.timeout) as response:
            if not response.ok:
                raise SurveyorAPIError(response.status_code, response.json().get("error", "Camera unavailable"))
            if response.headers.get("Content-Type") != "image/jpeg":
                raise RuntimeError("Invalid camera response content type")
            return CameraFrame(response.content, int(response.headers["X-Acquired-Timestamp-Ns"]),
                               int(response.headers["X-Frame-Sequence"]))

    def control(self, label="sdk"):
        """Acquire exclusive control; context exit requests standby if moving.

        Renew explicitly before the returned lease expires. State polling does
        not renew control and this SDK starts no background heartbeat thread.
        """
        handle = Control(self, self._command("acquire", label=label))
        self._controls.add(handle)
        return handle

    def stop(self):
        """Revoke any owner and request a latched global software stop."""
        return self._command("stop")

    def disable_thrusters(self):
        """Global standby + THR_OFF; revoke ownership and latch the software stop."""
        return self._command("power", device="thrusters", enabled=False)

    def reset_stop(self):
        return self._command("reset_stop")

    def close(self):
        if self._closed:
            return
        errors = []
        for control in list(self._controls):
            try:
                control.release()
            except Exception as exc:
                errors.append(exc)
        self.http.close()
        self._closed = True
        if errors:
            raise ExceptionGroup("Surveyor control release failed", errors)

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        try:
            self.close()
        except Exception as cleanup:
            if error is None:
                raise
            error.add_note(f"Surveyor SDK cleanup also failed: {cleanup}")
