"""Private, atomic publication of a local backend connection record."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile


@contextmanager
def publish_connection(path, info):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix="connection-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as stream:
            json.dump(info, stream, allow_nan=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    try:
        yield path
    finally:
        try:
            if json.loads(path.read_text()).get("token") == info["token"]:
                path.unlink()
        except (FileNotFoundError, ValueError):
            pass
