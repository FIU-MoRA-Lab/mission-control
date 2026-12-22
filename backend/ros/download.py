"""Copy completed onboard MAVLink segments using a separate ROS client."""
import base64
import threading
import time
from uuid import uuid4

from .archive import CHUNK, NAME, checksum
from .client import ZenohClient


def download(transport, folder, progress, stop):
    def request(action, **kwargs):
        if stop.is_set():
            raise InterruptedError("Download interrupted")
        return transport.request("/command", dict(action=action, **kwargs))

    identifier = uuid4().hex

    def files(operation, **kwargs):
        return request("recording_session", operation=operation, id=identifier, **kwargs)

    ticket = request("mavlink_rotate")["ticket"]
    deadline = time.monotonic() + 15
    while True:
        state = transport.request("/sdk/state")["mavlink_archive"]
        if state["completed"] >= ticket:
            break
        if time.monotonic() > deadline or stop.wait(0.15):
            raise RuntimeError(state["error"] or "Could not finalize the current recording")
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    while True:
        page = files("mavlink_list", after=names[-1] if names else "")
        for name in page["files"]:
            if not NAME.fullmatch(name) or (names and name <= names[-1]):
                raise ValueError("Invalid recording name")
            names.append(name)
        if not page["more"]:
            break
        if not page["files"]:
            raise ValueError("Empty recording page")
    copied = 0
    for index, name in enumerate(names, 1):
        if stop.is_set():
            raise InterruptedError("Download interrupted")
        target = folder / name
        expected = NAME.fullmatch(name).group(1)
        if target.exists():
            if target.is_symlink() or checksum(target) != expected:
                raise ValueError(f"Move the conflicting file and retry: {target}")
            continue
        temp = folder / (name + "." + identifier + ".part")
        try:
            with temp.open("xb") as stream:
                size = None
                while size is None or stream.tell() < size:
                    reply = files("mavlink_read", name=name, offset=stream.tell())
                    if size is None:
                        size = reply["size"]
                    chunk = base64.b64decode(reply["data"], validate=True)
                    if not chunk or len(chunk) > CHUNK or size != reply["size"] or stream.tell()+len(chunk) > size:
                        raise ValueError("Invalid recording chunk")
                    stream.write(chunk)
                    progress(f"Downloading {index}/{len(names)} · {stream.tell()*100//size}%")
            if checksum(temp) != expected:
                raise ValueError("Recording verification failed. Retry the download.")
            temp.replace(target)
            copied += 1
        finally:
            temp.unlink(missing_ok=True)
    return f"Downloaded {copied} new · {len(names)} verified" if names else "No telemetry recorded yet"


class Downloads:
    def __init__(self, folder, stop):
        self.folder = folder
        self.stop = stop
        self.lock = threading.Lock()
        self.message = ""

    def start(self):
        if not self.lock.acquire(blocking=False):
            return
        self.message = "Preparing recordings…"
        threading.Thread(target=self._run, name="download-mavlink", daemon=True).start()

    def status(self):
        return dict(busy=self.lock.locked(), message=self.message, folder=str(self.folder))

    def _run(self):
        try:
            client = ZenohClient().sdk_transport()
            try:
                self.message = download(client, self.folder, self._progress, self.stop)
            finally:
                client.close()
        except Exception as exc:
            self.message = f"Download failed: {exc}"
        finally:
            self.lock.release()

    def _progress(self, message):
        self.message = message
