"""Timed input settings; no geographic coordinates or navigation."""

RAMP_UP_S = 10.0
RAMP_DOWN_S = 10.0
STRAIGHT_S = 10.0
TURN_S = 10.0
ZIGZAG_LEG_S = 10.0
SPIN_S = 10.0

# Normalized MANUAL_CONTROL inputs, not speed or angular-rate targets.
TURN_THROTTLE = 0.30
TURN_STEERING = (0.25, 0.50, 0.75)
ZIGZAG_THROTTLE = 0.30
ZIGZAG_STEERING = 0.25
SPIN_STEERING = 0.50


def total_seconds(mc, seconds, default):
    """Validate the whole maneuver before arming or acquiring controls."""
    import math
    total = default if seconds is None else seconds
    if isinstance(total, bool) or not isinstance(total, (int, float)) or not math.isfinite(total) or not 0 < total <= 3600:
        raise ValueError("Total seconds must be positive and at most 3600")
    if getattr(mc, "testing_without_gps", False) and total >= 60:
        raise ValueError("Total seconds must be less than 60 in no-GPS mode; allow time for control overhead")
    return total
