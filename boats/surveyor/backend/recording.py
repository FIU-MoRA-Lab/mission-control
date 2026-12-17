"""Bounded background JSONL event recording with explicit failure reporting.

Raw telemetry and command attempts are preserved alongside decoded fields.
Ground-station acquisition time is separate from unavailable onboard time.
Optional subscribers write the workspace's MCAP/Rerun adapters on the recorder
worker; this module owns no vehicle behavior.
"""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import threading
import time
import uuid

from backend.paths import data_directory, partial_path, publish_file


class SurveyorRecorder:
    def __init__(self, path=None, *, queue_size=4096, fleet_config=None, fleet_agent=None, fleet_destinations=None):
        if queue_size <= 0:
            raise ValueError("queue_size must be positive")
        name = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f") + "_" + uuid.uuid4().hex[:8]
        self.output_path = Path(path) if path is not None else data_directory() / "logs" / "surveyor" / name / "events.jsonl"
        self.active_path = partial_path(self.output_path)
        self._error = None
        self._batch = None
        self._queue = queue.Queue(maxsize=queue_size)
        self._lock = threading.RLock()
        self._media_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._file = None
        self._closed = False
        self._files_saved = False
        self._recording = False
        self._subscribers = []
        self._start_subscribers = []
        from backend.fleet.recording import RecorderArchive, resolve_config
        self.fleet_config_path = resolve_config(fleet_config)
        import os
        fleet_agent = fleet_agent or os.environ.get("MISSION_CONTROL_AGENT_ID", "surveyor")
        self.fleet_archive = (RecorderArchive(self.fleet_config_path, agent=fleet_agent, destinations=fleet_destinations)
                              if self.fleet_config_path else None)

    def subscribe(self, callback):
        """Observe admitted events on the recorder worker, never the control path."""
        with self._lock:
            self._subscribers.append(callback)

    def subscribe_start(self, callback):
        """Prepare durable adapters when manual recording starts or resumes."""
        with self._lock:
            self._start_subscribers.append(callback)
            if self._recording:
                callback()

    def _open_file(self):
        if self._file is not None:
            return
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        if self.output_path.exists():
            raise FileExistsError(self.output_path)
        self._file = self.active_path.open("x", encoding="utf-8")

    def open(self, *, defer_files=False):
        """Start recording and adapters, or defer them until explicit recording."""
        with self._lock:
            if self._closed:
                raise RuntimeError("Surveyor recorder is closed")
            if self._thread is not None:
                return
            if not defer_files:
                self.set_recording(True)
                return
            self._thread = threading.Thread(target=self._run, name="surveyor-recorder", daemon=True)
            self._thread.start()

    @property
    def error(self):
        return self._error or (self._batch.error if self._batch is not None else None)

    @error.setter
    def error(self, value):
        self._error = value

    def set_batch(self, recorder):
        """Attach an independent experiment sink, preserving manual recording."""
        with self._media_lock, self._lock:
            if recorder is not None and self._batch is not None:
                raise RuntimeError("An experiment recording is already active")
            self._batch = recorder

    def record(self, event, **data):
        with self._lock:
            batch_ok = self._batch.record(event, **data) if self._batch is not None else True
            local_ok = self._record_local(event, **data)
            return batch_ok and (local_ok if self._recording or self._batch is None else True)

    def _record_local(self, event, **data):
        with self._lock:
            if self._closed or (not self._recording and not self.fleet_archive):
                return False
            if self._thread is None and not self._recording:
                return False
            if self._thread is None or self.error:
                self.error = self.error or "Surveyor recorder is not open"
                return False
            stamp = time.time_ns()
            payload = dict(schema_version=1, boat="surveyor", event=event,
                           timestamp_ns=stamp, clock="ground_station",
                           monotonic_ns=time.monotonic_ns(), onboard_timestamp_ns=None,
                           data=deepcopy(data))
            try:
                self._queue.put_nowait((json.dumps(payload, allow_nan=False) + "\n", self._recording))
            except (queue.Full, ValueError, TypeError) as exc:
                self.error = f"Surveyor event recording failed: {type(exc).__name__}: {exc}"
                return False
            return True

    def record_camera_frame(self, jpeg, *, acquired_ns, sequence):
        # Finalization waits for in-flight media without blocking command event
        # admission on JPEG disk I/O.
        with self._media_lock:
            batch_ok = (self._batch.record_camera_frame(jpeg, acquired_ns=acquired_ns, sequence=sequence)
                        if self._batch is not None else True)
            local_ok = self._record_camera_local(jpeg, acquired_ns=acquired_ns, sequence=sequence)
            return batch_ok and (local_ok if self._recording or self._batch is None else True)

    def _record_camera_local(self, jpeg, *, acquired_ns, sequence):
        """Write media on the camera worker, never on the control/receive path.

        Sensor workers must be joined before closing the recorder. The event is
        admitted only after its JPEG has been published beside the session log.
        """
        with self._lock:
            if self._closed or not self._recording:
                return False
            if self._thread is None or self.error:
                self.error = self.error or "Surveyor recorder is not open"
                return False
        relative = Path(self.output_path.stem + "_media") / "camera" / f"{sequence:08d}_{uuid.uuid4().hex}.jpg"
        destination = self.output_path.parent / relative
        active = partial_path(destination)
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with active.open("xb") as stream:
                stream.write(jpeg)
            publish_file(active, destination)
        except OSError as exc:
            self.error = f"Surveyor camera recording failed: {exc}"
            return False
        return self._record_local("sensor_camera_frame", acquired_ns=acquired_ns, sequence=sequence,
                           path=relative.as_posix(), media_type="image/jpeg", bytes=len(jpeg))

    @property
    def recording(self):
        return (self._recording and not self._closed) or (self._batch is not None and self._batch.recording)

    def set_recording(self, enabled):
        with self._lock:
            if self._closed:
                raise RuntimeError("Recording has already been saved")
            if enabled and not self._recording:
                if self._files_saved:
                    raise RuntimeError("Saved files are sealed; start a new session")
                self._open_file()
                self.open(defer_files=True)
                self._recording = True
                try:
                    for callback in self._start_subscribers:
                        callback()
                except Exception:
                    self._recording = False
                    raise
            else:
                self._recording = bool(enabled)
        if not enabled:
            self.flush()

    def send_message(self, destination, data, **options):
        if not self.fleet_archive:
            raise RuntimeError("Configure the DTN7 recorder archive first")
        return self.fleet_archive.send_message(destination, data, **options)

    def messages(self, **options):
        if not self.fleet_archive:
            raise RuntimeError("Configure the DTN7 recorder archive first")
        return self.fleet_archive.messages(**options)

    def flush(self):
        if self._thread is not None and not self._closed:
            with self._queue.all_tasks_done:
                while self._queue.unfinished_tasks:
                    if self.error:
                        raise RuntimeError(self.error)
                    self._queue.all_tasks_done.wait(timeout=0.1)
            if self._file:
                self._file.flush()

    def _run(self):
        try:
            while not self._stop.is_set() or not self._queue.empty():
                try:
                    line = self._queue.get(timeout=0.1)
                except queue.Empty:
                    with self._lock:
                        if self._file is not None:
                            self._file.flush()
                    continue
                line, write_file = line
                try:
                    event = json.loads(line)
                    if self.fleet_archive:
                        from backend.fleet.recording import surveyor_record
                        self.fleet_archive.write(surveyor_record(event))
                    if write_file:
                        self._file.write(line)
                    if write_file and self._subscribers:
                        for callback in self._subscribers:
                            callback(event)
                finally:
                    self._queue.task_done()
            if self._file is not None:
                self._file.flush()
        except Exception as exc:
            self.error = f"Surveyor event recording failed: {exc}"

    def save_files(self):
        """Close the manual JSONL file without stopping continuous communication."""
        self.set_recording(False)
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None
                if not self.error:
                    publish_file(self.active_path, self.output_path)
            self._files_saved = True

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                self.error = "Surveyor recorder did not finish draining"
                return
        if self._file is not None:
            try:
                self._file.close()
                if not self.error:
                    publish_file(self.active_path, self.output_path)
            except OSError as exc:
                self.error = f"Surveyor recording finalization failed: {exc}"
        if self.fleet_archive:
            self.fleet_archive.close()
