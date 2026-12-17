"""Path recipes for the motion experiments, expressed as plain command data.

The SDK submits these dictionaries. The backend validates every received value
and owns timing, route tracking, expiry and stopping. Neither imports this file.
"""
from dataclasses import asdict
from boats.bluerobotics.backend.sdk import Leg, Waypoint


def _segment(start, end, initial, final):
    return {**asdict(Leg(start, end)), "throttle": {"start": initial, "end": final}}


def acceleration_path(start, end):
    """Increase thrust to the midpoint, then decrease it to the endpoint."""
    midpoint = Waypoint((start.lat + end.lat) / 2, (start.lon + end.lon) / 2)
    return {"version": 1,
            "legs": [_segment(start, midpoint, 0, 1), _segment(midpoint, end, 1, 0)],
            "launch_throttle": .05, "arrival_radius_m": 1}


def straight_path(start, end, throttle):
    """Travel the segment at the requested constant normalized thrust."""
    return {"version": 1, "legs": [_segment(start, end, throttle, throttle)], "arrival_radius_m": 1}
