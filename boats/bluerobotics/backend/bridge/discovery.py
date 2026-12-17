"""Publish the local application endpoint for SDK discovery."""
from contextlib import contextmanager
import os
from backend.bridge.discovery import publish_connection
from boats.bluerobotics.paths import endpoint_path
from boats.bluerobotics.profile import current_profile


@contextmanager
def publish_endpoint(port, token):
    path = endpoint_path()
    value = {"boat": current_profile().name, "url": f"http://127.0.0.1:{port}",
             "token": token, "pid": os.getpid()}
    with publish_connection(path, value):
        yield path
