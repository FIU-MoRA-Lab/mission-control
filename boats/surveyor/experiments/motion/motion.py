"""GPS waypoint Surveyor experiments, plus a timed in-place spin case."""
import argparse
import json
import math
from pathlib import Path
import time

from boats.surveyor.backend.controller.missions import Route, Waypoint
from boats.surveyor.backend.sdk import MissionControl
from boats.heron.backend.mapping.constraints import OperatingArea
from boats.heron.backend.mapping.lake import LakeSafetyGeometry
from boats.heron.backend.control.planning import Waypoint as AreaWaypoint

DEFAULT_ROUTE = Path(__file__).with_name("corridor.json")
DEFAULT_ZIGZAG = Path(__file__).with_name("zigzag.json")
DEFAULT_LOOP = Path(__file__).with_name("loop.json")
DEFAULT_SPIN = Path(__file__).with_name("spin.json")
# Default tolerance; the operator can explicitly configure a larger arrival
# area without changing the drift limit or assuming mode R proves arrival.
ARRIVAL_RADIUS_M = 3

CASES = {
    "acceleration": "One straight run: thrust rises to 100% at midpoint, then falls toward zero",
    "thrust-ramp": "Repeat the full GPS route at 25/50/75/100%, returning to waypoint 1 each time",
    "straight-25": "Follow the supplied GPS route at 25% route thrust",
    "straight-50": "Follow the supplied GPS route at 50% route thrust",
    "straight-75": "Follow the supplied GPS route at 75% route thrust",
    "straight-100": "Follow the supplied GPS route at 100% route thrust",
    "gps-zigzag": "Follow alternating GPS waypoints (default: eight turns); choose thrust with --thrust-pct",
    "gps-loop": "Follow the supplied closed-loop GPS waypoints",
    "spin": "Spin at the northern GPS waypoint with a monitored drift radius",
}


def _point(raw):
    if not isinstance(raw, dict):
        raise ValueError("Each GPS point must be an object")
    return Waypoint(raw.get("latitude", raw.get("lat")),
                    raw.get("longitude", raw.get("lon")))


def load_route(path):
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError("Route file must contain a JSON object")
    points = data.get("waypoints")
    if not isinstance(points, list) or not points:
        raise ValueError("Route file must contain one or more GPS waypoints")
    waypoints = tuple(_point(point) for point in points)
    throttle = data.get("throttle_pct", 20)
    # Experiments always recover to their start, even if an imported route
    # specifies a different ERP. General SDK route loading is unaffected.
    return waypoints, waypoints[0], throttle


def _route(points, recovery, throttle):
    return Route(waypoints=tuple(points), recovery_point=recovery, throttle_pct=throttle)


def _distance_m(lat1, lon1, point):
    radius = 6_371_008.8
    phi1, phi2 = math.radians(lat1), math.radians(point.latitude)
    dphi = phi2 - phi1
    dlambda = math.radians(point.longitude - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(min(1, a)))


def _gps_position(mc):
    return _gps_position_from_state(mc.state())


def _gps_position_from_state(state):
    positions = [message for kind, message in state.get("messages", {}).items()
                 if kind in ("GPGGA", "GNGGA") and not message.get("stale", True)]
    if not state.get("gps_ready") or not positions:
        raise RuntimeError("A fresh GPS fix is required for GPS experiments")
    # Match MissionSession's arrival source. The merged state can instead
    # contain a differently timed/rounded VCGLL vessel-center position.
    values = max(positions, key=lambda message: message["received_ns"])["values"]
    lat, lon = values.get("latitude_deg"), values.get("longitude_deg")
    if lat is None or lon is None:
        raise RuntimeError("A fresh GPS fix is required for GPS experiments")
    return Waypoint(lat, lon)


def _require_at_start(mc, start, arrival_radius_m=ARRIVAL_RADIUS_M):
    position = _gps_position(mc)
    distance = _distance_m(position.latitude, position.longitude, start)
    if distance > arrival_radius_m:
        raise RuntimeError(f"Boat is {distance:.1f} m from the route start; arrival requires within {arrival_radius_m:g} m")


def _run_route(mc, control, route, start, timeout, arrival_radius_m=ARRIVAL_RADIUS_M):
    _require_at_start(mc, start, arrival_radius_m)
    mission = control.upload_route(route)
    mission.wait_until_uploaded(timeout=120)
    mission.start(arrival_radius_m=arrival_radius_m, timeout_s=timeout)
    return mission.wait_until_finished(timeout=timeout)


def _pause_neutral(control, check=None):
    """Wait five seconds in standby while keeping the control lease alive."""
    control.set_standby_mode()
    deadline = time.monotonic() + 5
    while True:
        if check is not None:
            check()
        control.renew()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.2, control.lease_s / 3, remaining))


def _run_and_recover(mc, control, waypoints, recovery, throttle, return_throttle, timeout, arrival_radius_m=ARRIVAL_RADIUS_M):
    _navigate_to_waypoint(mc, control, waypoints[0], return_throttle, timeout, skip_if_arrived=True, arrival_radius_m=arrival_radius_m)
    print("Waiting 5 seconds at waypoint 1 with thrust neutral", flush=True)
    _pause_neutral(control)
    _reposition_after_pause(mc, control, waypoints[0], return_throttle, timeout, arrival_radius_m)
    print(f"Running route at {throttle}% thrust", flush=True)
    _run_route(mc, control, _route(waypoints, recovery, throttle), waypoints[0], timeout, arrival_radius_m)
    print("Arrived: waiting 5 seconds with thrust neutral before returning", flush=True)
    _pause_neutral(control)
    print(f"Returning to waypoint 1 at {return_throttle}% thrust", flush=True)
    _navigate_to_waypoint(mc, control, recovery, return_throttle, timeout, arrival_radius_m=arrival_radius_m)
    print("Recovered at waypoint 1", flush=True)


def _validate_route(waypoints, recovery):
    geometry = LakeSafetyGeometry()
    area = OperatingArea(geometry.lake_geojson())
    path = [AreaWaypoint(point.latitude, point.longitude) for point in waypoints]
    safe_recovery = AreaWaypoint(recovery.latitude, recovery.longitude)
    for start, end in zip(path, path[1:]):
        issue = area.segment_issue(start, end)
        if issue:
            raise ValueError(f"GPS route leaves the safe lake corridor: {issue}")
    for endpoint in path:
        issue = area.segment_issue(endpoint, safe_recovery)
        if issue:
            raise ValueError(f"Recovery path leaves the safe lake corridor: {issue}")


def _validate_spin(seconds, thrust_diff):
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or not 0 < seconds <= 3600:
        raise ValueError("Spin duration must be positive and at most 3600 seconds")
    if isinstance(thrust_diff, bool) or not isinstance(thrust_diff, int) or not -100 <= thrust_diff <= 100:
        raise ValueError("Spin thrust differential must be an integer from -100 to 100 percent")


def _spin(mc, control, center, radius, seconds, thrust_diff=50):
    _validate_spin(seconds, thrust_diff)
    deadline = time.monotonic() + seconds
    try:
        while time.monotonic() < deadline:
            _check_spin_position(mc, center, radius)
            control.set_thruster_mode(0, thrust_diff)
            time.sleep(min(0.2, max(0, deadline - time.monotonic())))
    finally:
        try:
            control.set_thruster_mode(0, 0)
        finally:
            control.set_standby_mode()


def _check_spin_position(mc, center, radius):
    position = _gps_position(mc)
    distance = _distance_m(position.latitude, position.longitude, center)
    if distance > radius:
        raise RuntimeError(f"Spin drift limit exceeded: {distance:.1f} m from waypoint (limit {radius:g} m)")


def _validate_spin_area(center, radius, arrival_radius_m=ARRIVAL_RADIUS_M):
    if isinstance(radius, bool) or not isinstance(radius, (int, float)) or not math.isfinite(radius) or radius <= arrival_radius_m:
        raise ValueError(f"Spin radius must be finite and greater than the {arrival_radius_m:g} m arrival tolerance")
    geometry = LakeSafetyGeometry().lake_geojson()
    # Increasing clearance by the radius checks the entire disk continuously
    # against source shoreline edges and circular fountain exclusions.
    geometry["padding_m"] += radius
    area = OperatingArea(geometry)
    point = AreaWaypoint(center.latitude, center.longitude)
    issue = area.segment_issue(point, point)
    if issue:
        raise ValueError(f"Spin drift area leaves the safe lake corridor: {issue}")


def _navigate_to_waypoint(mc, control, center, throttle, timeout, *, skip_if_arrived=False, arrival_radius_m=ARRIVAL_RADIUS_M):
    current = _gps_position(mc)
    _validate_route((current, center), center)
    if skip_if_arrived and _distance_m(current.latitude, current.longitude, center) <= arrival_radius_m:
        return
    print(f"Navigating to waypoint {center.latitude}, {center.longitude} at {throttle}% thrust", flush=True)
    _run_route(mc, control, _route((center,), center, throttle), current, timeout, arrival_radius_m)
    _require_at_start(mc, center, arrival_radius_m)


def _reposition_after_pause(mc, control, center, throttle, timeout, arrival_radius_m, *, drift_limit_m=None):
    current = _gps_position(mc)
    distance = _distance_m(current.latitude, current.longitude, center)
    if drift_limit_m is not None and distance > drift_limit_m:
        raise RuntimeError(f"Spin drift limit exceeded: {distance:.1f} m from waypoint (limit {drift_limit_m:g} m)")
    if distance > arrival_radius_m:
        print(f"Drifted {distance:.1f} m during pause; repositioning before the maneuver", flush=True)
        # One transfer, using the normal GPS arrival and geometry checks. Do
        # not loop neutral pauses/retries or widen the requested arrival radius.
        _navigate_to_waypoint(mc, control, center, throttle, timeout, arrival_radius_m=arrival_radius_m)


def _run_spin(mc, control, center, throttle, timeout, seconds, thrust_diff, radius, arrival_radius_m=ARRIVAL_RADIUS_M):
    print(f"Navigating to spin waypoint {center.latitude}, {center.longitude}", flush=True)
    _navigate_to_waypoint(mc, control, center, throttle, timeout, arrival_radius_m=arrival_radius_m)
    check = lambda: _check_spin_position(mc, center, radius)
    print("Waiting 5 seconds with thrust neutral before spinning", flush=True)
    _pause_neutral(control, check=check)
    _reposition_after_pause(mc, control, center, throttle, timeout, arrival_radius_m, drift_limit_m=radius)
    _require_at_start(mc, center, arrival_radius_m)
    print(f"Spinning at {thrust_diff}% differential; drift limit {radius:g} m", flush=True)
    _spin(mc, control, center, radius, seconds, thrust_diff)
    print("Waiting 5 seconds with thrust neutral before returning", flush=True)
    _pause_neutral(control, check=check)
    _navigate_to_waypoint(mc, control, center, throttle, timeout, arrival_radius_m=arrival_radius_m)
    print("Recovered at spin waypoint", flush=True)


def _run_acceleration_and_recover(mc, control, waypoints, recovery, return_throttle, timeout, arrival_radius_m):
    from boats.surveyor.experiments.motion._acceleration import run_acceleration
    _navigate_to_waypoint(mc, control, waypoints[0], return_throttle, timeout,
                          skip_if_arrived=True, arrival_radius_m=arrival_radius_m)
    print("Waiting 5 seconds at waypoint 1 with thrust neutral", flush=True)
    _pause_neutral(control)
    _reposition_after_pause(mc, control, waypoints[0], return_throttle, timeout, arrival_radius_m)
    print("Running acceleration: 0 to 100% at midpoint, then down toward zero", flush=True)
    run_acceleration(mc, control, waypoints[-1], recovery, timeout, arrival_radius_m,
                     position_from_state=_gps_position_from_state)
    print("Arrived: waiting 5 seconds with thrust neutral before returning", flush=True)
    _pause_neutral(control)
    _navigate_to_waypoint(mc, control, recovery, return_throttle, timeout, arrival_radius_m=arrival_radius_m)
    print("Recovered at waypoint 1", flush=True)


def run(name, route_file=None, timeout=600, seconds=10, thrust_diff=50, spin_radius_m=5, arrival_radius_m=ARRIVAL_RADIUS_M, thrust_pct=None):
    if name not in CASES:
        raise ValueError(f"Unknown experiment: {name}")
    if thrust_pct is not None and name not in {"gps-zigzag", "gps-loop"}:
        raise ValueError("--thrust-pct is supported by gps-zigzag and gps-loop; straight cases have named thrust levels and spin uses --thrust-diff")
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0):
        raise ValueError("Maximum runtime must be positive")
    if (isinstance(arrival_radius_m, bool) or not isinstance(arrival_radius_m, (int, float))
            or not math.isfinite(arrival_radius_m) or not 0.5 <= arrival_radius_m <= 50):
        raise ValueError("Arrival radius must be finite and between 0.5 and 50 m")
    if name == "spin":
        _validate_spin(seconds, thrust_diff)
        waypoints, recovery, configured_throttle = load_route(route_file or DEFAULT_SPIN)
        _route((recovery,), recovery, configured_throttle)
        _validate_spin_area(recovery, spin_radius_m, arrival_radius_m)
    else:
        default_route = {
            "gps-zigzag": DEFAULT_ZIGZAG,
            "gps-loop": DEFAULT_LOOP,
        }.get(name, DEFAULT_ROUTE)
        waypoints, recovery, configured_throttle = load_route(route_file or default_route)
        # Validate outbound and return mission settings before taking control.
        _route(waypoints, recovery, configured_throttle)
        if thrust_pct is not None:
            _route(waypoints, recovery, thrust_pct)
        _validate_route(waypoints, recovery)
        if name == "thrust-ramp" and len(waypoints) < 2:
            raise ValueError("A thrust ramp needs at least two ordered waypoints")
        if name == "acceleration":
            if len(waypoints) != 2:
                raise ValueError("Acceleration requires exactly two ordered waypoints: start and end")
            if _distance_m(waypoints[0].latitude, waypoints[0].longitude, waypoints[1]) <= 2 * arrival_radius_m:
                raise ValueError("Acceleration route must be longer than twice the arrival radius")
    if name == "gps-loop" and len(waypoints) < 3:
        raise ValueError("A GPS loop needs at least three ordered waypoints")
    if name == "gps-loop" and (
        abs(waypoints[0].latitude - waypoints[-1].latitude) > 0.00001
        or abs(waypoints[0].longitude - waypoints[-1].longitude) > 0.00001
    ):
        raise ValueError("A GPS loop must end within about one meter of its first waypoint")
    if name == "gps-zigzag" and len(waypoints) < 3:
        raise ValueError("A GPS zigzag needs at least three ordered waypoints")

    with MissionControl() as mc:
        state = mc.state()
        if not state.get("commands_enabled"):
            raise RuntimeError("Surveyor backend is read-only; restart it with commands enabled")
        if not state.get("gps_ready"):
            raise RuntimeError("A fresh GPS fix is required before starting a GPS experiment")
        if name == "acceleration":
            from boats.surveyor.experiments.motion._acceleration import feedback
            feedback(state, _gps_position_from_state)
        with (mc.recording_batch(name) as batch,
              mc.control(label=f"GPS experiment: {name}") as control):
            print(f"Recording experiment batch: {batch['directory']}", flush=True)
            print(f"GPS arrival tolerance: {arrival_radius_m:g} m", flush=True)
            if name == "spin":
                _run_spin(mc, control, recovery, configured_throttle, timeout, seconds, thrust_diff, spin_radius_m, arrival_radius_m)
            elif name == "acceleration":
                _run_acceleration_and_recover(mc, control, waypoints, recovery, configured_throttle, timeout, arrival_radius_m)
            elif name == "thrust-ramp":
                for level in (25, 50, 75, 100):
                    _run_and_recover(mc, control, waypoints, recovery, level, configured_throttle, timeout, arrival_radius_m)
            else:
                throttle = {
                    "straight-25": 25, "straight-50": 50,
                    "straight-75": 75, "straight-100": 100,
                }.get(name, configured_throttle if thrust_pct is None else thrust_pct)
                _run_and_recover(mc, control, waypoints, recovery, throttle, configured_throttle, timeout, arrival_radius_m)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("experiment", nargs="?", choices=CASES)
    parser.add_argument("--route", type=Path,
                        help="Override the experiment's default GPS route file")
    parser.add_argument("--max-seconds", type=float, default=600,
                        help="Failure timeout per waypoint mission; GPS arrival ends a run")
    parser.add_argument("--seconds", type=float, default=10,
                        help="Spin duration; used only by the timed spin experiment")
    parser.add_argument("--thrust-diff", type=int, default=50,
                        help="Spin differential thrust percentage, -100 to 100 (default 50); forward thrust stays zero")
    parser.add_argument("--thrust-pct", type=int,
                        help="Outbound gps-zigzag/gps-loop thrust, 1 to 100 percent; approach and recovery keep the route file's thrust")
    parser.add_argument("--spin-radius-m", type=float, default=5,
                        help="Stop spin if GPS distance from waypoint 1 exceeds this radius (default 5 m)")
    parser.add_argument("--arrival-radius-m", type=float, default=ARRIVAL_RADIUS_M,
                        help="GPS arrival tolerance for approach, route and recovery (default 3 m); spin radius must be larger")
    parser.add_argument("--list", action="store_true", help="List available experiments")
    args = parser.parse_args()
    if args.list:
        for name, description in CASES.items():
            print(f"{name:14} {description}")
        return
    if args.experiment is None:
        parser.error("choose an experiment or use --list")
    run(args.experiment, args.route, args.max_seconds, args.seconds, args.thrust_diff, args.spin_radius_m, args.arrival_radius_m, args.thrust_pct)


if __name__ == "__main__":
    main()
