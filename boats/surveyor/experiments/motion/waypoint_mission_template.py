"""Template for uploading and running a live Surveyor waypoint mission.

Start Mission Control with ``uv run mission-control --boat surveyor`` first.
The mission is mirrored into that workspace so the map shows its route preview.
"""
from boats.surveyor.backend.controller.missions import Route, Waypoint
from boats.surveyor.backend.sdk import MissionControl


ROUTE = Route(
    waypoints=(
        Waypoint(25.7581000, -80.3736500),
        Waypoint(25.7582500, -80.3733500),
        Waypoint(25.7584500, -80.3736500),
    ),
    # Required recovery location; this is shown on the map as R.
    recovery_point=Waypoint(25.7581000, -80.3736500),
    # Surveyor route missions use firmware throttle percentage, not m/s.
    throttle_pct=20,
)


def main():
    with MissionControl() as mc:
        state = mc.state()
        if not state.get("commands_enabled"):
            raise RuntimeError("Surveyor backend is read-only; enable commands before running")

        # Acquiring control is exclusive. Context exit releases it and requests
        # standby. The app's map will display this route after upload.
        with mc.control(label="SDK waypoint mission") as control:
            mission = control.upload_route(ROUTE)
            print(f"Uploading mission {mission.id}")
            print(mission.wait_until_uploaded(timeout=120))

            # Upload creates the map preview; start is the step that requests
            # waypoint mode and begins vehicle motion.
            print("Mission route is visible in the Surveyor map preview.")
            mission.start(arrival_radius_m=2, timeout_s=900)
            print(mission.wait_until_finished(timeout=900))


if __name__ == "__main__":
    main()
