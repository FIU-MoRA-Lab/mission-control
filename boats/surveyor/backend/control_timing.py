import math


DEFAULT_CONTROL_RATE_HZ = 20.0
DEFAULT_CONTROL_PERIOD_S = 1.0 / DEFAULT_CONTROL_RATE_HZ


def control_period(rate_hz):
    if (isinstance(rate_hz, bool) or not isinstance(rate_hz, (int, float))
            or not math.isfinite(rate_hz) or rate_hz <= 0):
        raise ValueError("Control rate must be finite and positive")
    period = 1.0 / rate_hz
    if not math.isfinite(period) or period <= 0:
        raise ValueError("Control rate must have a finite positive period")
    return period
