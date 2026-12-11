"""Operator-facing names; protocol identities remain in catalog source metadata."""


def field_name(field):
    path = field.get("path", "")
    if path.startswith("/diagnostics/controls/"):
        stage, axis = path.rsplit("/", 1)[-1].split("_", 1)
        origin = {"requested": "Requested", "sent": "Sent to boat", "received": "Boat-reported"}.get(stage, stage)
        return f"{axis.capitalize()} · {origin.lower()}"
    label = field.get("label", field.get("id", "Field"))
    if field.get("kind") in {"telemetry", "diagnostic"}:
        return label
    message, _, name = label.partition(".")
    if not name:
        return label.replace("_", " ")
    if message == "SERVO_OUTPUT_RAW" and name.startswith("servo") and name.endswith("_raw"):
        return f"Motor output {name[5:-4]} command"
    if message in {"RC_CHANNELS", "RC_CHANNELS_OVERRIDE"}:
        if name.startswith("chan") and name.endswith("_raw"):
            channel = name[4:-4]
            control = {"1": "Steering", "3": "Throttle"}.get(channel, f"RC channel {channel}")
            return control + (" override" if message == "RC_CHANNELS_OVERRIDE" else " input")
    if message == "MANUAL_CONTROL":
        return {"z": "Throttle input", "y": "Steering input", "x": "Auxiliary X input", "r": "Auxiliary rotation input", "buttons": "Controller buttons", "target": "Target vehicle"}.get(name, name.replace("_", " ").capitalize())
    if field.get("kind") == "sensor":
        return name.replace("_", " ").capitalize()
    common = {
        "hdg": "Heading", "heading": "Heading", "yaw": "Heading", "cog": "Direction of travel",
        "lat": "Latitude", "lon": "Longitude", "lng": "Longitude", "alt": "Altitude",
        "relative_alt": "Height above home", "vx": "Northward speed", "vy": "Eastward speed", "vz": "Downward speed",
        "groundspeed": "Ground speed", "airspeed": "Air speed", "climb": "Climb rate", "throttle": "Throttle level",
        "battery_remaining": "Battery remaining", "voltage_battery": "Battery voltage", "current_battery": "Battery current",
        "satellites_visible": "Satellites", "fix_type": "GPS fix", "eph": "Horizontal GPS uncertainty", "epv": "Vertical GPS uncertainty",
        "time_boot_ms": "Time since startup", "time_usec": "Timestamp", "seq": "Waypoint number",
        "base_mode": "Mode flags", "custom_mode": "Operating mode", "system_status": "Vehicle status",
        "autopilot": "Autopilot type", "type": "Vehicle type", "mavlink_version": "Protocol version",
    }
    name_label = common.get(name, name.replace("_", " ").capitalize())
    source = {"GLOBAL_POSITION_INT": "autopilot", "GPS_RAW_INT": "GPS 1", "GPS2_RAW": "GPS 2", "VFR_HUD": "vehicle summary", "ATTITUDE": "orientation", "SYS_STATUS": "system", "BATTERY_STATUS": "battery monitor"}.get(message)
    return f"{name_label} · {source}" if source else name_label


def field_unit(field):
    return {"us": "µs", "deg": "°", "cdeg": "0.01°", "degE7": "10⁻⁷°", "cA": "0.01 A", "cV": "0.01 V"}.get(field.get("unit", ""), field.get("unit", ""))
