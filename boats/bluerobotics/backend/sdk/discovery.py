"""Private loopback connection discovery, scoped to this checkout/data directory."""
from contextlib import contextmanager
import os
from pathlib import Path
from boats.bluerobotics.paths import data_directory
from backend.bridge.discovery import publish_connection


def endpoint_path():
    return Path(os.environ.get("MISSION_CONTROL_ENDPOINT_FILE",data_directory()/".mission-control"/"connection.json"))


@contextmanager
def publish_endpoint(port, token):
    path = endpoint_path()
    value = {"url":f"http://127.0.0.1:{port}","token":token,"pid":os.getpid()}
    with publish_connection(path, value):
        yield path
