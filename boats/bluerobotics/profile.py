"""Process-scoped settings for boats using the shared Blue Robotics MAVLink stack.

Select before importing the controller. One process always owns one vehicle.
"""
from dataclasses import dataclass
from functools import lru_cache
import os
import tomllib

from backend.paths import ROOT

SETTINGS = ROOT / "boats" / "bluerobotics" / "settings"


@dataclass(frozen=True)
class VehicleProfile:
    name: str
    display_name: str
    gcs_ip: str
    gcs_netmask: str
    gcs_prefix: str
    vehicle_ip: str
    antenna_ground: str
    saved_adapter_mac: str
    mavlink_connection: str
    zenoh_endpoint: str | None = None
    ros_namespace: str | None = None

    @property
    def config_directory(self):
        return SETTINGS / self.name


@lru_cache(maxsize=None)
def load_profile(name):
    if name not in ('heron', 'blueboat'):
        raise ValueError(f'Unknown MAVLink vehicle profile: {name}')
    path = SETTINGS / name / 'vehicle.toml'
    with path.open('rb') as source:
        return VehicleProfile(name=name, **tomllib.load(source))


def current_profile():
    return load_profile(os.environ.get('MISSION_CONTROL_VEHICLE_PROFILE', 'heron'))
