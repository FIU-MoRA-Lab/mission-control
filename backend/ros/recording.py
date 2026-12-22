"""Scoped SDK recordings on the boat's rosbag2 recorder."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class Recording:
    id: str
    directory: Path


@contextmanager
def record(transport, name):
    """Start an onboard MCAP recording and finish it when the block exits.

    Use a name of 1 to 80 characters. The recording directory belongs to the
    onboard recorder. Saving the bag leaves live telemetry and history running.
    """
    if not isinstance(name, str) or not name.strip() or len(name) > 80:
        raise ValueError("Choose a recording name of 1–80 characters")
    identifier = uuid4().hex
    request = {"action": "recording_session", "id": identifier}
    result = transport.request("/command", dict(request, operation="begin", name=name))
    try:
        yield Recording(identifier, Path(result["directory"]))
    except BaseException as error:
        try:
            transport.request("/command", dict(request, operation="finish"))
        except Exception as cleanup:
            error.add_note(f"Onboard recording could not be finalized: {cleanup}")
        raise
    else:
        transport.request("/command", dict(request, operation="finish"))
