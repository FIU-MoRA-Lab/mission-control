"""Connect to the local Mission Control backend selected for this script."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from boats.bluerobotics.backend.models import Waypoint, number

__all__ = ["MissionControl", "Waypoint"]


class _Adapter:
    def __init__(self, native):
        self.native = native

    def __getattr__(self, name):
        # Existing scripts may still call controller-specific extensions.
        return getattr(self.native, name)


class MissionControl(_Adapter):
    """One script interface for Direct and ROS clients."""

    def __init__(self, native):
        super().__init__(native)
        self.routes = Routes(native.routes)

    def __enter__(self):
        self.native.__enter__()
        return self

    def __exit__(self, *exc):
        return self.native.__exit__(*exc)

    @staticmethod
    def connect(endpoint_file=None, *, boat=None, mode=None, ros_command=None,
                ros_endpoint=None, ros_namespace=None):
        """Open a client for the boat and transport selected by the launcher.

        With Direct, leave the boat window open so the script can reach its
        local backend. With ROS, the script connects to the onboard services
        over Zenoh. Use mode="live" for real motion on any boat. Simulation
        requires a simulated Heron or BlueBoat backend.

        For a standalone integration, endpoint_file selects a Direct connection.
        For ROS, supply ros_endpoint and ros_namespace or a local ros_command.
        """
        use_ros = (ros_command is not None or ros_endpoint is not None or ros_namespace is not None
                   or endpoint_file is None and bool(os.environ.get("MISSION_CONTROL_ZENOH_ENDPOINT")))
        if use_ros:
            boat = boat or os.environ.get("MISSION_CONTROL_BOAT")
            if endpoint_file is not None or boat not in (None, "heron", "blueboat", "surveyor") or mode not in (None, "simulation", "live"):
                raise ValueError("Invalid ROS boat, mode or endpoint file")
            from boats.bluerobotics.backend.sdk import MissionControl as MAVLink

            if ros_command is None:
                from backend.ros.client import ZenohClient

                transport = ZenohClient(ros_endpoint, ros_namespace).sdk_transport()
            else:
                if ros_endpoint is not None or ros_namespace is not None:
                    raise ValueError("Configure either ros_command or the ROS endpoint and namespace")
                if not isinstance(ros_command, (list, tuple)) or not ros_command or any(
                    not isinstance(arg, str) or not arg for arg in ros_command
                ):
                    raise ValueError("Pass ros_command as a nonempty list of arguments")
                from backend.ros.stdio import ProcessTransport

                transport = ProcessTransport(ros_command, timeout=20)
            try:
                state = transport.request("/sdk/state")
                actual = state.get("boat")
                if actual not in ("heron", "blueboat", "surveyor") or boat and actual != boat:
                    raise ValueError(f"Expected {boat or 'a supported boat'}, found {actual}")
                if actual == "surveyor":
                    from boats.surveyor.backend.sdk import MissionControl as Surveyor

                    if mode == "simulation" or state.get("api_version") != 1:
                        raise ValueError("Surveyor requires a live, compatible controller")
                    return MissionControl(Surveyor.from_ros(transport))
                if mode == "live" and state.get("demo"):
                    raise ValueError("This ROS backend runs simulation only")
                client = MAVLink(None, None, mode=mode or "simulation", transport=transport)
                client.testing_without_gps = bool(state.get("sdk", {}).get("testing_without_gps", False))
                return MissionControl(client)
            except BaseException:
                transport.close()
                raise

        selected = boat or os.environ.get("MISSION_CONTROL_BOAT")
        if selected not in {None, "surveyor", "heron", "blueboat"}:
            raise ValueError("Choose surveyor, heron, or blueboat")
        if (endpoint_file is None and selected is None and os.environ.get("SURVEYOR_ENDPOINT_FILE")
                and not os.environ.get("MISSION_CONTROL_ENDPOINT_FILE")):
            selected = "surveyor"
        if endpoint_file is not None:
            path = Path(endpoint_file)
        elif selected == "surveyor":
            from boats.surveyor.backend.sdk.discovery import endpoint_path as surveyor_path

            path = surveyor_path()
        elif "MISSION_CONTROL_ENDPOINT_FILE" in os.environ or selected is None:
            from boats.bluerobotics.paths import endpoint_path as mavlink_path

            path = mavlink_path()
        else:
            from backend.paths import data_directory

            path = data_directory() / "state" / selected / ".mission-control" / "connection.json"
        try:
            info = json.loads(path.read_text())
        except FileNotFoundError:
            raise RuntimeError("Start Mission Control first; no backend connection file exists") from None
        if not isinstance(info, dict):
            raise ValueError("Invalid backend connection file")
        described = info.get("boat")
        if described not in (None, "surveyor", "heron", "blueboat"):
            raise ValueError("Unsupported boat in connection file")
        if selected and described and selected != described:
            raise ValueError(f"Expected {selected} backend, found {described}")
        if (described or selected) == "surveyor":
            from boats.surveyor.backend.sdk import MissionControl as Surveyor

            if mode not in {None, "live"}:
                raise ValueError("Surveyor requires a connected controller and supports live mode only")
            if described != "surveyor" or info.get("api_version") != 1:
                raise ValueError("Connection file does not describe a supported Surveyor backend")
            return MissionControl(Surveyor(info.get("url"), info.get("token")))

        from boats.bluerobotics.backend.sdk import MissionControl as MAVLink

        url, token = info.get("url"), info.get("token")
        parts = urlsplit(url) if isinstance(url, str) else None
        if (parts is None or parts.scheme != "http" or parts.hostname != "127.0.0.1"
                or not parts.port or parts.username or parts.password or parts.query
                or parts.fragment or parts.path not in ("", "/")):
            raise ValueError("MAVLink API URL must be a loopback HTTP address with a port")
        if not isinstance(token, str) or not token:
            raise ValueError("A backend bearer token is required")
        return MissionControl(MAVLink._connect(url, token, mode="simulation" if mode is None else mode))

    def state(self, **options):
        """Read the latest state. Use lat and lon for position in decimal degrees."""
        return self.native.state(**options)

    def record(self, name, **options):
        """Record until the block exits. The handle provides id and directory."""
        return self.native.record(name, **options)

    @contextmanager
    def control(self, *args, kind="axes", **options):
        """Acquire exclusive control. Choose axes or thrusters and release on exit."""
        with self.native.control(*args, kind=kind, **options) as drive:
            yield Control(drive, kind)

    def stop(self):
        """Request a global software stop. Control requires a reset before resuming."""
        return self.native.stop()

    def close(self):
        """Release outstanding control and close the connection."""
        self.native.close()


class Routes(_Adapter):
    def get(self, *args, **options):
        """Read the map draft as a tuple of shared Waypoint objects."""
        return tuple(Waypoint(p.lat, p.lon) for p in self.native.get(*args, **options))

    def set(self, waypoints):
        """Replace the route draft without starting movement."""
        return self.native.set(waypoints)

    def move(self, index, point):
        """Replace one point in the draft using a zero-based index."""
        return self.native.move(index, point)


def _completed(response):
    # Preserve controller telemetry and mission identifiers for existing callers.
    result = dict(response) if isinstance(response, dict) else {}
    result.setdefault("motion_status", "completed")
    return result


class Control(_Adapter):
    """Motion commands available inside a MissionControl.control() block."""

    def __init__(self, native, kind):
        super().__init__(native)
        self.kind = kind

    def _inputs(self, throttle, steering, left, right, options):
        values = dict(throttle=throttle, steering=steering, left=left, right=right)
        inputs = {key: value for key, value in values.items() if value is not None}
        if not inputs and options:
            return options  # Legacy controller-specific commands.
        expected = {"left", "right"} if self.kind == "thrusters" else {"throttle", "steering"}
        if inputs.keys() != expected:
            raise ValueError(f"Expected {' and '.join(sorted(expected))} for {self.kind} control")
        for key, value in inputs.items():
            number(value, -1, 1, key)
        return {**inputs, **options}

    def set(self, *, throttle=None, steering=None, left=None, right=None, **options):
        """Send one pair of inputs from -1 to 1. Refresh it in your own loop."""
        return self.native.set(**self._inputs(throttle, steering, left, right, options))

    def hold(self, seconds, *, throttle=None, steering=None, left=None, right=None, **options):
        """Repeat an input for the given seconds and request neutral or standby."""
        target = self._inputs(throttle, steering, left, right, options)
        return _completed(self.native.hold(seconds, **target))

    def move(self, *, duration_s, speed_mps=None, heading_deg=None, **options):
        """Request metres per second and a compass heading for a timed interval.

        Supply all three arguments for portable motion. Optional arguments
        preserve native modes such as holding the starting heading.
        """
        if speed_mps is not None:
            options["speed_mps"] = speed_mps
        if heading_deg is not None:
            options["heading_deg"] = heading_deg
        return _completed(self.native.move(duration_s=duration_s, **options))

    def go_to(self, destination, *, arrival_radius_m=1, timeout_s=180, **options):
        """Visit one Waypoint. Wait for arrival within the given radius in metres."""
        return _completed(self.native.go_to(destination, arrival_radius_m=arrival_radius_m,
                                            timeout_s=timeout_s, **options))

    def follow_waypoints(self, waypoints, *, arrival_radius_m=1, timeout_s=180, **options):
        """Visit the points in order. The timeout in seconds covers the entire route."""
        return _completed(self.native.follow_waypoints(waypoints, arrival_radius_m=arrival_radius_m,
                                                       timeout_s=timeout_s, **options))

    def stop(self):
        """Request neutral or standby and retain ownership of this session."""
        return self.native.stop()

    def release(self):
        """Release control. Normally the enclosing with block does this for you."""
        return self.native.release()
