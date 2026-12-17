"""Run configured JSONL producers independently of vehicle control.

Config: {"sensors": [{"id": "water", "command": ["python", "water.py"],
                      "metadata": {"units": {"temperature": "degC"}}}]}
Sample: {"data": {"temperature": 21.5}, "timestamp_ns": 123,
         "clock": "sensor_boot"}
Omit timestamp_ns/clock when acquisition time is unknown. Valid clocks are
sensor_boot (relative to this device's boot) and sensor_unix (UTC). Do not label
an unsynchronized device clock as UTC. Arrival time is always recorded separately.
For binary output, put base64 text plus encoding/media_type in data. MCAP/JSONL
preserve it losslessly; ordinary numeric fields also appear in the plot catalog.
Usage with the desktop backend:
    MISSION_CONTROL_SENSORS=/absolute/path/sensors.json mission-control
Headless, with no vehicle connection:
    mission-recorder --sensors /absolute/path/sensors.json --sensor-only --duration 30
Leave out --sensor-only to capture MAVLink alongside the configured sensors.
Desktop capture follows Record / Pause / Save; headless capture starts immediately.
Producer status and errors are exposed as backend.state()["sensors"]. Adapter
failures are isolated; there is no automatic restart. Handle device reconnects in
an adapter or restart the capture after correcting its error. Queue/writer errors
are reported by the session recorder; check recording_error before using a run.

A minimal producer (replace read_sensor() with the device SDK call):
    while True:
        print(json.dumps({"data": read_sensor()}), flush=True)
Send diagnostics to stderr, flush every line, keep field types stable, and version
changed schemas with a new ID. An SSH argv can run the same producer onboard; its
stdout must contain only JSON samples. Host, device and transport belong in the
config/adapter. For binary values use base64 plus encoding/media_type in data;
this preserves bytes but does not automatically create an image/point-cloud view.

Already using SessionRecorder in Python? No subprocess is needed:
    recorder.log_sensor("water", {"temperature": 21.5},
                        metadata={"units": {"temperature": "degC"}})
Supply timestamp_ns and clock only when the device provides an acquisition clock.
Arrival-based GPS alignment includes transport latency; it is not clock sync.

Commands are trusted local configuration, executed as argv without a shell.
No server, remote installer, port, host, or sensor type is assumed here.
"""
import json
import math
import os
from pathlib import Path
import selectors
import signal
import subprocess
import threading
import time

from boats.bluerobotics.backend.logger.records import sensor_record

MAX_LINE = 8 * 1024 * 1024


class SensorManager:
    def __init__(self, config, recorder, *, batch_size=1, batch_interval=.01):
        """recorder is a callable so recording rotation never leaves a stale sink."""
        if not isinstance(config, dict) or set(config) != {"sensors"} or not isinstance(config["sensors"], list):
            raise ValueError('Sensor config must contain a sensors list')
        if type(batch_size) is not int or not 1 <= batch_size <= 128 or not math.isfinite(batch_interval) or not 0 < batch_interval <= 1:
            raise ValueError("Choose 1–128 samples per batch and a flush interval up to one second")
        self._batch_size, self._batch_interval = batch_size, batch_interval
        self._recorder = recorder
        self._stop = threading.Event()
        self._threads = []
        self._lock = threading.Lock()
        self._states = {}
        self._specs = []
        for spec in config["sensors"]:
            if not isinstance(spec, dict) or set(spec) - {"id", "command", "metadata"}:
                raise ValueError("Sensor entries accept id, command and metadata")
            name, command = spec.get("id"), spec.get("command")
            # Validate IDs and metadata using the same rules as direct SDK writes.
            sensor_record(name, {}, metadata=spec.get("metadata", {}))
            if name in self._states:
                raise ValueError(f"Duplicate sensor id: {name}")
            if not isinstance(command, list) or not command or any(not isinstance(arg, str) or not arg or '\0' in arg for arg in command):
                raise ValueError("Sensor command must be a nonempty argv list")
            self._specs.append(dict(spec))
            self._states[name] = dict(status="stopped", samples=0, error="")

    @classmethod
    def from_environment(cls, recorder):
        path = os.environ.get("MISSION_CONTROL_SENSORS")
        return cls.from_file(path, recorder) if path else cls({"sensors": []}, recorder)

    @classmethod
    def from_file(cls, path, recorder):
        return cls(json.loads(Path(path).read_text()), recorder)

    def state(self):
        with self._lock:
            return {name: dict(state) for name, state in self._states.items()}

    def _update(self, name, **values):
        with self._lock:
            self._states[name].update(values)

    def start(self):
        if self._threads:
            raise RuntimeError("Sensors already started")
        for spec in self._specs:
            thread = threading.Thread(target=self._run, args=(spec,), name=f"sensor-{spec['id']}", daemon=True)
            self._threads.append(thread)
            thread.start()

    def _record(self, spec, line, received):
        sample = json.loads(line)
        if not isinstance(sample, dict) or set(sample) - {"data", "timestamp_ns", "clock"} or "data" not in sample:
            raise ValueError("Samples accept data, timestamp_ns and clock")
        return sensor_record(spec["id"], sample["data"], timestamp_ns=sample.get("timestamp_ns"),
                               clock=sample.get("clock", "unavailable"), receive_timestamp_ns=received,
                               metadata=spec.get("metadata", {}))
    def _deliver(self, spec, records):
        sink = self._recorder()
        if self._batch_size > 1 and hasattr(sink, "write_many"):
            sink.write_many(records)
            with self._lock:
                self._states[spec["id"]]["samples"] += len(records)
        else:
            for record in records:
                sink.write(record)
                with self._lock:
                    self._states[spec["id"]]["samples"] += 1

    def _sample(self, spec, line, received):
        self._deliver(spec, [self._record(spec, line, received)])

    def _run(self, spec):
        name = spec["id"]
        process = None
        pending, since = [], 0.0
        def flush():
            if pending:
                self._deliver(spec, pending)
                pending.clear()
        def push(line, received):
            nonlocal since
            if self._batch_size == 1:
                self._sample(spec, line, received)
                return
            if not pending:
                since = time.monotonic()
            pending.append(self._record(spec, line, received))
            if len(pending) >= self._batch_size:
                flush()
        try:
            process = subprocess.Popen(spec["command"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       start_new_session=True)
            self._update(name, status="running")
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                buffer = b""
                while not self._stop.is_set():
                    if pending and time.monotonic() - since >= self._batch_interval:
                        flush()
                    timeout = min(.1, max(0, since + self._batch_interval - time.monotonic())) if pending else .1
                    if not selector.select(timeout):
                        continue
                    chunk = os.read(process.stdout.fileno(), 65536)
                    received = time.time_ns()
                    if not chunk:
                        if buffer:
                            push(buffer, received)
                        flush()
                        # Do not wait forever for a process which closed stdout.
                        code = process.wait(timeout=1)
                        if code:
                            raise RuntimeError(f"Producer exited with code {code}")
                        self._update(name, status="finished")
                        return
                    buffer += chunk
                    while b'\n' in buffer:
                        line, buffer = buffer.split(b'\n', 1)
                        if len(line) > MAX_LINE:
                            raise ValueError("Sensor sample exceeds 8 MiB")
                        if line.strip():
                            push(line, received)
                    if len(buffer) > MAX_LINE:
                        raise ValueError("Sensor sample exceeds 8 MiB")
                flush()
        except Exception as exc:
            try:
                flush()
            except Exception as flush_error:
                exc = RuntimeError(f"{exc}; pending batch failed: {flush_error}")
            self._update(name, status="error", error=str(exc))
        finally:
            if process:
                # Own the process group, including wrappers such as SSH clients.
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=.5)
                    except subprocess.TimeoutExpired:
                        pass
                    # The leader can exit before its children; reap the whole group.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                except ProcessLookupError:
                    pass
                process.wait()
                process.stdout.close()
            if self._stop.is_set() and self.state()[name]["status"] != "error":
                self._update(name, status="stopped")

    def close(self):
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=3)
            if thread.is_alive():
                raise RuntimeError(f"Sensor worker did not stop: {thread.name}")
