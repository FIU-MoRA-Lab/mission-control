"""Verify session bundles, independent RRD persistence, and graceful process termination."""
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from mcap.reader import make_reader
from pymavlink import mavutil
import rerun as rr
from boats.bluerobotics.backend.application.workspace import MissionWorkspace
from boats.bluerobotics.backend.vehicle.vehicle import Vehicle
from backend.mapping.tiles import RasterTiles
from boats.bluerobotics.visualization.viewer_stream import ViewerStream

ROOT = Path(__file__).resolve().parents[1]


def verify_rrd(path):
    result = subprocess.run([sys.executable, "-m", "rerun", "rrd", "verify", str(path)],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise AssertionError(result.stderr)


class SessionRecordingTests(unittest.TestCase):
    def test_open_close_or_save_without_record_creates_no_recording_files(self):
        for operation in (None, "pause", "save"):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "MISSION_CONTROL_DATA_DIR": tmp,
            }, clear=True):
                controller = Vehicle()
                backend = MissionWorkspace(controller, RasterTiles(ROOT/"assets/fiu-basemap", tmp),
                                         None, demo=True, inputs=False)
                viewer = Mock()
                backend.telemetry.stream.viewer = viewer
                backend.start()
                try:
                    self.assertEqual(backend.state()["recording_status"], "paused")
                    self.assertNotIn("camera", backend.state())
                    self.assertFalse(hasattr(backend, "camera"))
                    controller.recorder.log_input({"left_x": 0.5})
                    self.assertFalse(list((Path(tmp)/"logs").rglob("*")))
                    if operation:
                        backend.command("recording_control", {"operation": operation})
                finally:
                    backend.close()
                self.assertFalse(list((Path(tmp)/"logs").rglob("*")))

    def test_viewer_disconnect_does_not_prevent_valid_rrd_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"session.rrd"
            stream = ViewerStream(path)
            stream.viewer = Mock()
            stream.viewer.flush.side_effect = RuntimeError("gRPC connection severed: viewer closed")
            stream.set_time("mission", duration=0)
            stream.log("sensor/value", rr.Scalars(12.5))
            self.assertFalse(path.exists())
            self.assertTrue(stream.active_path.exists())
            stream.flush()
            stream.disconnect()
            stream.disconnect()
            self.assertTrue(path.exists())
            self.assertFalse(stream.active_path.exists())
            stream.viewer.disconnect.assert_called_once()
            verify_rrd(path)

    def test_formats_share_one_session_folder_and_payloads_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"MISSION_CONTROL_DATA_DIR": tmp}, clear=True):
            controller = Vehicle()
            backend = MissionWorkspace(controller, RasterTiles(ROOT/"assets/fiu-basemap", tmp), None, demo=True)
            backend.start()
            logger = controller.recorder
            try:
                backend.command("recording_control", {"operation": "record"})
                encoder = mavutil.mavlink.MAVLink(None, srcSystem=3, srcComponent=1)
                message = encoder.global_position_int_encode(1000, 257591000, -803716000, 2000, 0, 300, 400, 0, 9000)
                message.pack(encoder)
                logger.log_message(message)
                self.assertEqual(backend.live_recording.parent, logger.output_path.parent)
                self.assertEqual(backend.live_recording.stem, logger.output_path.stem)
                self.assertEqual(logger.json_path.stem, logger.output_path.stem)
                self.assertFalse(logger.output_path.exists())
                self.assertFalse(backend.live_recording.exists())
                self.assertTrue(backend.telemetry.stream.active_path.exists())
            finally:
                backend.close()
            directory = logger.output_path.parent
            self.assertEqual(directory.parent, Path(tmp)/"logs"/"heron")
            self.assertEqual({path.suffix for path in directory.iterdir()}, {".mcap", ".rrd", ".jsonl"})
            self.assertFalse((Path(tmp)/"recordings").exists())
            self.assertFalse((Path(tmp)/"blueprints").exists())
            with logger.output_path.open("rb") as handle:
                messages = list(make_reader(handle, validate_crcs=True).iter_messages())
            self.assertEqual(len(messages), 1)
            self.assertEqual(json.loads(logger.json_path.read_text()), json.loads(messages[0][2].data))
            verify_rrd(backend.live_recording)

    def test_sigterm_finalizes_all_session_files(self):
        self._check_sigterm_session(record=True)

    def test_sigterm_without_record_creates_only_diagnostics(self):
        self._check_sigterm_session(record=False)

    def _check_sigterm_session(self, *, record):
        import socket
        from urllib.request import Request, urlopen
        with tempfile.TemporaryDirectory() as tmp:
            sink = rr.RecordingStream("signal-test-receiver")
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            url = sink.serve_grpc(grpc_port=port)
            diagnostics = Path(tmp)/"stderr"
            with diagnostics.open("w") as stderr:
                env = dict(os.environ, MISSION_CONTROL_DATA_DIR=tmp, MISSION_CONTROL_LOG_DIR=str(Path(tmp)/"logs"), MISSION_CONTROL_CACHE_DIR=tmp)
                process = subprocess.Popen([sys.executable, "-u", "-m", "boats.bluerobotics.backend.bridge", "--demo", "--rerun-url", url],
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, text=True, env=env)
                try:
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout, selectors.EVENT_READ)
                        self.assertTrue(selector.select(timeout=15), diagnostics.read_text())
                    ready = json.loads(process.stdout.readline())
                    if record:
                        request = Request(f"http://127.0.0.1:{ready['port']}/command",
                                          data=json.dumps({"action": "recording_control", "operation": "record"}).encode(),
                                          headers={"Authorization": f"Bearer {ready['token']}", "Content-Type": "application/json"})
                        with urlopen(request, timeout=10) as response:
                            self.assertEqual(json.load(response)["recording_status"], "recording")
                    process.send_signal(signal.SIGTERM)
                    process.wait(timeout=10)
                    self.assertEqual(process.returncode, 0, diagnostics.read_text())
                    diagnostic_log = Path(ready["diagnostic_log"])
                    self.assertEqual(diagnostic_log.parent, Path(ready["data_directory"])/"diagnostics")
                    self.assertTrue(diagnostic_log.name.endswith(".backend.log"))
                    self.assertTrue(diagnostic_log.exists())
                    self.assertNotIn("Traceback", diagnostics.read_text())
                    sessions = list((Path(tmp)/"logs").glob("*"))
                    if not record:
                        self.assertEqual(sessions, [])
                        return
                    self.assertEqual(len(sessions), 1)
                    paths = list(sessions[0].iterdir())
                    self.assertEqual({path.suffix for path in paths}, {".mcap", ".rrd", ".jsonl"})
                    with next(path for path in paths if path.suffix == ".mcap").open("rb") as handle:
                        messages = list(make_reader(handle, validate_crcs=True).iter_messages())
                        self.assertTrue(all(channel.topic == "/input/JOYSTICK" for _, channel, _ in messages))
                    verify_rrd(next(path for path in paths if path.suffix == ".rrd"))
                    self.assertNotIn("Traceback", diagnostics.read_text())
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    process.stdin.close()
                    process.stdout.close()
                    sink.disconnect()
