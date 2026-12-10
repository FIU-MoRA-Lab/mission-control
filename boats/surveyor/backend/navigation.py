"""Shared direct-GPS view for SDK clients and the live Surveyor workspace."""
from copy import deepcopy

from .searobotics.telemetry import FIELD_SPECS


GPS_KINDS = {"GPGGA", "GNGGA", "GPVTG", "GNVTG", "GPGLL", "GNGLL", "VCGLL"}
GPS_FIELDS = {name for kind in GPS_KINDS for name in FIELD_SPECS[kind]}


def navigation_state(state, *, gps_source="direct"):
    if gps_source not in {"direct", "operator"}:
        raise ValueError("gps_source must be 'direct' or 'operator'")
    result = deepcopy(state)
    messages, values = result.setdefault("messages", {}), result.setdefault("values", {})
    # Workspace HTTP responses may already use direct GPS. Reconstruct the
    # preserved operator view before selecting, so projection is idempotent.
    if result.get("gps_source") == "direct" and "operator_navigation" in result:
        operator = result["operator_navigation"]
        messages = {k: v for k, v in messages.items() if k not in GPS_KINDS} | operator["messages"]
        values = {k: v for k, v in values.items() if k not in GPS_FIELDS} | operator["values"]
        result.update(messages=messages, values=values, gps_ready=operator["gps_ready"])
    result["gps_source"] = gps_source
    if gps_source == "operator":
        return result
    navigation = result.setdefault("navigation", dict(
        source="direct_gps", configured=False, connected=False, ready=False,
        age_s=None, position=None, speed=None, values={}, messages={},
        error="Backend does not expose direct GPS; restart the updated backend"))
    result["operator_navigation"] = dict(
        gps_ready=result.get("gps_ready", False),
        messages={k: v for k, v in messages.items() if k in GPS_KINDS},
        values={k: v for k, v in values.items() if k in GPS_FIELDS})
    result["messages"] = {k: v for k, v in messages.items() if k not in GPS_KINDS}
    for sample in (navigation["position"], navigation["speed"]):
        if sample is not None and sample["valid"] and not sample["stale"]:
            result["messages"][sample["sentence_type"]] = sample
    result["values"] = {k: v for k, v in values.items() if k not in GPS_FIELDS}
    result["values"].update(navigation["values"])
    result["gps_ready"] = navigation["ready"]
    return result
