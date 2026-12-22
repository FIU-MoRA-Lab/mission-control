"""Automatic BlueBoat capture, independent of ROS bag sessions and the GCS."""
import base64
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import queue
import re
import shutil
import threading
import time
from uuid import uuid4

RESERVE = 2 * 1024**3
CHUNK = 48 * 1024
NAME = re.compile(r"mavlink-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}-([0-9a-f]{64})\.mcap")


def is_mavlink(record):
    return (record.topic.startswith("/mavlink/") and record.payload.get("direction") == "rx"
            or record.topic.startswith("/commands/") and record.payload.get("direction") == "tx")


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Archive:
    def __init__(self, directory, seconds=60):
        self.directory = Path(directory)
        self.seconds = seconds
        self.queue = queue.Queue(maxsize=8192)
        self.writer = None
        self.error = ""
        self.dropped = 0
        self.count = 0
        self.completed = 0
        self._ticket = 0
        self._thread = threading.Thread(target=self._run, daemon=True, name="mavlink-archive")

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self.queue.put(None)
        self._thread.join()

    def capture(self, record):
        if is_mavlink(record):
            try:
                self.queue.put_nowait(record)
            except queue.Full:
                self.dropped += 1

    def status(self):
        return dict(messages=self.count, dropped=self.dropped, error=self.error,
                    active=self.writer is not None, completed=self.completed)

    def rotate(self):
        # Never wait for disk I/O on the vehicle service thread.
        ticket = self._ticket + 1
        try:
            self.queue.put_nowait(ticket)
        except queue.Full:
            raise RuntimeError("Archive busy. Retry the download.") from None
        self._ticket = ticket
        return {"ticket": ticket}

    def _finish(self):
        writer, self.writer = self.writer, None
        if writer:
            writer.close()
            path = writer.output_path
            path.rename(path.with_name(f"{path.stem}-{checksum(path)}.mcap"))

    def _run(self):
        from boats.bluerobotics.backend.logger.mcap_logger import McapLogger
        check_at = deadline = 0
        while True:
            try:
                item = self.queue.get(timeout=0.5)
            except queue.Empty:
                item = False
            try:
                now = time.monotonic()
                if self.writer and (now >= deadline or item is None or type(item) is int):
                    self._finish()
                if item is None:
                    return
                if type(item) is int:
                    self.completed = item
                    continue
                if item is False:
                    continue
                if now >= check_at:
                    check_at = now + 2
                    self.directory.mkdir(parents=True, exist_ok=True)
                    if shutil.disk_usage(self.directory).free < RESERVE:
                        self._finish()
                        raise OSError("Recording paused: less than 2 GiB free onboard")
                    self.error = ""
                if self.error:
                    self.dropped += 1
                    continue
                if self.writer is None:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    writer = McapLogger(self.directory / f"mavlink-{stamp}-{uuid4().hex[:12]}.mcap")
                    writer.open()
                    self.writer = writer
                    deadline = now + self.seconds
                self.writer.write(item)
                self.count += 1
            except Exception as exc:
                self.error = str(exc)
                self.dropped += 1
                # Leave incomplete files unpublished. Retry on the next space check.
                if self.writer:
                    self.writer.abort()
                    self.writer = None
                if item is None:
                    return


def serve_files(directory, body):
    """Serve only finalized telemetry files. Sensor bags have a separate root."""
    if body["operation"] == "mavlink_list":
        after = body.get("after", "")
        if not isinstance(after, str):
            raise ValueError("Invalid recording cursor")
        names = sorted(p.name for p in directory.glob("mavlink-*.mcap")
                       if NAME.fullmatch(p.name) and p.name > after and not p.is_symlink() and p.is_file())
        return {"files": names[:100], "more": len(names) > 100}
    name, offset = body.get("name"), body.get("offset")
    if (body["operation"] != "mavlink_read" or not isinstance(name, str) or not NAME.fullmatch(name)
            or type(offset) is not int or not 0 <= offset < 2**63):
        raise ValueError("Invalid recording request")
    with os.fdopen(os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if offset >= size:
            raise ValueError("Invalid recording offset")
        stream.seek(offset)
        return {"size": size, "data": base64.b64encode(stream.read(CHUNK)).decode("ascii")}
