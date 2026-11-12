"""Validate NMEA checksums and decode the fields documented by the old controller.

Unknown sentence types retain their raw fields. Missing numeric values remain
None rather than becoming plausible zeros. GPS no-fix clears the position.
"""
from dataclasses import dataclass
import math


CONTROL_MODES = {
    "L": "Standby", "T": "Thruster", "C": "Heading", "G": "Speed",
    "R": "Station Keep", "N": "River Nav", "W": "Waypoint", "I": "Autopilot",
    "3": "Compass Cal", "H": "Go To ERP", "D": "Depth",
    "S": "Gravity Vector Direction", "F": "File Download", "!": "Boot Loader",
}
ATTITUDE_FIELDS = (
    "pitch_deg", "roll_deg", "heading_magnetic_deg", "heave",
    "electronics_temperature_c", "acceleration_forward_g",
    "acceleration_starboard_g", "acceleration_down_g", "yaw_rate_deg_s",
)


@dataclass(frozen=True)
class TelemetryMessage:
    sentence_type: str
    fields: tuple[str, ...]
    values: dict
    raw: str


def _number(value):
    if not value:
        return None
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite telemetry value")
    return number


def _coordinate(value, hemisphere, *, latitude):
    if not value:
        raise ValueError("GPS fix is missing a coordinate")
    number = _number(value)
    degrees = int(number // 100)
    minutes = number - degrees * 100
    limit = 90 if latitude else 180
    if number < 0 or minutes >= 60 or degrees > limit or (degrees == limit and minutes):
        raise ValueError("Invalid NMEA coordinate")
    if hemisphere not in (("N", "S") if latitude else ("E", "W")):
        raise ValueError("Invalid coordinate hemisphere")
    return (degrees + minutes / 60) * (-1 if hemisphere in ("S", "W") else 1)


def decode_sentence(sentence):
    raw = sentence.rstrip("\r\n")
    if not raw.startswith("$") or raw.count("*") != 1:
        raise ValueError("Expected a checksummed NMEA sentence")
    body, checksum = raw[1:].split("*")
    if len(checksum) != 2 or any(c not in "0123456789abcdefABCDEF" for c in checksum):
        raise ValueError("Invalid NMEA checksum format")
    calculated = 0
    for byte in body.encode("ascii"):
        calculated ^= byte
    if calculated != int(checksum, 16):
        raise ValueError("NMEA checksum mismatch")
    kind, *fields = body.split(",")
    values = {}
    if kind == "PSEAA":
        if len(fields) < len(ATTITUDE_FIELDS):
            raise ValueError("Incomplete PSEAA attitude sentence")
        values = dict(zip(ATTITUDE_FIELDS, map(_number, fields[:9])))
    elif kind == "PSEAD":
        if len(fields) < 4:
            raise ValueError("Incomplete PSEAD status sentence")
        values = dict(zip(
            ("command_heading_magnetic_deg", "thrust_pct", "thrust_difference_pct"),
            map(_number, fields[1:4]),
        ))
        values.update(control_mode_code=fields[0], control_mode=CONTROL_MODES.get(fields[0], "Unknown"))
        values["command_speed_knots"] = values["thrust_pct"] if fields[0] == "G" else None
        if fields[0] == "G":
            values["thrust_pct"] = None
        values["reported_command_string"] = fields[4] if len(fields) > 4 else None
        # HYPACK Common Drivers, SeaRobotics PSEAD table: fields 7/8
        # identify this recipient and the operator currently in control.
        # Operator 3 is the backup communications link to Primary (1).
        values.update(link_operator_id=None, controlling_operator_id=None, link_has_control=None)
        if len(fields) >= 8:
            recipient = int(fields[6]) if fields[6] in {"1", "2", "3", "4", "6"} else None
            owner = int(fields[7]) if fields[7] in {"1", "2", "3", "5", "6"} else None
            values.update(link_operator_id=recipient, controlling_operator_id=owner,
                          link_has_control=None if recipient is None or owner is None else
                          (1 if recipient==3 else recipient)==(1 if owner==3 else owner))
    elif kind in ("PSEAF", "PSEAG"):
        # Preserve manufacturer fault codes without inventing their meanings.
        name="low_level_fault_codes" if kind=="PSEAF" else "supervisory_fault_codes"
        values={name:fields[0] if fields else ""}
        if kind=="PSEAF": values["low_level_fault_version"]=fields[1] if len(fields)>1 else None
    elif kind in ("GPGGA", "GNGGA"):
        if len(fields) < 6:
            raise ValueError("Incomplete GGA position sentence")
        quality = int(fields[5] or "0")
        if not 0 <= quality <= 8:
            raise ValueError("Invalid GPS fix quality")
        values = {"gps_fix_quality": quality, "latitude_deg": None, "longitude_deg": None}
        if quality:
            values.update(
                latitude_deg=_coordinate(fields[1], fields[2], latitude=True),
                longitude_deg=_coordinate(fields[3], fields[4], latitude=False),
            )
    return TelemetryMessage(kind, tuple(fields), values, raw)
