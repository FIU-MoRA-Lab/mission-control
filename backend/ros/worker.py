"""Run the boat's existing controller in its own Python interpreter."""

from contextlib import redirect_stdout
import os
from pathlib import Path
import sys
import time

from .boat_telemetry import bluerobotics, surveyor
from .stdio import serve


def serve_runtime(protocol, snapshot, command=None, *, archive=None):
    def dispatch(request):
        path, body = request["path"], request.get("body")
        if path == "/sdk/state" and body is None:
            state = snapshot()
            if archive is not None:
                state["mavlink_archive"] = archive.status()
            return state
        if path != "/command" or not isinstance(body, dict):
            raise ValueError("Unsupported SDK request")
        if archive is not None and body.get("action") == "mavlink_rotate":
            return archive.rotate()
        if command is None:
            raise ValueError("Motion is disabled on this boat. Check ENABLE_MOTION.")
        return command(body.get("action"), body)

    serve(dispatch, protocol)


def run_surveyor(protocol):
    from boats.surveyor.backend.bridge.runtime import SurveyorBackend
    from boats.surveyor.backend.controller import SurveyorController
    from boats.surveyor.backend.controller.missions import Waypoint
    from boats.surveyor.backend.navigation import navigation_state
    from boats.surveyor.backend.searobotics.commands import integer
    from boats.surveyor.backend.searobotics.network import SurveyorEndpoints

    endpoints = SurveyorEndpoints(
        host=os.environ.get("MISSION_CONTROL_SURVEYOR_HOST", SurveyorEndpoints.host),
        port=int(os.environ.get("MISSION_CONTROL_SURVEYOR_PORT", SurveyorEndpoints.port)),
        telemetry_ports=(("gps", int(os.environ.get("MISSION_CONTROL_SURVEYOR_GPS_PORT", "8200"))),),
    )
    recovery = None
    coordinates = os.environ.get("MISSION_CONTROL_SURVEYOR_RECOVERY")
    if coordinates:
        lat, lon = coordinates.split(",")
        recovery = Waypoint(float(lat), float(lon))
    thrust = integer(int(os.environ.get("MISSION_CONTROL_SURVEYOR_THRUST", "20")), 1, 100, "thrust")
    backend = SurveyorBackend(SurveyorController(endpoints, allow_commands=True), record=False)
    points = []

    def snapshot():
        state = navigation_state(backend.state())
        values = state["values"]
        return dict(state, demo=False, lat=values.get("latitude_deg"), lon=values.get("longitude_deg"),
                    alt=values.get("altitude_m"), waypoints=points, mission_throttle_pct=thrust,
                    recovery_point=recovery.to_dict() if recovery else None)

    def command(action, body):
        nonlocal recovery, thrust
        if action == "route_get":
            return {"waypoints": points}
        if action in {"route_set", "move_waypoint", "recovery_point", "mission_throttle"}:
            state = backend.state()
            if state["control"] or (state["mission"] or {}).get("status") in {"uploading", "starting", "running"}:
                raise RuntimeError("Release control before editing the route")
            if action == "recovery_point":
                recovery = Waypoint.from_dict(body)
            elif action == "mission_throttle":
                thrust = integer(body.get("percent"), 1, 100, "mission thrust")
            elif action == "route_set":
                raw = body.get("waypoints")
                if not isinstance(raw, list) or not 1 <= len(raw) <= 256:
                    raise ValueError("Choose 1–256 waypoints")
                points[:] = [dict(lat=p.lat, lon=p.lon) for p in map(Waypoint.from_dict, raw)]
            else:
                index = integer(body.get("index"), 0, len(points) - 1, "waypoint index")
                point = Waypoint.from_dict(body)
                points[index] = dict(lat=point.lat, lon=point.lon)
            return {"waypoints": points}
        if action not in {"acquire", "release", "renew", "stop", "reset_stop", "standby",
                          "thruster", "heading", "speed", "route_upload", "mission_start",
                          "mission_cancel", "station_keep", "waypoint", "erp", "hypack"}:
            raise ValueError("Unsupported Surveyor ROS command")
        return backend.command(action, body)

    try:
        backend.start()
        serve_runtime(protocol, snapshot, command)
    finally:
        backend.close()


def run_mavlink(protocol, boat, simulation, archive=None):
    from backend.fleet.recording import configure_app
    from backend.mapping.tiles import RasterTiles
    from boats.bluerobotics.backend.application.runtime import ApplicationRuntime
    from boats.bluerobotics.backend.vehicle.vehicle import Vehicle
    from boats.bluerobotics.paths import ASSETS, data_directory

    configure_app(boat, disabled=True)
    tiles = RasterTiles(ASSETS / "fiu-basemap", Path(data_directory()) / "tile-cache")
    endpoint = os.environ.get("MISSION_CONTROL_MAVLINK_INPUT", "udpin:0.0.0.0:14550")
    vehicle = Vehicle("udpin:127.0.0.1:14550" if simulation else endpoint)
    runtime = ApplicationRuntime(vehicle, tiles, inputs=False)
    runtime.execution_mode = "simulation" if simulation else "live"

    def snapshot():
        state = runtime.state(refresh_ui=False)
        if not simulation and (not state["connected"] or state["fix"] < 2
                               or time.monotonic() - vehicle._last_position_at > 3):
            state.update(lat=None, lon=None)
        return dict(state, boat=boat, demo=simulation, commands_enabled=True)

    from .mavlink import MavlinkSession
    if archive is not None:
        vehicle.recorder.subscribe_live(archive.capture)
    session = MavlinkSession(runtime)

    try:
        vehicle.recorder.open(defer_files=True)
        if simulation:
            runtime.start_simulation()
        else:
            runtime.start(locate_desktop=False)
        serve_runtime(protocol, snapshot, session.command, archive=archive)
    finally:
        runtime.close()


def main():
    protocol = sys.stdout
    with redirect_stdout(sys.stderr):
        source = os.environ.get("MISSION_CONTROL_ROS_SOURCE", "simulation")
        enabled = os.environ.get("MISSION_CONTROL_ENABLE_MOTION") == "1"
        if source == "surveyor":
            if enabled:
                run_surveyor(protocol)
            else:
                with surveyor() as snapshot:
                    serve_runtime(protocol, snapshot)
            return
        from boats.bluerobotics.profile import current_profile

        boat = current_profile().name
        from contextlib import ExitStack
        from .archive import Archive
        with ExitStack() as stack:
            archive = None
            if source == "mavlink" and boat == "blueboat":
                root = Path(os.environ.get("MISSION_CONTROL_DATA_DIR", "/data"))
                archive = stack.enter_context(Archive(root / "mavlink"))
            if source == "mavlink" and not enabled:
                with bluerobotics(boat, archive=archive) as snapshot:
                    serve_runtime(protocol, snapshot, archive=archive)
            elif source in {"mavlink", "simulation"}:
                run_mavlink(protocol, boat, source == "simulation", archive=archive)
            else:
                raise ValueError(f"Unsupported ROS telemetry source: {source}")


if __name__ == "__main__":
    main()
