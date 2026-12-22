"""Read-only hardware telemetry sources for the ROS sidecar."""

from contextlib import contextmanager
import os
import time


@contextmanager
def bluerobotics(boat, *, archive=None):
    from boats.bluerobotics.backend.logger.records import mavlink_record
    from pymavlink import mavutil
    from boats.bluerobotics.backend.mavlink.telemetry_values import telemetry_fields
    from boats.bluerobotics.backend.mapping.lake import LakeSafetyGeometry

    endpoint = os.environ.get("MISSION_CONTROL_MAVLINK_INPUT", "udpin:0.0.0.0:14550")
    if not endpoint.startswith("udpin:"):
        raise ValueError("MISSION_CONTROL_MAVLINK_INPUT must be an udpin endpoint")
    connection = mavutil.mavlink_connection(endpoint)
    lake = LakeSafetyGeometry().lake_geojson()
    telemetry = {}
    last_fix = -float("inf")

    def snapshot():
        nonlocal last_fix
        for _ in range(256):
            packet = connection.recv_match(blocking=False)
            if packet is None:
                break
            if archive is not None:
                archive.capture(mavlink_record(packet))
            kind = packet.get_type()
            data = packet.to_dict()
            telemetry.update(telemetry_fields(kind, data))
            if kind == "GPS_RAW_INT":
                if packet.fix_type >= 2:
                    last_fix = time.monotonic()
                    telemetry.update(lat=packet.lat / 1e7, lon=packet.lon / 1e7,
                                     alt=packet.alt / 1000)
                else:
                    last_fix = -float("inf")
        fresh = time.monotonic() - last_fix < 3
        return {
            **telemetry,
            "lat": telemetry.get("lat") if fresh else None,
            "lon": telemetry.get("lon") if fresh else None,
            "connected": fresh, "boat": boat, "demo": False,
            "commands_enabled": False, "lake": lake,
            "status": "Receiving MAVLink GPS" if fresh else "Waiting for MAVLink GPS",
        }

    try:
        yield snapshot
    finally:
        connection.close()


@contextmanager
def surveyor():
    from boats.surveyor.backend.searobotics.native_telemetry import NativeTelemetryStreams
    from boats.surveyor.backend.searobotics.network import SurveyorEndpoints

    endpoints = SurveyorEndpoints(
        host=os.environ.get("MISSION_CONTROL_SURVEYOR_HOST", SurveyorEndpoints.host),
        telemetry_ports=(("gps", int(os.environ.get("MISSION_CONTROL_SURVEYOR_GPS_PORT", "8200"))),),
    )
    reader = NativeTelemetryStreams(endpoints, lambda *_args, **_kwargs: None)

    def snapshot():
        navigation = reader.navigation_snapshot()
        values = navigation["values"]
        return {
            **values, "boat": "surveyor", "api_version": 1, "demo": False,
            "connected": navigation["connected"], "commands_enabled": False,
            "lat": values.get("latitude_deg"), "lon": values.get("longitude_deg"),
            "alt": values.get("altitude_m"),
            "navigation": navigation,
            "status": "Receiving Surveyor GPS" if navigation["ready"] else "Waiting for Surveyor GPS",
        }

    try:
        reader.start()
        yield snapshot
    finally:
        reader.close()
