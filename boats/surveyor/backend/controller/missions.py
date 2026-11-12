"""Validated routes and a nonblocking Surveyor upload/execution state machine.

Wire format follows the old FIU controller. There is no verified upload ACK;
GPS proximity estimates are explicitly distinguished from onboard completion.
"""
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import math
import time
import uuid

from backend.bridge.validation import number
from ..searobotics.commands import integer


@dataclass(frozen=True)
class Waypoint:
    latitude: float
    longitude: float

    def __post_init__(self):
        object.__setattr__(self, "latitude", number(self.latitude, -90, 90))
        object.__setattr__(self, "longitude", number(self.longitude, -180, 180))

    def to_dict(self):
        return dict(latitude=self.latitude, longitude=self.longitude)

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Expected a waypoint object with latitude and longitude")
        return cls(data.get("latitude"), data.get("longitude"))


@dataclass(frozen=True)
class Route:
    waypoints: tuple[Waypoint, ...]
    recovery_point: Waypoint
    throttle_pct: int = 20

    def __post_init__(self):
        if not isinstance(self.waypoints, (list, tuple)) or not 1 <= len(self.waypoints) <= 256:
            raise ValueError("A route needs 1 to 256 waypoints (application limit)")
        if not all(isinstance(point, Waypoint) for point in self.waypoints) or not isinstance(self.recovery_point, Waypoint):
            raise ValueError("Route points must be Waypoint instances")
        object.__setattr__(self, "waypoints", tuple(self.waypoints))
        object.__setattr__(self, "throttle_pct", integer(self.throttle_pct, 1, 70, "route throttle_pct"))

    @classmethod
    def from_dict(cls, data):
        points = data.get("waypoints")
        if not isinstance(points, list) or not 1 <= len(points) <= 256:
            raise ValueError("A route needs 1 to 256 waypoints")
        return cls(tuple(Waypoint.from_dict(point) for point in points),
                   Waypoint.from_dict(data.get("recovery_point")), data.get("throttle_pct", 20))

    def to_dict(self):
        return dict(waypoints=[point.to_dict() for point in self.waypoints],
                    recovery_point=self.recovery_point.to_dict(), throttle_pct=self.throttle_pct)


def _degrees_minutes(value, latitude):
    # Round before splitting so 59.99996 minutes carries into the next degree.
    units = int((Decimal(str(abs(value))) * 600000).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    degrees, remainder = divmod(units, 600000)
    minutes, fraction = divmod(remainder, 10000)
    return f"{degrees:0{2 if latitude else 3}d}{minutes:02d}.{fraction:04d}"


def waypoint_body(point, index):
    return (f"OIWPL,{_degrees_minutes(point.latitude, True)},{'S' if point.latitude < 0 else 'N'},"
            f"{_degrees_minutes(point.longitude, False)},{'W' if point.longitude < 0 else 'E'},{index}")


def upload_bodies(route):
    """Return unframed bodies; recovery point has wire index zero."""
    count = len(route.waypoints) + 2  # PSEAR + recovery point + route points.
    return ["PSEAC,L,0,0,0,", f"PSEAC,F,{count},000,000,",
            f"PSEAR,0,000,{route.throttle_pct},0,000",
            waypoint_body(route.recovery_point, 0),
            *(waypoint_body(point, index) for index, point in enumerate(route.waypoints, 1)),
            "PSEAC,F,000,000,000", "PSEAC,L,0,0,0,"]


def distance_m(a, b):
    lat1, lat2 = math.radians(a.latitude), math.radians(b.latitude)
    delta = math.radians(b.longitude - a.longitude)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta / 2) ** 2
    return 6371008.8 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


class MissionSession:
    ACTIVE = {"uploading", "starting", "running"}

    def __init__(self, controller, *, clock=time.monotonic, upload_interval=0.1):
        self.controller = controller
        self._clock = clock
        self.upload_interval = upload_interval
        self._mission = None
        self._route = None
        self._frames = []
        self._next_send = 0
        self._last_position_ns = None
        self._last_status_ns = None

    @property
    def active(self):
        return self._mission is not None and self._mission["status"] in self.ACTIVE

    def snapshot(self):
        return deepcopy(self._mission)

    def _transition(self, status, reason=None):
        self._mission.update(status=status, reason=reason, updated_ns=time.time_ns())
        self.controller._record("mission_transition", mission=deepcopy(self._mission))

    def upload(self, route, owner):
        if self.active:
            raise RuntimeError("Cancel the current mission before replacing it")
        state = self.controller.snapshot()
        if state["control_lease_remaining_s"] is not None:
            raise RuntimeError("Request standby before uploading a route")
        self._route = route
        self._frames = upload_bodies(route)
        self._mission = dict(
            id=uuid.uuid4().hex, owner=owner, route=route.to_dict(), status="uploading",
            reason=None, upload_outcome="pending", upload_confirmed=False,
            frames_sent=0, frames_total=len(self._frames), waypoint_count=len(route.waypoints),
            waypoints_reached=0, distance_to_next_m=None, progress_source="gps_proximity_estimate",
            completion_confirmed=False, connection_generation=state["connection_generation"],
            created_ns=time.time_ns(), updated_ns=time.time_ns(),
        )
        self._next_send = self._clock()
        if not self.controller._record("mission_created", mission=self.snapshot()):
            self._transition("failed", "Could not record mission creation")
            raise RuntimeError("Could not record mission creation")
        return self.snapshot()

    def _matching(self, identifier):
        if self._mission is None or identifier != self._mission["id"]:
            raise RuntimeError("Mission is unavailable or has been replaced")

    def start(self, identifier, owner, *, arrival_radius_m=2, timeout_s=300, mode_timeout_s=10):
        self._matching(identifier)
        radius = number(arrival_radius_m, 0.5, 50)
        timeout = number(timeout_s, 1, 86400)
        mode_timeout = number(mode_timeout_s, 1, 60)
        state = self.controller.snapshot()
        if self._mission["status"] != "uploaded":
            raise RuntimeError("Route upload must finish before starting a mission")
        if not state["connected"] or state["connection_generation"] != self._mission["connection_generation"]:
            raise RuntimeError("Upload the route again after a reconnect")
        # GPS and status checks are enforced by the controller before the write.
        result = self.controller.set_waypoint_mode()
        self._mission.update(owner=owner, arrival_radius_m=radius, timeout_s=timeout,
                             mode_timeout_s=mode_timeout, started_at=self._clock(),
                             start_command_id=result["id"], waypoints_reached=0)
        self._last_position_ns = max((m["received_ns"] for k, m in state["messages"].items() if k in ("GPGGA", "GNGGA")), default=None)
        self._last_status_ns = state["messages"].get("PSEAD", {}).get("received_ns")
        self._transition("starting")
        return self.snapshot()

    def cancel(self, identifier, reason="Cancelled by client", *, stop=True):
        self._matching(identifier)
        if self._mission["status"] in ("completed", "cancelled", "failed"):
            return self.snapshot()
        was_active = self.active
        if self._mission["status"] == "uploading":
            self._mission["upload_outcome"] = "incomplete"
        self._transition("cancelled", reason)
        if stop and was_active:
            self.controller.set_standby_mode()
        return self.snapshot()

    def owner_lost(self, owner, reason):
        if self.active and self._mission["owner"] == owner:
            self.cancel(self._mission["id"], reason, stop=False)
            return True
        return False

    def _fail(self, reason):
        was_active = self.active
        if self._mission["status"] == "uploading":
            self._mission["upload_outcome"] = "uncertain"
        self._transition("failed", reason)
        state = self.controller.snapshot()
        if was_active and state["connected"] and state["connection_generation"] == self._mission["connection_generation"]:
            try:
                self.controller.stop()
            except (RuntimeError, OSError) as exc:
                self._mission["stop_error"] = str(exc)

    def tick(self):
        if self._mission is None or self._mission["status"] in ("completed", "cancelled", "failed"):
            return
        state = self.controller.snapshot()
        if not state["connected"] or state["connection_generation"] != self._mission["connection_generation"]:
            self._fail("Connection changed; route must be uploaded again")
            return
        if self._mission["status"] == "uploaded":
            return
        try:
            if state["stop_latched"] or not state["status_fresh"] or state["recording_error"]:
                raise RuntimeError("Mission control status, stop interlock, or recording is unhealthy")
            now = self._clock()
            if self._mission["status"] == "uploading":
                if now < self._next_send:
                    return
                index = self._mission["frames_sent"]
                body = self._frames[index]
                # Standby is permitted even when motion is not. Configuration
                # writes use the same framing, serialization, and logging path.
                result = self.controller.set_standby_mode() if body == "PSEAC,L,0,0,0," else self.controller._send(body)
                self._mission["frames_sent"] += 1
                self.controller._record("mission_upload_frame", mission_id=self._mission["id"],
                                        index=index, command_id=result["id"])
                self._next_send = now + self.upload_interval
                if self._mission["frames_sent"] == len(self._frames):
                    self._mission["upload_outcome"] = "transmitted"
                    self._transition("uploaded")
                return
            elapsed = now - self._mission["started_at"]
            self._mission["elapsed_s"] = elapsed
            if elapsed >= self._mission["timeout_s"]:
                raise TimeoutError("Mission execution timed out")
            if not state["gps_ready"]:
                raise RuntimeError("Mission lost its fresh GPS fix")
            status = state["messages"].get("PSEAD", {})
            fresh_status = status.get("received_ns") != self._last_status_ns
            if self._mission["status"] == "starting":
                if fresh_status and state["values"].get("control_mode_code") == "W":
                    self._transition("running")
                elif elapsed >= self._mission["mode_timeout_s"]:
                    raise TimeoutError("Waypoint mode was not observed after the start request")
                else:
                    return
            elif fresh_status and state["values"].get("control_mode_code") != "W":
                raise RuntimeError("Boat left waypoint mode before mission completion")
            self._last_status_ns = status.get("received_ns")
            positions = [m for k, m in state["messages"].items() if k in ("GPGGA", "GNGGA") and not m["stale"]]
            position = max(positions, key=lambda m: m["received_ns"], default=None)
            if position is None or position["received_ns"] == self._last_position_ns:
                return
            self._last_position_ns = position["received_ns"]
            values = position["values"]
            current = Waypoint(values["latitude_deg"], values["longitude_deg"])
            index = self._mission["waypoints_reached"]
            distance = distance_m(current, self._route.waypoints[index])
            self._mission["distance_to_next_m"] = distance
            if distance <= self._mission["arrival_radius_m"]:
                self._mission["waypoints_reached"] += 1
                self.controller._record("mission_waypoint_estimate", mission_id=self._mission["id"], index=index,
                                        distance_m=distance, gps_received_ns=position["received_ns"])
                if self._mission["waypoints_reached"] == len(self._route.waypoints):
                    result = self.controller.set_standby_mode()
                    self._mission["stop_command_id"] = result["id"]
                    self._transition("completed", "All route points observed within GPS arrival radius; standby transmitted")
        except (ValueError, RuntimeError, OSError) as exc:
            self._fail(str(exc))
