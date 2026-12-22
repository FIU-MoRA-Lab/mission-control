"""Confirmed RC input calibration, separate from servo output limits."""
import math

PARAMETERS = ("PILOT_STEER_TYPE", "RCMAP_ROLL", "RCMAP_THROTTLE") + tuple(
    f"RC{channel}_{field}" for channel in (1, 3)
    for field in ("MIN", "TRIM", "MAX", "REVERSED"))
MAX_AGE_S = 15.0


def parameter(values, name, now):
    value, received = values.get(name, (None, 0))
    if (not isinstance(value, (int, float)) or not math.isfinite(value)
            or not 0 <= now - received < MAX_AGE_S):
        raise ValueError(f"Fresh input calibration required: {name}")
    return value


def steering_type(values, now):
    value = parameter(values, "PILOT_STEER_TYPE", now)
    # Type 3 uses separate steering and throttle. Rover handles reverse steering.
    if value not in (0, 1, 3):
        raise ValueError("Unsupported PILOT_STEER_TYPE")
    return value


def require_standard_mapping(values, now):
    if (parameter(values, "RCMAP_ROLL", now) != 1
            or parameter(values, "RCMAP_THROTTLE", now) != 3):
        raise ValueError("Joystick control requires RCMAP_ROLL=1 and RCMAP_THROTTLE=3")


def pwm(values, channel, value, now):
    low, trim, high, reversed_ = (parameter(values, f"RC{channel}_{field}", now)
                                  for field in ("MIN", "TRIM", "MAX", "REVERSED"))
    if not 800 <= low < trim < high <= 2200 or reversed_ not in (0, 1):
        raise ValueError(f"Invalid RC{channel} input calibration")
    axis = value / 1000 * (-1 if reversed_ else 1)
    return round(trim + axis * ((high - trim) if axis >= 0 else (trim - low)))
