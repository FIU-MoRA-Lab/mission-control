"""Typed SeaRobotics commands from 205840 Rev E and the FIU reference.

No framing is accepted as input, preventing the old double-checksum upload bug.
Values outside the supported envelope are rejected rather than silently clipped.
"""
import math
from decimal import Decimal
from numbers import Real

# SeaRobotics 205840 Rev E, PSEAC field 5 (pp. 4-5).
# These identifiers are API names, never arbitrary text supplied to the boat.
POWER_DEVICES = {
    "thrusters": ("Thrusters", "THR"),
    # O&M p.34 confirms the switch, but neither supplied document maps it
    # to EXTERN, USER, or a numbered output. Do not guess a physical circuit.
    "exo2": ("EXO2", None),
    "adcp": ("ADCP / ADP", "ADCP"),
    "gps": ("GPS / GNSS", "GPS"),
    "camera": ("Camera", "CAMERA"),
    "lidar": ("Lidar", "LIDAR"),
    "depth": ("Depth sounder", "DEPTH"),
    "sonar": ("Side-scan sonar", "SONAR"),
    "dac": ("DAC computer", "DAC"),
}


def power_body(device, enabled, *, standby=False):
    if not isinstance(device, str) or device not in POWER_DEVICES:
        raise ValueError("Unknown Surveyor power device")
    if not isinstance(enabled, bool):
        raise ValueError("Power enabled must be a boolean")
    prefix = POWER_DEVICES[device][1]
    if prefix is None:
        raise ValueError("EXO2 power output mapping is not verified for this vessel")
    command = f"{prefix}_{'ON' if enabled else 'OFF'}"
    fields = ("L", "0", "0", "0", command) if standby else ("", "", "", "", command)
    return "PSEAC," + ",".join(fields)


def speed_body(speed_knots, degrees):
    # Vessel envelope: 213024 HYCAT O&M, specifications. Not a protocol limit.
    if (isinstance(speed_knots, bool) or not isinstance(speed_knots, Real)
            or not math.isfinite(speed_knots) or not 0 <= speed_knots <= 7.5):
        raise ValueError("speed_knots must be finite and between 0 and 7.5 (HYCAT envelope)")
    heading = integer(degrees, 0, 360, "degrees")
    speed = format(Decimal(str(speed_knots)), "f")
    return f"PSEAC,G,{heading},{speed},,"


def encode_sentence(body):
    if not isinstance(body, str) or not body or any(ord(c) < 32 or ord(c) > 126 or c in "$*" for c in body):
        raise ValueError("Expected one unframed ASCII NMEA body")
    checksum = 0
    for byte in body.encode("ascii"):
        checksum ^= byte
    return f"${body}*{checksum:02X}\r\n".encode("ascii")


def integer(value, low, high, name):
    if isinstance(value, bool) or not isinstance(value, Real) or not math.isfinite(value) or not low <= value <= high or int(value) != value:
        raise ValueError(f"{name} must be an integer between {low} and {high}")
    return int(value)


def thruster_body(thrust, thrust_diff):
    thrust = integer(thrust, -100, 100, "thrust")
    difference = integer(thrust_diff, -100, 100, "thrust_diff")
    return f"PSEAC,T,0,{thrust},{difference},"


def heading_body(thrust, degrees):
    thrust = integer(thrust, 0, 100, "thrust")
    heading = integer(degrees, 0, 360, "degrees")
    return f"PSEAC,C,{heading},{thrust},,"
