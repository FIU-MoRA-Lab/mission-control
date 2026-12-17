"""Configuration-driven sensor producers; no onboard service provisioning.

Set MISSION_CONTROL_SENSORS to a JSON config path. Each producer is an argv
command which emits UTF-8 JSON objects, one sample per line, to stdout. Commands
may wrap any local SDK, serial device, network client, or an SSH command. Keep
logs on stderr. See example.json and the module docstring in runtime.py.
"""
from .runtime import SensorManager

__all__ = ["SensorManager"]
