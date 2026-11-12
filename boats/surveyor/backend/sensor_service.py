"""Independent, bounded sensor collection; no sensor request holds a control lock."""
from copy import deepcopy
import io
import math
import threading
import time

from PIL import Image
import requests

from .sensors import SurveyorSensors, response_chunks
from .searobotics.network import SurveyorEndpoints


def mjpeg_frames(chunks, *, max_frame_bytes=2_000_000):
    """Extract JPEGs across arbitrary TCP/multipart chunks with bounded memory."""
    buffer = bytearray()
    unframed = 0
    for chunk in chunks:
        buffer.extend(chunk)
        unframed += len(chunk)
        while True:
            start = buffer.find(b"\xff\xd8")
            if start < 0:
                if unframed > max_frame_bytes:
                    raise ValueError("Camera stream contains no bounded JPEG frame")
                buffer[:] = buffer[-1:]
                break
            if start:
                del buffer[:start]
            end = buffer.find(b"\xff\xd9", 2)
            if end < 0:
                if len(buffer) > max_frame_bytes:
                    raise ValueError("Camera JPEG exceeds size limit")
                break
            frame = bytes(buffer[:end + 2])
            del buffer[:end + 2]
            if len(frame) > max_frame_bytes:
                raise ValueError("Camera JPEG exceeds size limit")
            unframed = len(buffer)
            yield frame


def jpeg_metadata(frame):
    with Image.open(io.BytesIO(frame)) as image:
        if image.format != "JPEG" or image.width * image.height > 16_000_000:
            raise ValueError("Unsupported camera image format/dimensions")
        result = dict(width=image.width, height=image.height, bytes=len(frame), media_type="image/jpeg")
        image.verify()
        return result


class SensorService:
    def __init__(self, endpoints=None, *, enabled=("camera", "lidar", "exo2"), recorder=None,
                 poll_interval=1.0, stale_after=3.0, timeout=1.0, camera_record_interval=1.0,
                 client_factory=SurveyorSensors, clock=time.monotonic):
        if any(not math.isfinite(value) or value <= 0 for value in (poll_interval, stale_after, timeout, camera_record_interval)):
            raise ValueError("Sensor intervals and timeouts must be finite and positive")
        if set(enabled) - {"camera", "lidar", "exo2"}:
            raise ValueError("Unknown sensor name")
        self.endpoints = endpoints or SurveyorEndpoints()
        self.recorder = recorder
        self.enabled = frozenset(enabled)
        self.poll_interval, self.stale_after = poll_interval, stale_after
        self.timeout, self.camera_record_interval = timeout, camera_record_interval
        self._client_factory, self._clock = client_factory, clock
        self._lock = threading.RLock()
        self._lifecycle = threading.Lock()
        self._stop = threading.Event()
        self._threads = []
        self._closed = False
        self._jpeg = None
        self._state = {name: dict(enabled=name in self.enabled, connected=False,
                                 status="waiting" if name in self.enabled else "disabled",
                                 sequence=0, acquired_ns=None, at=None, data=None, error=None,
                                 failures=0) for name in ("camera", "lidar", "exo2")}

    def _record(self, event, **data):
        if self.recorder:
            self.recorder.record(event, **data)

    def _failure(self, name, error):
        with self._lock:
            state = self._state[name]
            changed = state["status"] != "unavailable" or state["error"] != str(error)
            state.update(connected=False, status="unavailable", error=str(error), failures=state["failures"] + 1)
        if changed:
            self._record("sensor_status", sensor=name, status="unavailable", error=str(error))

    def _publish(self, name, data, *, jpeg=None):
        acquired_ns = time.time_ns()
        with self._lock:
            state = self._state[name]
            status = "no_returns" if name == "lidar" and not data["valid_returns"] else "healthy"
            changed = state["status"] != status
            state.update(connected=True, status=status, error=None, acquired_ns=acquired_ns,
                         at=self._clock(), data=data, sequence=state["sequence"] + 1)
            sequence = state["sequence"]
            if jpeg is not None:
                self._jpeg = jpeg
        if changed:
            self._record("sensor_status", sensor=name, status=status)
        if name != "camera":
            self._record("sensor_sample", sensor=name, acquired_ns=acquired_ns, sequence=sequence,
                         data=data, onboard_timestamp_ns=None)
        return acquired_ns, sequence

    def snapshot(self):
        with self._lock:
            result = deepcopy(self._state)
            now = self._clock()
            for state in result.values():
                at = state.pop("at")
                state["age_s"] = None if at is None else now - at
                state["stale"] = at is None or now - at >= self.stale_after
                state["fresh"] = state["connected"] and not state["stale"]
                if state["stale"] and state["status"] in ("healthy", "no_returns"):
                    state["status"] = "stale"
            return result

    def camera_frame(self):
        with self._lock:
            state = self._state["camera"]
            if self._jpeg is None or not state["connected"] or self._clock() - state["at"] >= self.stale_after:
                raise OSError("No fresh camera frame is available")
            return self._jpeg, dict(acquired_ns=state["acquired_ns"], sequence=state["sequence"])

    def _poll(self, name):
        delay = 0.5
        with self._client_factory(self.endpoints, timeout=self.timeout) as client:
            while not self._stop.is_set():
                try:
                    data = client.read_lidar() if name == "lidar" else client.read_exo2()
                    self._publish(name, data)
                    delay = 0.5
                    if self._stop.wait(self.poll_interval):
                        break
                except (requests.RequestException, OSError, ValueError) as exc:
                    self._failure(name, exc)
                    if self._stop.wait(delay):
                        break
                    delay = min(delay * 2, 5.0)

    def _camera(self):
        delay = 0.5
        last_record = float("-inf")
        with self._client_factory(self.endpoints, timeout=self.timeout) as client:
            while not self._stop.is_set():
                try:
                    with client.open_camera_stream() as response:
                        if response.status_code != 200 or "multipart" not in response.headers.get("Content-Type", "").lower():
                            raise ValueError("Expected an MJPEG multipart camera response")
                        for frame in mjpeg_frames(response_chunks(response, stop=self._stop)):
                            if self._stop.is_set():
                                break
                            metadata = jpeg_metadata(frame)
                            stamp, sequence = self._publish("camera", metadata, jpeg=frame)
                            delay = 0.5
                            now = self._clock()
                            if self.recorder and now - last_record >= self.camera_record_interval:
                                self.recorder.record_camera_frame(frame, acquired_ns=stamp, sequence=sequence)
                                last_record = now
                        if not self._stop.is_set():
                            raise OSError("Camera MJPEG stream ended")
                except (requests.RequestException, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
                    self._failure("camera", exc)
                    if self._stop.wait(delay):
                        break
                    delay = min(delay * 2, 5.0)

    def start(self):
        with self._lifecycle:
            if self._closed:
                raise RuntimeError("Sensor service is closed")
            if self._threads:
                return self
            for name in sorted(self.enabled):
                target = self._camera if name == "camera" else lambda sensor=name: self._poll(sensor)
                thread = threading.Thread(target=target, name=f"surveyor-{name}", daemon=True)
                self._threads.append(thread)
                thread.start()
        return self

    def close(self):
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
        deadline = time.monotonic() + self.timeout * 8 + 1
        for thread in self._threads:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        if any(thread.is_alive() for thread in self._threads):
            raise RuntimeError("Sensor workers did not stop within their network timeout budget")
        with self._lock:
            for name in self.enabled:
                self._state[name].update(connected=False, status="closed")
