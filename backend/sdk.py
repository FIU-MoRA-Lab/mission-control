"""Connect to the local Mission Control backend selected for this script."""

import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from boats.bluerobotics.backend.models import Waypoint

__all__ = ["MissionControl", "Waypoint"]


class MissionControl:
    @staticmethod
    def connect(endpoint_file=None, *, boat=None, mode=None):
        """Discover a backend and return its connected client.

        The desktop terminal selects its own boat. Outside the terminal the
        default is the selected MAVLink profile (Heron by default).
        """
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
            return Surveyor(info.get("url"), info.get("token"))

        from boats.bluerobotics.backend.sdk import MissionControl as MAVLink

        url, token = info.get("url"), info.get("token")
        parts = urlsplit(url) if isinstance(url, str) else None
        if (parts is None or parts.scheme != "http" or parts.hostname != "127.0.0.1"
                or not parts.port or parts.username or parts.password or parts.query
                or parts.fragment or parts.path not in ("", "/")):
            raise ValueError("MAVLink API URL must be a loopback HTTP address with a port")
        if not isinstance(token, str) or not token:
            raise ValueError("A backend bearer token is required")
        return MAVLink._connect(url, token, mode="simulation" if mode is None else mode)
