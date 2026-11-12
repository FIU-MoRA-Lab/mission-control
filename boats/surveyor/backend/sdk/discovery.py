"""Surveyor-specific discovery; never attach implicitly to a Heron backend."""
from contextlib import contextmanager
import os
from pathlib import Path

from backend.paths import data_directory
from backend.bridge.discovery import publish_connection


def endpoint_path():
    default = data_directory() / "boats" / "surveyor" / ".mission-control" / "connection.json"
    return Path(os.environ.get("SURVEYOR_ENDPOINT_FILE", default))


@contextmanager
def publish_endpoint(port, token):
    info = dict(boat="surveyor", api_version=1, url=f"http://127.0.0.1:{port}",
                token=token, pid=os.getpid())
    with publish_connection(endpoint_path(), info) as path:
        yield path
