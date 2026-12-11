"""Selected MAVLink vehicle resources and output locations; generated state is outside the settings folders."""
import os
from datetime import datetime
from pathlib import Path

from backend import paths as shared
from boats.bluerobotics.profile import current_profile
from backend.paths import ROOT, ASSETS, FRONTEND, partial_path, publish_file

BOAT_ROOT = ROOT / 'boats' / current_profile().name
CONFIG = current_profile().config_directory


def data_directory():
    return shared.data_directory() / 'state' / current_profile().name


def output_directory(kind):
    directory = data_directory() / kind
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def log_directory():
    # Explicit overrides are already instance-specific directories.
    override = os.environ.get('MISSION_CONTROL_LOG_DIR')
    return Path(override).expanduser() if override else shared.data_directory() / 'logs' / current_profile().name


def session_path(label='live', *, create_directory=True):
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    name = f'{label}_{stamp}'
    directory = log_directory() / name
    if create_directory:
        directory.mkdir(parents=True, exist_ok=False)
    return directory / name


def recording_path(label='live'):
    return session_path(label).with_suffix('.rrd')
