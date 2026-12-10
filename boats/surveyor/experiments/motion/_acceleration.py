"""Distance-based triangular thrust profile using Surveyor heading control.

This never changes firmware route parameters in flight. The onboard heading
controller steers; the SDK updates its heading/thrust request under the existing
exclusive control lease and motion watchdog.
"""
import math
import time

from boats.bluerobotics.backend.control.planning import Waypoint as AreaWaypoint
from boats.bluerobotics.backend.mapping.constraints import OperatingArea, projection, xy
from boats.bluerobotics.backend.mapping.lake import LakeSafetyGeometry


TRACKING_LIMIT_M = 5.0


def _fresh(state, kinds):
    candidates = [m for kind, m in state.get("messages", {}).items()
                  if kind in kinds and not m.get("stale", True)]
    if not candidates:
        raise RuntimeError(f"Acceleration requires fresh {'/'.join(kinds)} telemetry")
    return max(candidates, key=lambda m: m["received_ns"])


def _angle(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 360:
        raise RuntimeError(f"Acceleration requires a valid {name}")
    return value % 360


def feedback(state, position_from_state):
    position = position_from_state(state)
    status = _fresh(state, ("PSEAD",))["values"]
    heading = _angle(_fresh(state, ("PSEAA",))["values"].get("heading_magnetic_deg"), "magnetic heading")
    course = _fresh(state, ("GPVTG", "GNVTG"))["values"]
    if course.get("gps_mode") == "N":
        raise RuntimeError("Acceleration requires valid GPS course telemetry")
    true = _angle(course.get("track_true_deg"), "true GPS course")
    magnetic = _angle(course.get("track_magnetic_deg"), "magnetic GPS course")
    # These are the true and magnetic representation of the same GPS course.
    # Their difference converts geographic guidance to onboard magnetic heading.
    offset = (magnetic - true + 180) % 360 - 180
    return position, heading, offset, status.get("control_mode_code")


def triangular_thrust(progress):
    p = max(0.0, min(1.0, progress))
    return 100 * (1 - abs(2 * p - 1))


def _point(position):
    return AreaWaypoint(position.latitude, position.longitude)


def run_acceleration(mc, control, end, recovery, timeout, arrival_radius_m, *, position_from_state):
    """Align without forward thrust, then run 0→100→0 from the actual launch fix.

    Endpoint arrival requests neutral, including if its tolerance ends the
    profile before the exact endpoint. Launch assist is never reapplied on the
    falling half. GPS/profile updates follow received fixes, not a time ramp.
    """
    deadline = time.monotonic() + timeout
    area = OperatingArea(LakeSafetyGeometry().lake_geojson())
    initial, _, _, _ = feedback(mc.state(), position_from_state)
    target, home = _point(end), _point(recovery)
    reference = _point(initial)
    initial_vector = xy(target, reference)
    if math.hypot(*initial_vector) <= 2 * arrival_radius_m:
        raise ValueError("Actual acceleration run must be longer than twice the arrival radius")
    for a, b in ((reference, target), (reference, home), (target, home)):
        issue = area.segment_issue(a, b)
        if issue:
            raise ValueError(f"Acceleration path leaves the safe lake corridor: {issue}")
    period = min(0.2, control.lease_s / 3)
    align_deadline = min(deadline, time.monotonic() + 20)
    alignment_started = time.monotonic()
    mode_seen = False
    alignment_sent = False
    alignment_status_ns = None
    aligning = True
    aligned_since = None
    furthest = 0.0
    launched = False
    try:
        # Heading mode can turn using differential thrust while forward input
        # remains zero. Require observed heading/mode before beginning the ramp.
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError("Acceleration experiment timed out")
            state = mc.state()
            current, heading, offset, mode = feedback(state, position_from_state)
            status_ns = _fresh(state, ("PSEAD",))["received_ns"]
            position = _point(current)
            vector = xy(target, position)
            for a, b in ((position, target), (position, home)):
                issue = area.segment_issue(a, b)
                if issue:
                    raise RuntimeError(f"Acceleration path leaves the safe lake corridor: {issue}")
            if alignment_sent:
                mode_seen = mode_seen or (mode == "C" and status_ns != alignment_status_ns)
                if mode_seen and mode != "C":
                    raise RuntimeError(f"Boat left acceleration heading mode (reported {mode})")
                if not mode_seen and now - alignment_started >= 10:
                    raise TimeoutError("Heading mode was not observed for acceleration")
            if aligning:
                if now >= align_deadline:
                    raise TimeoutError("Boat did not align for acceleration within 20 seconds")
                if math.dist(xy(position, reference), (0, 0)) > TRACKING_LIMIT_M:
                    raise RuntimeError("Boat drifted too far while aligning for acceleration")
                desired = (math.degrees(math.atan2(vector[0], vector[1])) + offset) % 360
                error = (desired - heading + 180) % 360 - 180
                if mode_seen and abs(error) <= 10:
                    aligned_since = now if aligned_since is None else aligned_since
                    if now - aligned_since >= 0.3:
                        reference = position
                        route_vector = xy(target, reference)
                        if math.hypot(*route_vector) <= 2 * arrival_radius_m:
                            raise RuntimeError("Insufficient route length after acceleration alignment")
                        print(f"Acceleration launch: {reference.lat:.7f}, {reference.lon:.7f}; "
                              f"midpoint: {(reference.lat + target.lat) / 2:.7f}, "
                              f"{(reference.lon + target.lon) / 2:.7f}", flush=True)
                        aligning = False
                        continue
                else:
                    aligned_since = None
                if not alignment_sent:
                    alignment_status_ns = status_ns
                control.set(thrust_pct=0, heading_deg=round(desired) % 360)
                alignment_sent = True
            else:
                p = xy(position, reference)
                progress, error_m = projection(p, (0, 0), route_vector)
                if error_m > TRACKING_LIMIT_M:
                    raise RuntimeError(f"Acceleration tracking error exceeded {TRACKING_LIMIT_M:g} m")
                if math.hypot(*vector) <= arrival_radius_m:
                    return
                furthest = max(furthest, progress)
                requested = triangular_thrust(furthest)
                if requested >= 5:
                    launched = True
                thrust = round(max(5, requested) if not launched else requested)
                length = math.hypot(*route_vector)
                lookahead = min(1.0, progress + 5 / length)
                aim = (route_vector[0] * lookahead - p[0], route_vector[1] * lookahead - p[1])
                desired = (math.degrees(math.atan2(aim[0], aim[1])) + offset) % 360
                control.set(thrust_pct=thrust, heading_deg=round(desired) % 360)
            time.sleep(min(period, max(0, deadline - time.monotonic())))
    finally:
        try:
            control.set(thrust_pct=0)
        finally:
            control.stop()
