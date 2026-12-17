"""UI-independent asynchronous session recorder composing selectable file writers."""
from boats.bluerobotics.backend.logger.records import json_safe
import queue
import threading
import time
from pathlib import Path
from .records import mavlink_record, input_record, sensor_record

def _rrd_writer(path):
    # MCAP/JSONL-only scripts do not need the Rerun SDK installed or imported.
    from .rrd_logger import RrdLogger
    return RrdLogger(path)

def _mcap_writer(path):
    from .mcap_logger import McapLogger
    return McapLogger(path)


def _jsonl_writer(path):
    from .jsonl_logger import JsonlLogger
    return JsonlLogger(path)


def _session_path(label):
    from boats.bluerobotics.paths import session_path
    return session_path(label, create_directory=False)


WRITERS = {"mcap": _mcap_writer, "jsonl": _jsonl_writer, "rrd": _rrd_writer}

class SessionRecorder:
    def __init__(self, output_path=None, *, formats=("mcap","jsonl","rrd"), msg_types=None,
                 auto_path=True, session_label="session", print_stdout=False,
                 fleet_config=None, fleet_agent=None, fleet_destinations=None):
        if not formats or any(name not in {*WRITERS, "sqlite"} for name in formats):
            raise ValueError("Choose mcap, jsonl, rrd and/or sqlite")
        self.output_path = (Path(output_path).with_suffix(".mcap") if output_path else
                            _session_path(session_label).with_suffix(".mcap") if auto_path else None)
        self.json_path = self.output_path.with_suffix(".jsonl") if self.output_path else None
        self.rrd_path = self.output_path.with_suffix(".rrd") if self.output_path else None
        from backend.fleet.recording import RecorderArchive, resolve_config
        self.fleet_config_path = resolve_config(fleet_config)
        if "sqlite" in formats and self.fleet_config_path is None:
            raise ValueError("sqlite requires a fleet config")
        self.fleet_archive = (RecorderArchive(self.fleet_config_path, agent=fleet_agent, destinations=fleet_destinations)
                              if self.fleet_config_path else None)
        self.writers = {name:WRITERS[name](self.output_path) for name in dict.fromkeys(formats) if name != "sqlite"} if self.output_path else {}
        if self.fleet_archive:
            self.writers = {"sqlite": self.fleet_archive, **self.writers}
        self._archive_error = None
        self._failed_records = []
        self.active_path = self.writers["mcap"].active_path if "mcap" in self.writers else None
        self.active_json_path = self.writers["jsonl"].active_path if "jsonl" in self.writers else None
        self.msg_types = {name.upper() for name in msg_types} if msg_types else None
        self.print_stdout = print_stdout
        self.msg_count = 0
        self.errors = []
        self._observers = []
        self._live_observers = []
        self._queue = queue.Queue(maxsize=8192)
        self._stop = threading.Event()
        self._lifecycle = threading.RLock()
        self._opened = False
        self._closed = False
        self._files_saved = False
        # The app can start the live pipeline without opening recording files.
        self._recording = False
        self._last_flush = 0.0
        self._worker = threading.Thread(target=self._run, name="session-recorder", daemon=True)

    def subscribe(self, observer):
        """Observer receives a Record after writes; never runs in the input/transport thread."""
        self._observers.append(observer)

    def subscribe_live(self, observer):
        """Receive traffic even while paused/saved; callbacks must only enqueue."""
        self._live_observers.append(observer)

    def _open_writers(self):
        opened = []
        try:
            for writer in self.writers.values():
                writer.open()
                opened.append(writer)
        except Exception:
            for writer in opened: writer.close()
            raise

    def open(self, *, defer_files=False):
        """Start recording, or prepare a paused live pipeline with defer_files."""
        with self._lifecycle:
            if self._closed: raise RuntimeError("Recorder already closed")
            if self._opened: return
            if not defer_files:
                self._open_writers()
                self._recording = True
            self._opened = True
            self._last_flush = time.monotonic()
            self._worker.start()

    def write(self, record):
        for observer in self._live_observers:
            try: observer(record)
            except Exception as exc: self.errors.append(f"live observer: {exc}")
        with self._lifecycle:
            if self._closed:
                return record.payload
            if self._archive_error:
                raise RuntimeError(self._archive_error)
            if not self._opened:
                raise RuntimeError("Recorder is not open")
            if not self._recording and not self.fleet_archive:
                return record.payload
            try: self._queue.put_nowait((record, self._recording))
            except queue.Full:
                self.errors.append("Recorder queue full; record not admitted")
                if self.fleet_archive:
                    raise RuntimeError("Recorder queue full; record not admitted")
        return record.payload

    @property
    def recording(self):
        return self._recording and not self._closed

    def set_recording(self, enabled):
        with self._lifecycle:
            if self._closed:
                raise RuntimeError("Recording has already been saved")
            if enabled:
                if self._files_saved:
                    raise RuntimeError("Saved files are sealed; start a new session")
                self._open_writers()
                if not self._opened:
                    self.open(defer_files=True)
            self._recording = bool(enabled)
        if not enabled:
            self.flush()

    def log_message(self, message, *, direction="rx", receive_timestamp_ns=None):
        if message is None or (self.msg_types and message.get_type().upper() not in self.msg_types): return
        return self.write(mavlink_record(message, direction=direction, receive_timestamp_ns=receive_timestamp_ns))

    def log_input(self, data, *, timestamp_ns=None):
        return self.write(input_record(data, timestamp_ns=timestamp_ns))

    def log_sensor(self, sensor_id, data, **timestamps_and_metadata):
        """Record SDK sensors through the same queue, writers and run observers."""
        return self.write(sensor_record(sensor_id, data, **timestamps_and_metadata))

    def send_message(self, destination, data, **options):
        """Commit an agent message locally; DTN7 forwards it independently."""
        if not self.fleet_archive:
            raise RuntimeError("Configure the DTN7 recorder archive first")
        return self.fleet_archive.send_message(destination, data, **options)

    def messages(self, **options):
        if not self.fleet_archive:
            raise RuntimeError("Configure the DTN7 recorder archive first")
        return self.fleet_archive.messages(**options)

    def _run(self):
        while not self._stop.is_set() or not self._queue.empty():
            try: first = self._queue.get(timeout=.05)
            except queue.Empty: continue
            batch = [first]
            if self.fleet_archive:
                for _ in range(127):
                    try: batch.append(self._queue.get_nowait())
                    except queue.Empty: break
            try:
                if self.fleet_archive:
                    try:
                        if self._archive_error:
                            raise RuntimeError(self._archive_error)
                        self.fleet_archive.write_many([record for record, _ in batch])
                    except Exception as exc:
                        if not self._archive_error:
                            self._archive_error = f"sqlite archive failed; records are uncommitted: {exc}"
                            self.errors.append(self._archive_error)
                        self._failed_records.extend(record for record, _ in batch)
                        continue
                for record, write_files in batch:
                    for name, writer in self.writers.items():
                        if name == "sqlite" or not write_files: continue
                        try: writer.write(record)
                        except Exception as exc: self.errors.append(f"{name}: {exc}")
                    self.msg_count += 1
                    for observer in self._observers:
                        try: observer(record)
                        except Exception as exc: self.errors.append(f"observer: {exc}")
                    if self.print_stdout:
                        import json
                        print(json.dumps(json_safe(record.payload), allow_nan=False))
                if time.monotonic() - self._last_flush >= 1:
                    self._flush_writers(periodic=True)
                    self._last_flush = time.monotonic()
            finally:
                for _ in batch: self._queue.task_done()

    def _flush_writers(self, *, periodic=False):
        for name, writer in self.writers.items():
            try:
                if periodic and hasattr(writer, "periodic_flush"):
                    writer.periodic_flush()
                else:
                    writer.flush()
            except Exception as exc: self.errors.append(f"{name}: {exc}")

    def flush(self):
        if self._opened:
            self._queue.join()
            if self._archive_error:
                raise RuntimeError(self._archive_error)
            self._flush_writers()

    def save_files(self):
        """Seal manual files; keep the SQLite communication recorder running."""
        self.set_recording(False)
        for name, writer in self.writers.items():
            if name != 'sqlite':
                writer.close()
        self._files_saved = True

    def close(self):
        with self._lifecycle:
            if self._closed: return
            self._closed = True
            self._stop.set()
        if self._opened: self._worker.join()
        for name, writer in self.writers.items():
            try: writer.close()
            except Exception as exc: self.errors.append(f"{name}: {exc}")

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *_): self.close()


def default_log_directory():
    from boats.bluerobotics.paths import log_directory
    return log_directory()
