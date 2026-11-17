"""Validate NMEA checksums and decode Surveyor telemetry into named values.

Every received field is projected into an RRD-friendly, typed value. Documented
fields get semantic names; undocumented vendor fields keep their position and
are explicitly labelled as such. Missing values remain ``None``.
"""
from dataclasses import dataclass
import math


CONTROL_MODES = {
    "L": "Standby", "T": "Thruster", "C": "Heading", "G": "Speed",
    "R": "Station Keep", "N": "River Nav", "W": "Waypoint", "I": "Autopilot",
    "3": "Compass Cal", "H": "Go To ERP", "D": "Depth",
    "S": "Gravity Vector Direction", "F": "File Download", "!": "Boot Loader",
}
PSEAC_CONTROL_MODES = {
    "L": "Standby", "R": "Station Keep", "I": "Hypack", "H": "Go To ERP",
}
TRANSMISSION_POSITIONS = {
    "T": "Undetermined", "F": "Forward", "R": "Reverse", "N": "Neutral",
}
ATTITUDE_FIELDS = (
    "pitch_deg", "roll_deg", "heading_magnetic_deg", "heave",
    "electronics_temperature_c", "acceleration_forward_g",
    "acceleration_starboard_g", "acceleration_down_g", "yaw_rate_deg_s",
)

# Names, units, meanings, and stable RRD value types for every named field
# produced by decode_sentence(). Unknown sentences expose position-labeled fields.
FIELD_SPECS = {
    "PSEAA": {
        "pitch_deg": ("Pitch angle", "°", "number"),
        "roll_deg": ("Roll angle", "°", "number"),
        "heading_magnetic_deg": ("Magnetic heading", "°", "number"),
        "heave": ("Vertical displacement (heave)", "m", "number"),
        "electronics_temperature_c": ("Electronics temperature", "°C", "number"),
        "acceleration_forward_g": ("Forward acceleration", "g", "number"),
        "acceleration_starboard_g": ("Starboard acceleration", "g", "number"),
        "acceleration_down_g": ("Down acceleration", "g", "number"),
        "yaw_rate_deg_s": ("Yaw rate", "°/s", "number"),
    },
    "PSEAD": {
        "command_heading_magnetic_deg": ("Reported command heading", "°", "number"),
        "thrust_pct": ("Reported thrust target", "%", "number"),
        "thrust_difference_pct": ("Reported differential thrust target", "%", "number"),
        "control_mode_code": ("Control mode code", "", "text"),
        "control_mode": ("Reported control mode", "", "text"),
        "command_speed_knots": ("Reported speed target", "knots", "number"),
        "reported_command_string": ("Reported command string", "", "text"),
        "transmission_position_code": ("Transmission position code", "", "text"),
        "transmission_position": ("Transmission position", "", "text"),
        "link_operator_id": ("Operator ID on this telemetry link", "", "integer"),
        "controlling_operator_id": ("Operator ID with control authority", "", "integer"),
        "link_has_control": ("Whether this link has control authority", "", "boolean"),
    },
    "PSEAB": {
        "battery_voltage": ("Battery voltage (unit not specified by controller reference)", "", "number"),
        "charge_remaining": ("Battery charge or fuel remaining", "", "number"),
        "battery_current": ("Battery current (unit not specified by controller reference)", "", "number"),
        "battery_temperature": ("Battery temperature (unit not specified by controller reference)", "", "number"),
        "charge_used": ("Battery charge used", "", "number"),
        "charge_reset_utc_time": ("Charge reset time", "UTC", "text"),
        "charge_reset_utc_date": ("Charge reset date", "ddmmyy", "text"),
        "port_voltage_or_fuel_remaining": ("Port voltage or fuel remaining", "", "number"),
        "starboard_voltage_or_fuel_remaining": ("Starboard voltage or fuel remaining", "", "number"),
        "system_current": ("System current", "", "number"),
        "port_thruster_current": ("Port thruster or battery current", "", "number"),
        "starboard_thruster_current": ("Starboard thruster or battery current", "", "number"),
        "port_bilge_pump_current": ("Port bilge pump current", "", "number"),
        "starboard_bilge_pump_current": ("Starboard bilge pump current", "", "number"),
    },
    "PSEAC": {
        "command_control_mode_code": ("Commanded USV control mode code", "", "text"),
        "command_control_mode": ("Commanded USV control mode", "", "text"),
        "command_heading_magnetic_deg": ("Commanded magnetic heading", "°", "number"),
        "command_thrust_pct": ("Commanded thrust", "%", "number"),
        "command_thrust_difference_pct": ("Commanded thrust angle or difference", "%", "number"),
        "command_value_4": ("Additional controller command value", "", "number"),
        "command_string": ("Controller command string", "", "text"),
    },
    "PSEAE": {},
    "PSEAF": {
        "low_level_fault_codes": ("Low-level fault codes (raw; meanings not decoded)", "", "text"),
        "low_level_fault_version": ("Low-level fault protocol version", "", "text"),
    },
    "PSEAG": {
        "supervisory_fault_codes": ("Supervisory fault codes (raw; meanings not decoded)", "", "text"),
    },
    "PSEAJ": {},
    "PSEAX": {},
    "PSEAY": {
        "minimum_operating_water_depth": ("Minimum operating water depth", "", "number"),
        "resume_track_water_depth": ("Water depth to resume track", "", "number"),
    },
    "PTQM0": {},
    "PTQM1": {},
    "DEBUG": {},
    "GPGGA": {},
    "GNGGA": {},
    "GPGLL": {},
    "GNGLL": {},
    "VCGLL": {},
    "GPVTG": {},
    "GNVTG": {},
}

# The public SeaRobotics driver reference documents these battery fields, but
# not the final extension slot used by this controller build.
_PSEAB_FIELDS = (
    "battery_voltage", "charge_remaining", "battery_current",
    "battery_temperature", "charge_used", "charge_reset_utc_time",
    "charge_reset_utc_date", "port_voltage_or_fuel_remaining",
    "starboard_voltage_or_fuel_remaining", "system_current",
    "port_thruster_current", "starboard_thruster_current",
    "port_bilge_pump_current", "starboard_bilge_pump_current",
)

# For sentence types with undocumented/private payloads, retain each NMEA
# field as an individually named value and describe exactly what is known.
# Numeric slots seen in the checked-in recordings are typed as numbers; other
# slots remain text so identifiers such as "00" retain their leading zeros.
POSITIONAL_FIELDS = {
    "PSEAB": [*_PSEAB_FIELDS, "field_15"],
    "PSEAJ": ["field_01", "field_02", *[f"field_{i:02d}" for i in range(3, 9)]],
    "PSEAX": [f"field_{i:02d}" for i in range(1, 19)],
    "PSEAY": [f"field_{i:02d}" for i in range(1, 23)],
    "PTQM0": [f"field_{i:02d}" for i in range(1, 20)],
    "PTQM1": [f"field_{i:02d}" for i in range(1, 20)],
    "DEBUG": [f"field_{i:02d}" for i in range(1, 18)],
}
POSITIONAL_NUMERIC = {
    "PSEAB": {14},
    "PSEAJ": {0, 1},
    "PSEAX": {4, 6, 7, 8, 14, 15},
    "PSEAY": {0, 1, 2, 4, 5, 6, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21},
    "PTQM0": {0, 5, 8, 10, 12, 13, 17, 18},
    "PTQM1": {0, 5, 8, 10, 12, 13, 17, 18},
}

for _kind, _names in POSITIONAL_FIELDS.items():
    for _index, _name in enumerate(_names):
        if _kind == "PSEAB" and _index < len(_PSEAB_FIELDS):
            continue  # semantic PSEAB specs above
        _value_type = "number" if _index in POSITIONAL_NUMERIC.get(_kind, set()) else "text"
        FIELD_SPECS[_kind][_name] = (
            f"NMEA field {_index + 1} from {_kind} (meaning not documented)",
            "", _value_type,
        )

# System-status fields documented as analog values and digital I/O groups.
for _index in range(5):
    FIELD_SPECS["PSEAE"][f"analog_value_{_index + 1}"] = (
        f"Analog system value {_index + 1}", "", "number")
for _index in range(3):
    FIELD_SPECS["PSEAE"][f"digital_input_{_index + 1}"] = (
        f"Digital input {_index + 1}", "", "integer")
for _index in range(8):
    FIELD_SPECS["PSEAE"][f"digital_output_{_index + 1}"] = (
        f"Digital output {_index + 1}", "", "integer")
FIELD_SPECS["PSEAE"].update({
    "digital_output_9_plus_bits": ("Digital outputs 9 and above (bit field)", "", "text"),
    **{f"digital_input_{i}": (f"Digital input {i}", "", "integer") for i in range(4, 9)},
    "digital_input_9_plus_bits": ("Digital inputs 9 and above (bit field)", "", "text"),
})

# HYPACK's SeaRobotics reference places minimum/resume water depths in fields
# 6/7 of PSEAY. Other slots in this controller's configuration variant remain
# available as positional values above; the unit is not specified by the
# reference and is therefore left blank.
for _kind in ("GPGGA", "GNGGA"):
    FIELD_SPECS[_kind].update({
        "gps_utc_time": ("UTC time of position fix", "UTC", "text"),
        "latitude_nmea": ("Latitude as encoded in NMEA", "ddmm.mmmm", "text"),
        "latitude_hemisphere": ("Latitude hemisphere", "", "text"),
        "longitude_nmea": ("Longitude as encoded in NMEA", "dddmm.mmmm", "text"),
        "longitude_hemisphere": ("Longitude hemisphere", "", "text"),
        "gps_fix_quality": ("GPS fix quality (0 means invalid/no fix)", "", "integer"),
        "latitude_deg": ("Position latitude", "°", "number"),
        "longitude_deg": ("Position longitude", "°", "number"),
        "satellites_in_use": ("Satellites used in solution", "", "integer"),
        "hdop": ("Horizontal dilution of precision", "", "number"),
        "altitude_m": ("Altitude above mean sea level", "m", "number"),
        "geoidal_separation_m": ("Geoidal separation", "m", "number"),
        "differential_age_s": ("Age of differential correction data", "s", "number"),
        "reference_station_id": ("Differential reference station ID", "", "text"),
        "altitude_unit": ("Altitude unit marker", "", "text"),
        "geoidal_separation_unit": ("Geoidal separation unit marker", "", "text"),
    })
for _kind in ("GPGLL", "GNGLL", "VCGLL"):
    FIELD_SPECS[_kind].update({
        "latitude_deg": ("Position latitude", "°", "number"),
        "longitude_deg": ("Position longitude", "°", "number"),
        "latitude_nmea": ("Latitude as encoded in NMEA", "ddmm.mmmm", "text"),
        "latitude_hemisphere": ("Latitude hemisphere", "", "text"),
        "longitude_nmea": ("Longitude as encoded in NMEA", "dddmm.mmmm", "text"),
        "longitude_hemisphere": ("Longitude hemisphere", "", "text"),
        "gps_utc_time": ("UTC time of position fix", "UTC", "text"),
        "gps_status": ("Position status (A valid, V invalid)", "", "text"),
    })
for _kind in ("GPVTG", "GNVTG"):
    FIELD_SPECS[_kind].update({
        "track_true_deg": ("Course over ground, true", "°", "number"),
        "track_true_unit": ("True course unit marker", "", "text"),
        "track_magnetic_deg": ("Course over ground, magnetic", "°", "number"),
        "track_magnetic_unit": ("Magnetic course unit marker", "", "text"),
        "speed_over_ground_knots": ("Speed over ground", "knots", "number"),
        "speed_knots_unit": ("Knots unit marker", "", "text"),
        "speed_over_ground_kmh": ("Speed over ground", "km/h", "number"),
        "speed_kmh_unit": ("Kilometres-per-hour unit marker", "", "text"),
        "gps_mode": ("GPS mode indicator (N means no fix)", "", "text"),
    })


def field_spec(sentence_type, name):
    """Return a named decoded field's (description, unit, type) schema."""
    return FIELD_SPECS.get(sentence_type, {}).get(name)


def _field_number(fields, index):
    return _number(fields[index]) if index < len(fields) else None


def _field_text(fields, index):
    return (fields[index] or None) if index < len(fields) else None


def _positional_values(kind, fields):
    names = POSITIONAL_FIELDS.get(kind)
    if names is None:
        if kind in FIELD_SPECS:
            return {}
        # Keep new/unknown talkers analyzable without assigning invented names.
        names = [f"field_{index + 1:02d}" for index in range(len(fields))]
        specs = FIELD_SPECS.setdefault(kind, {})
        for index, name in enumerate(names):
            specs.setdefault(name, (
                f"NMEA field {index + 1} from {kind} (meaning not documented)",
                "", "text"))
    result = {}
    for index, name in enumerate(names):
        value_type = FIELD_SPECS[kind][name][2]
        result[name] = (_field_number(fields, index) if value_type == "number"
                        else _field_text(fields, index))
    return result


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
    values = _positional_values(kind, fields)
    if kind == "PSEAA":
        if len(fields) < len(ATTITUDE_FIELDS):
            raise ValueError("Incomplete PSEAA attitude sentence")
        values.update(dict(zip(ATTITUDE_FIELDS, map(_number, fields[:9]))))
    elif kind == "PSEAB":
        # Field order and names follow the SeaRobotics battery-information
        # sentence; field 15 is retained positionally pending controller docs.
        values.update({name: (_field_text(fields, index) if name.endswith("utc_time") or name.endswith("utc_date")
                             else _field_number(fields, index))
                       for index, name in enumerate(_PSEAB_FIELDS)})
    elif kind == "PSEAD":
        if len(fields) < 4:
            raise ValueError("Incomplete PSEAD status sentence")
        values.update(dict(zip(
            ("command_heading_magnetic_deg", "thrust_pct", "thrust_difference_pct"),
            map(_number, fields[1:4]),
        )))
        values.update(control_mode_code=fields[0], control_mode=CONTROL_MODES.get(fields[0], "Unknown"))
        values["command_speed_knots"] = values["thrust_pct"] if fields[0] == "G" else None
        if fields[0] == "G":
            values["thrust_pct"] = None
        values["reported_command_string"] = fields[4] if len(fields) > 4 else None
        position_code = fields[5] if len(fields) > 5 else ""
        values["transmission_position_code"] = position_code or None
        values["transmission_position"] = TRANSMISSION_POSITIONS.get(
            position_code, "Unknown" if position_code else None)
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
        values[name] = fields[0] if fields else ""
        if kind=="PSEAF": values["low_level_fault_version"]=fields[1] if len(fields)>1 else None
    elif kind == "PSEAC":
        mode_code = _field_text(fields, 0)
        values.update({
            "command_control_mode_code": mode_code,
            "command_control_mode": PSEAC_CONTROL_MODES.get(
                mode_code, "Unknown" if mode_code else None),
            "command_heading_magnetic_deg": _field_number(fields, 1),
            "command_thrust_pct": _field_number(fields, 2),
            "command_thrust_difference_pct": _field_number(fields, 3),
            "command_value_4": _field_number(fields, 4) if len(fields) > 5 else None,
            "command_string": _field_text(fields, 5 if len(fields) > 5 else 4),
        })
    elif kind == "PSEAE":
        names = [*[f"analog_value_{i}" for i in range(1, 6)],
                 *[f"digital_input_{i}" for i in range(1, 4)],
                 *[f"digital_output_{i}" for i in range(1, 9)],
                 "digital_output_9_plus_bits",
                 *[f"digital_input_{i}" for i in range(4, 9)],
                 "digital_input_9_plus_bits"]
        for index, name in enumerate(names):
            value_type = FIELD_SPECS[kind][name][2]
            values[name] = (_field_number(fields, index) if value_type == "number"
                            else int(fields[index]) if value_type == "integer" and index < len(fields) and fields[index]
                            else _field_text(fields, index))
    elif kind == "PSEAY":
        values["minimum_operating_water_depth"] = _field_number(fields, 5)
        values["resume_track_water_depth"] = _field_number(fields, 6)
    elif kind in ("GPGGA", "GNGGA"):
        if len(fields) < 6:
            raise ValueError("Incomplete GGA position sentence")
        quality = int(fields[5] or "0")
        if not 0 <= quality <= 8:
            raise ValueError("Invalid GPS fix quality")
        values.update({
            "gps_utc_time": fields[0] or None,
            "latitude_nmea": fields[1] or None,
            "latitude_hemisphere": fields[2] or None,
            "longitude_nmea": fields[3] or None,
            "longitude_hemisphere": fields[4] or None,
            "gps_fix_quality": quality,
            "latitude_deg": None,
            "longitude_deg": None,
            "satellites_in_use": int(fields[6]) if len(fields) > 6 and fields[6] else None,
            "hdop": _number(fields[7]) if len(fields) > 7 else None,
            "altitude_m": _number(fields[8]) if len(fields) > 8 else None,
            "geoidal_separation_m": _number(fields[10]) if len(fields) > 10 else None,
            "differential_age_s": _number(fields[12]) if len(fields) > 12 else None,
            "reference_station_id": fields[13] or None if len(fields) > 13 else None,
            "altitude_unit": fields[9] or None if len(fields) > 9 else None,
            "geoidal_separation_unit": fields[11] or None if len(fields) > 11 else None,
        })
        if quality:
            values.update(
                latitude_deg=_coordinate(fields[1], fields[2], latitude=True),
                longitude_deg=_coordinate(fields[3], fields[4], latitude=False),
            )
    elif kind in ("GPGLL", "GNGLL", "VCGLL"):
        if len(fields) < 4:
            raise ValueError("Incomplete GLL position sentence")
        status = fields[5] if len(fields) > 5 else fields[-1] if fields else ""
        valid = status == "A"
        values.update({
            "latitude_deg": _coordinate(fields[0], fields[1], latitude=True) if valid else None,
            "longitude_deg": _coordinate(fields[2], fields[3], latitude=False) if valid else None,
            "latitude_nmea": fields[0] or None,
            "latitude_hemisphere": fields[1] or None,
            "longitude_nmea": fields[2] or None,
            "longitude_hemisphere": fields[3] or None,
            "gps_utc_time": fields[4] or None if len(fields) > 4 else None,
            "gps_status": status or None,
        })
    elif kind in ("GPVTG", "GNVTG"):
        if len(fields) < 8:
            raise ValueError("Incomplete VTG course and speed sentence")
        values.update({
            "track_true_deg": _number(fields[0]),
            "track_true_unit": fields[1] or None,
            "track_magnetic_deg": _number(fields[2]),
            "track_magnetic_unit": fields[3] or None,
            "speed_over_ground_knots": _number(fields[4]),
            "speed_knots_unit": fields[5] or None,
            "speed_over_ground_kmh": _number(fields[6]),
            "speed_kmh_unit": fields[7] or None,
            "gps_mode": fields[8] or None if len(fields) > 8 else None,
        })
    # Capture any extension fields beyond the documented/observed layouts as
    # separate, typed-neutral values. They remain analyzable if firmware adds
    # fields before the protocol map has caught up.
    known_field_counts = {
        "PSEAA": 9, "PSEAB": 15, "PSEAC": 5, "PSEAD": 8, "PSEAE": 23,
        "PSEAF": 2, "PSEAG": 1, "PSEAJ": 8, "PSEAX": 18, "PSEAY": 22,
        "PTQM0": 19, "PTQM1": 19, "DEBUG": 17, "GPGGA": 14, "GNGGA": 14,
        "GPGLL": 6, "GNGLL": 6, "VCGLL": 6, "GPVTG": 9, "GNVTG": 9,
    }
    specs = FIELD_SPECS.setdefault(kind, {})
    for index in range(known_field_counts.get(kind, 0), len(fields)):
        name = f"field_{index + 1:02d}"
        specs.setdefault(name, (
            f"NMEA extension field {index + 1} from {kind} (meaning not documented)",
            "", "text"))
        values[name] = _field_text(fields, index)
    # Every output sentence has a stable row shape. This ensures null fields
    # are visible in RRD and its schema rather than silently disappearing.
    for name in FIELD_SPECS.get(kind, {}):
        values.setdefault(name, None)
    return TelemetryMessage(kind, tuple(fields), values, raw)
