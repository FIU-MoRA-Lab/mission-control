"""Shared coordinates and settings only; no control commands or movement helpers."""
import json
from boats.bluerobotics.profile import current_profile
from boats.bluerobotics.backend.sdk import Waypoint

CONFIG = json.loads((current_profile().config_directory / "experiments" / "corridor.json").read_text())
HOME = START = Waypoint(**CONFIG["start"])
END = Waypoint(**CONFIG["end"])
START_HEADING_DEG = CONFIG["heading_deg"]
TRANSIT_SPEED_MPS = CONFIG["speed_mps"]
