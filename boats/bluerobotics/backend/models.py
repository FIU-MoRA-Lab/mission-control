"""Shared mission geometry and input rules used by the SDK and backend.

Waypoint and Leg describe locations and connections only. Experiment sequences
and throttle recipes live under experiments; execution validates received commands.
"""
from dataclasses import dataclass
import math


def number(value, low, high, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be a finite number in [{low}, {high}]")
    return float(value)


@dataclass(frozen=True)
class Waypoint:
    """Geographic point in decimal degrees: latitude [-85, 85], longitude [-180, 180]."""
    lat: float
    lon: float

    def __post_init__(self):
        object.__setattr__(self, "lat", number(self.lat, -85, 85, "latitude"))
        object.__setattr__(self, "lon", number(self.lon, -180, 180, "longitude"))

    @classmethod
    def from_dict(cls, value):
        """Construct from a mapping with numeric lat and lon in decimal degrees."""
        return cls(value["lat"], value["lon"])


@dataclass(frozen=True)
class Leg:
    """A directed connection between two distinct geographic waypoints."""
    start: Waypoint
    end: Waypoint

    def __post_init__(self):
        if not isinstance(self.start, Waypoint) or not isinstance(self.end, Waypoint):
            raise ValueError("A leg needs two Waypoints")
        if self.start == self.end:
            raise ValueError("A leg must have different endpoints")
