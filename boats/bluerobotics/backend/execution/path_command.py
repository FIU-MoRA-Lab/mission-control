"""Validate and decode serialized path commands inside the backend.

These types are internal execution data, not SDK features or experiment recipes.
The wire format remains version 1; experiment helpers produce ordinary dicts.
"""
from dataclasses import asdict, dataclass
from boats.bluerobotics.backend.models import Waypoint, Leg, number


@dataclass(frozen=True)
class ThrottleRange:
    """Validated endpoint values for backend interpolation of a path command."""

    start: float
    end: float

    def __post_init__(self):
        object.__setattr__(self, "start", number(self.start, -1, 1, "starting demand"))
        object.__setattr__(self, "end", number(self.end, -1, 1, "ending demand"))

    def evaluate(self, fraction):
        """Return throttle at a route fraction, clamping fraction to [0, 1]."""
        return self.start + (self.end - self.start) * max(0, min(1, fraction))



@dataclass(frozen=True)
class PathSegment(Leg):
    """Geometry plus backend-validated input values received over the API."""
    throttle: ThrottleRange

    def __post_init__(self):
        super().__post_init__()
        if not isinstance(self.throttle, ThrottleRange):
            raise ValueError("A path segment needs throttle endpoint values")


@dataclass(frozen=True)
class PathCommand:
    """Continuous forward route of 1–256 Legs sharing consecutive endpoints.

    arrival_radius_m is the final endpoint tolerance (0.1–5 metres).
    launch_throttle is optional starting input assistance (0–1, default off).
    max_tracking_error_m limits permitted route deviation (0.1–20 metres).
    max_duration_s is the execution failure limit (1–86400 seconds).
    All leg throttle profiles must be nonnegative. Construction validates values;
    geographic clearance is checked separately by the backend.
    """
    legs: tuple[PathSegment, ...]
    arrival_radius_m: float = 1.0
    launch_throttle: float = 0.0
    max_tracking_error_m: float = 3.0
    max_duration_s: float = 600.0

    def __post_init__(self):
        object.__setattr__(self, "legs", tuple(self.legs))
        if not 1 <= len(self.legs) <= 256 or not all(isinstance(leg, PathSegment) for leg in self.legs):
            raise ValueError("A plan needs 1–256 legs")
        for before, after in zip(self.legs, self.legs[1:]):
            if before.end != after.start:
                raise ValueError("Consecutive legs must share an endpoint")
        number(self.arrival_radius_m, 0.1, 5, "arrival radius")
        number(self.launch_throttle, 0, 1, "launch throttle")
        number(self.max_tracking_error_m, 0.1, 20, "maximum tracking error")
        number(self.max_duration_s, 1, 86400, "maximum run duration")
        if any(min(leg.throttle.start, leg.throttle.end) < 0 for leg in self.legs):
            raise ValueError("Route profiles use forward throttle; use direct controls for reverse thrust")

    @property
    def waypoints(self):
        """Return the route's ordered tuple of endpoints, including its start."""
        return (self.legs[0].start,) + tuple(leg.end for leg in self.legs)

    def to_dict(self):
        """Return the versioned, JSON-serializable plan sent to the backend."""
        return {"version": 1, **asdict(self)}

    @classmethod
    def from_dict(cls, value):
        """Parse a serialized plan; reject unsupported versions or invalid values."""
        if value.get("version", 1) != 1:
            raise ValueError("Unsupported plan version")
        return cls(
            legs=tuple(PathSegment(Waypoint.from_dict(leg["start"]), Waypoint.from_dict(leg["end"]),
                           ThrottleRange(**leg["throttle"])) for leg in value["legs"]),
            **{key: value[key] for key in ("arrival_radius_m", "launch_throttle", "max_tracking_error_m", "max_duration_s") if key in value},
        )
