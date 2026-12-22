"""Synchronous Surveyor client; observation never renews a control lease."""
import json
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import repeat
import math
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from backend.bridge.validation import number
from .discovery import endpoint_path
from ..control_timing import DEFAULT_CONTROL_RATE_HZ, control_period
from ..navigation import navigation_state

METRES_PER_SECOND_PER_KNOT = 1852 / 3600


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
        """Read this mission’s current state. Raise an error if another mission replaced it."""
        mission = self.control.client.state().get("mission")
        if mission is None or mission["id"] != self.id:
            raise RuntimeError("Mission was replaced or is no longer available")
        return mission

    def start(self, *, arrival_radius_m=2, timeout_s=300, mode_timeout_s=10):
        """Request execution of the uploaded route. Distances are in metres and timeouts in seconds."""
        return self.control._call("mission_start", mission_id=self.id,
                                  arrival_radius_m=arrival_radius_m,
                                  timeout_s=timeout_s, mode_timeout_s=mode_timeout_s)["mission"]

    def cancel(self):
        """Request cancellation and return the updated mission state."""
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


@dataclass(frozen=True)
class Recording:
    id: str
    directory: Path


class Control:
    def __init__(self, client, info, *, kind="axes"):
        self.kind = kind
        self.client = client
        self.id = info["id"]
        self.lease_s = info["lease_s"]
        self.released = False

    def _call(self, action, **data):
        if self.released:
            raise RuntimeError("Surveyor control has been released")
        return self.client._command(action, id=self.id, **data)

    def set(self, *, throttle=None, steering=None, left=None, right=None,
            thrust_pct=None, thrust_diff_pct=None, heading_deg=None, speed_knots=None):
        """Send normalized axes or left/right inputs, or a native Surveyor target.

        Supply thrust_pct (optional thrust_diff_pct, default 0) for direct thrust (PSEAC T),
        thrust_pct/heading_deg for heading hold (PSEAC C), or
        speed_knots/heading_deg for speed and heading hold (PSEAC G).
        Percentages and degrees are integers; speed is in knots. Renew or send
        another target before lease_s expires. Speed mode requires fresh GPS.
        """
        if any(value is not None for value in (throttle, steering, left, right)):
            if any(value is not None for value in (thrust_pct, thrust_diff_pct, heading_deg, speed_knots)):
                raise ValueError("Choose normalized inputs or native Surveyor targets")
            if self.kind == "thrusters":
                if throttle is not None or steering is not None:
                    raise ValueError("Thruster control requires left and right")
                left, right = number(left, -1, 1), number(right, -1, 1)
                throttle, steering = (left + right) / 2, (left - right) / 2
            else:
                if left is not None or right is not None:
                    raise ValueError("Axis control requires throttle and steering")
                throttle, steering = number(throttle, -1, 1), number(steering, -1, 1)
            return self.set_thruster_mode(round(throttle * 100), round(steering * 100))

        if speed_knots is not None and heading_deg is not None and thrust_pct is None and thrust_diff_pct is None:
            return self.set_speed_mode(speed_knots, heading_deg)
        if thrust_pct is not None and heading_deg is not None and speed_knots is None and thrust_diff_pct is None:
            return self.set_heading_mode(thrust_pct, heading_deg)
        if thrust_pct is not None and heading_deg is None and speed_knots is None:
            return self.set_thruster_mode(thrust_pct, 0 if thrust_diff_pct is None else thrust_diff_pct)
        raise ValueError("Supply thrust_pct/thrust_diff_pct, thrust_pct/heading_deg, or speed_knots/heading_deg")

    def _target_period(self, rate_hz):
        period = control_period(rate_hz)
        if period >= self.lease_s:
            raise ValueError("Control period must be shorter than the control lease")
        return period

    def _run_targets(self, targets, period, seconds=None):
        result = None
        active = False
        deadline = None
        next_tick = time.monotonic()
        targets = iter(targets)
        try:
            while True:
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    break
                wake = next_tick if deadline is None else min(next_tick, deadline)
                if wake > now:
                    time.sleep(wake - now)
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    break
                try:
                    target = next(targets)
                except StopIteration:
                    break
                if not isinstance(target, Mapping):
                    raise ValueError("Each streamed target must be a mapping of set() arguments")
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    break
                next_tick = now + period
                result = self.set(**target)
                if not active and seconds is not None:
                    deadline = time.monotonic() + seconds
                active = True
        except BaseException as exc:
            if active:
                try:
                    self.stop()
                except Exception as cleanup:
                    exc.add_note(f"Surveyor standby also failed: {cleanup}")
            raise
        else:
            if active:
                self.stop()
        return result

    def stream(self, targets, *, rate_hz=DEFAULT_CONTROL_RATE_HZ):
        """Send successive control targets at the requested rate in hertz."""
        return self._run_targets(targets, self._target_period(rate_hz))

    def hold(self, seconds, *, rate_hz=DEFAULT_CONTROL_RATE_HZ, **target):
        """Repeat a control target for the given number of seconds, then request standby."""
        if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
                or not math.isfinite(seconds) or not 0 < seconds <= 86400):
            raise ValueError("Hold duration must be finite, positive and at most one day")
        return self._run_targets(repeat(target), self._target_period(rate_hz), seconds)

    def move(self, *, heading_deg, duration_s, speed_mps=None, speed_knots=None, thrust_pct=None,
             rate_hz=DEFAULT_CONTROL_RATE_HZ):
        """Hold a magnetic heading and speed, then request standby."""
        if speed_mps is not None:
            if speed_knots is not None or thrust_pct is not None:
                raise ValueError("Specify only one of speed_mps, speed_knots or thrust_pct")
            speed = number(speed_mps, 0, 7.5 * METRES_PER_SECOND_PER_KNOT)
            speed_knots = round(speed / METRES_PER_SECOND_PER_KNOT, 8)
        return self.hold(duration_s, rate_hz=rate_hz, heading_deg=heading_deg,
                         speed_knots=speed_knots, thrust_pct=thrust_pct)

    def stop(self):
        """Request standby for this scope and retain ownership; no global latch."""
        return self.set_standby_mode()

    def go_to(self, destination, *, speed_mps=None, recovery_point=None,
              throttle_pct=None, arrival_radius_m=1, timeout_s=180):
        """Upload and run a single-waypoint mission under this control scope."""
        return self.follow_waypoints((destination,), speed_mps=speed_mps,
                                     recovery_point=recovery_point, throttle_pct=throttle_pct,
                                     arrival_radius_m=arrival_radius_m, timeout_s=timeout_s)

    def follow_waypoints(self, waypoints, *, speed_mps=None, recovery_point=None,
                         throttle_pct=None, arrival_radius_m=1, timeout_s=180):
        """Upload and execute a native route, renewing control while waiting."""
        from ..controller.missions import Route, Waypoint

        if speed_mps is not None:
            raise ValueError("Surveyor routes use the configured thrust. Use move() for speed_mps.")
        if recovery_point is None:
            draft = self.client.state()
            if not draft.get("recovery_point"):
                raise ValueError("Set the recovery point on the map or pass recovery_point")
            recovery_point = Waypoint.from_dict(draft["recovery_point"])
            if throttle_pct is None:
                throttle_pct = draft.get("mission_throttle_pct", 20)
        radius = number(arrival_radius_m, 0.5, 50)
        timeout = number(timeout_s, 1, 86400)
        route = Route(tuple(Waypoint(point.lat, point.lon) for point in waypoints),
                      Waypoint(recovery_point.lat, recovery_point.lon),
                      20 if throttle_pct is None else throttle_pct)
        mission = self.upload_route(route)
        mission.wait_until_uploaded()
        try:
            mission.start(arrival_radius_m=radius, timeout_s=timeout)
        except BaseException as exc:
            try:
                mission.cancel()
            except Exception as cleanup:
                exc.add_note(f"Mission cancellation also failed: {cleanup}")
            raise
        return mission.wait_until_finished(timeout=timeout + 1)

    def set_thruster_mode(self, thrust, thrust_diff):
        """Request native thrust and differential thrust in percent."""
        return self._call("thruster", thrust=thrust, thrust_diff=thrust_diff)

    def set_heading_mode(self, thrust, degrees):
        """Request a heading in degrees with a fixed thrust percentage."""
        return self._call("heading", thrust=thrust, degrees=degrees)

    def set_speed_mode(self, speed_knots, degrees):
        """Request a speed in knots and heading in degrees."""
        return self._call("speed", speed_knots=speed_knots, degrees=degrees)

    def set_compass_cal_mode(self):
        """Request the controller’s compass calibration mode."""
        return self._call("compass_cal")

    def set_power(self, device, enabled):
        """Switch a documented power circuit. Write success is not power feedback."""
        return self._call("power", device=device, enabled=enabled)

    def set_hypack_mode(self):
        """Request HYPACK control mode."""
        return self._call("hypack")

    def set_standby_mode(self):
        """Ask the controller to enter standby."""
        return self._call("standby")

    def set_station_keep_mode(self):
        """Request station keeping at the current position."""
        return self._call("station_keep")

    def set_waypoint_mode(self):
        """Activate the validated route already onboard."""
        return self._call("waypoint")

    def set_erp_mode(self):
        """Request the controller’s emergency recovery point mode."""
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
        """Give up this control lease. Calling release again has no effect."""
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


class Routes:
    """Read or edit the map draft on a Surveyor workspace backend."""

    def __init__(self, client):
        self.client = client

    def get(self):
        """Read the current route draft without starting a mission."""
        from ..controller.missions import Waypoint

        result = self.client._command("route_get")
        return tuple(Waypoint.from_dict(point) for point in result["waypoints"])

    def set(self, waypoints):
        """Replace the draft with the supplied waypoints without starting a mission."""
        return self.client._command("route_set",
                                    waypoints=[dict(lat=point.lat, lon=point.lon) for point in waypoints])

    def move(self, index, point):
        """Replace the waypoint at a zero-based index in the route draft."""
        return self.client._command("move_waypoint", index=index, lat=point.lat, lon=point.lon)


class MissionControl:
    default_mode = "live"
    _transport = None

    @classmethod
    def from_ros(cls, transport):
        """Create a Surveyor client that uses an existing ROS transport."""
        client = cls.__new__(cls)
        client._transport = transport
        client._closed = False
        client._controls = set()
        client.routes = Routes(client)
        return client

    @classmethod
    def connect(cls, endpoint_file=None):
        """Connect to the existing Surveyor backend using its discovery file."""
        return cls(endpoint_file=endpoint_file)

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
        self.routes = Routes(self)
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
        if self._transport is not None:
            return self._transport.request(path, data)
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
    def record(self, name):
        """Record an experiment and expose its identifier and output directory."""
        if self._transport is not None:
            from backend.ros.recording import record

            with record(self._transport, name) as recording:
                yield recording
            return
        with self.recording_batch(name) as info:
            yield Recording(info["batch_id"], Path(info["directory"]))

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

    def state(self, *, gps_source="direct"):
        """Observe state using direct GPS by default, without renewing control.

        Position/speed messages and values come from the backend's port-8200
        reader. Source loss reports gps_ready=False; there is no silent fallback.
        gps_source='operator' explicitly selects the legacy operator GPS view.
        Control authority and link health always remain operator-derived.
        """
        if gps_source not in {"direct", "operator"}:
            raise ValueError("gps_source must be 'direct' or 'operator'")
        result = self._request("/sdk/state")
        if result.get("boat") != "surveyor" or result.get("api_version") != 1:
            raise RuntimeError("Backend is not a supported Surveyor API")
        state = navigation_state(result, gps_source=gps_source)
        values = state["values"]
        state["lat"] = values.get("latitude_deg") if state.get("gps_ready") else None
        state["lon"] = values.get("longitude_deg") if state.get("gps_ready") else None
        return state

    def navigation(self):
        """Return direct GPS samples, validity, receive times, and source health."""
        return self.state()["navigation"]

    def sensors(self):
        """Return cached sensor samples/health; never polls hardware or renews control."""
        return self.state()["sensors"]

    def camera_frame(self):
        """Fetch the latest fresh JPEG and its acquisition timestamp/sequence."""
        if self._closed:
            raise RuntimeError("Surveyor SDK client is closed")
        if self._transport is not None:
            raise RuntimeError("The ROS connection does not expose camera frames")
        with self.http.get(self.url + "/sensors/camera.jpg", timeout=self.timeout) as response:
            if not response.ok:
                raise SurveyorAPIError(response.status_code, response.json().get("error", "Camera unavailable"))
            if response.headers.get("Content-Type") != "image/jpeg":
                raise RuntimeError("Invalid camera response content type")
            return CameraFrame(response.content, int(response.headers["X-Acquired-Timestamp-Ns"]),
                               int(response.headers["X-Frame-Sequence"]))

    def control(self, label="sdk", *, mode=None, kind="axes"):
        """Acquire exclusive control; context exit requests standby if moving.

        Renew explicitly before the returned lease expires. State polling does
        not renew control and this SDK starts no background heartbeat thread.
        """
        if label == "simulation" or mode not in (None, "live"):
            raise ValueError("Surveyor requires a connected controller and supports live mode only")
        if kind not in ("axes", "thrusters"):
            raise ValueError("Choose axes or thrusters")
        handle = Control(self, self._command("acquire", label=label), kind=kind)
        self._controls.add(handle)
        return handle

    def stop(self):
        """Revoke any owner and request a latched global software stop."""
        return self._command("stop")

    def disable_thrusters(self):
        """Global standby + THR_OFF; revoke ownership and latch the software stop."""
        return self._command("power", device="thrusters", enabled=False)

    def reset_stop(self):
        """Request that the controller clear the software stop latch."""
        return self._command("reset_stop")

    def close(self):
        """Release outstanding control leases and close the client connection."""
        if self._closed:
            return
        errors = []
        for control in list(self._controls):
            try:
                control.release()
            except Exception as exc:
                errors.append(exc)
        if self._transport is not None:
            self._transport.close()
        else:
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
