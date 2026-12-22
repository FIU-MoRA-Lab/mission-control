"""Automatic experiment recording with a paused workspace and a fake boat."""
import json
from pathlib import Path
import queue
import tempfile
from control_fixtures import mission_geometry
import unittest
from unittest.mock import patch

from boats.surveyor.backend.bridge.runtime import SurveyorBackend
from boats.surveyor.backend.controller import SurveyorController
from boats.surveyor.backend.controller.missions import Route, Waypoint
from boats.surveyor.backend.recording import SurveyorRecorder
from boats.surveyor.backend.sdk import MissionControl
from test_surveyor_controller import ScriptedTransport, STATUS, frame


class ExperimentRecordingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.log_root = patch("boats.surveyor.backend.bridge.runtime.log_directory", return_value=self.root)
        self.log_root.start()
        self.addCleanup(self.log_root.stop)
        self.recorder = SurveyorRecorder(self.root / "manual.jsonl")
        self.recorder.open(defer_files=True)
        self.transport = ScriptedTransport()
        self.controller = SurveyorController(transport=self.transport, allow_commands=True, recorder=self.recorder)
        self.controller.mission_geometry = mission_geometry()
        self.backend = SurveyorBackend(self.controller)
        self.addCleanup(self.backend.close)
        self.controller.connect()
        self.controller.accept_sentence(STATUS)
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0000,N,08022.5000,W,1"))
        self.mc = object.__new__(MissionControl)
        self.mc._controls = set()
        self.mc.state = self.backend.state
        self.mc._command = lambda action, **data: self.backend.command(action, data)

    def test_shared_record_context_exposes_run_directory(self):
        with self.mc.record("shared") as run:
            self.assertEqual(run.directory.name, run.id)
            self.assertTrue(self.recorder.recording)
        self.assertEqual(json.loads((run.directory / "manifest.json").read_text())["status"], "completed")

    def test_paused_manual_recording_gets_independent_batch_with_mission_events(self):
        self.assertFalse(self.recorder.recording)
        directories = []
        for _ in range(2):
            # Refresh status before acquiring a lease after creating visualization.
            self.controller.accept_sentence(STATUS)
            with self.mc.recording_batch("straight-25") as info:
                directories.append(info["directory"])
                self.assertTrue(self.recorder.recording)
                with self.mc.control() as control:
                    plan = Route((Waypoint(25.75, -80.375),), Waypoint(25.75, -80.375), 25)
                    mission = control.upload_route(plan)
                    self.assertEqual(mission.status()["status"], "uploading")
                    mission.cancel()
            self.assertFalse(self.recorder.recording)
            directory = Path(info["directory"])
            for filename in ("events.jsonl", "events.mcap", "events.rrd", "manifest.json"):
                self.assertGreater((directory / filename).stat().st_size, 0)
            events = [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]
            names = [event["event"] for event in events]
            for name in ("experiment_started", "control_acquired", "mission_created", "control_released", "experiment_finished"):
                self.assertIn(name, names)
            self.assertEqual(json.loads((directory / "manifest.json").read_text())["status"], "completed")
        self.assertNotEqual(*directories)

    def test_failure_or_interrupt_saves_result_and_releases_control(self):
        for failure in (RuntimeError("GPS lost"), KeyboardInterrupt()):
            self.controller.accept_sentence(STATUS)
            with self.assertRaises(type(failure)):
                with self.mc.recording_batch("spin") as info:
                    with self.mc.control():
                        raise failure
            self.assertIsNone(self.backend._owner)
            manifest = json.loads((Path(info["directory"]) / "manifest.json").read_text())
            self.assertEqual(manifest["status"], "interrupted" if isinstance(failure, KeyboardInterrupt) else "failed")
            self.assertTrue((Path(info["directory"]) / "events.jsonl").exists())

    def test_failed_batch_recorder_reports_failure_without_blocking_control(self):
        with self.assertRaisesRegex(RuntimeError, "recording failed"):
            with self.mc.recording_batch("spin"):
                batch = self.backend._recording_batch[1]
                with patch.object(batch._queue, "put_nowait", side_effect=queue.Full):
                    self.assertFalse(self.recorder.record("failure"))
                with self.mc.control() as control:
                    control.set_thruster_mode(10, 0)
                    control.renew()
                    self.backend._tick()
                    self.assertFalse(self.controller.snapshot()["stop_latched"])
                    self.assertIn("Full", self.controller.snapshot()["recording_error"])
        self.assertEqual(self.transport.sent, ["PSEAC,T,0,10,0,", "PSEAC,L,0,0,0,"])

    def test_batch_creation_failure_detaches_sink_and_leaves_control_available(self):
        with patch("boats.surveyor.backend.visualization.SurveyorVisualization", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                with self.mc.recording_batch("spin"):
                    self.fail("Should not start experiment")
        self.assertIsNone(self.backend._recording_batch)
        self.assertIsNone(self.recorder._batch)
        self.assertEqual(self.transport.sent, [])
        with self.mc.control() as control:
            control.set_thruster_mode(10, 0)
        self.assertEqual(self.transport.sent, ["PSEAC,T,0,10,0,", "PSEAC,L,0,0,0,"])

    def test_batch_camera_media_is_saved_even_when_manual_recording_paused(self):
        batch = SurveyorRecorder(self.root / "camera-batch" / "events.jsonl")
        batch.open()
        batch.set_recording(True)
        self.recorder.set_batch(batch)
        try:
            self.assertTrue(self.recorder.record_camera_frame(b"jpeg", acquired_ns=123, sequence=1))
        finally:
            self.recorder.set_batch(None)
            batch.close()
        events = [json.loads(line) for line in batch.output_path.read_text().splitlines()]
        self.assertEqual(len(events), 1)
        self.assertEqual((batch.output_path.parent / events[0]["data"]["path"]).read_bytes(), b"jpeg")

    def test_manual_pause_drains_queue_and_keeps_batch_recording(self):
        batch = SurveyorRecorder(self.root / "pause-batch.jsonl")
        batch.open()
        batch.set_recording(True)
        self.recorder.set_batch(batch)
        try:
            self.recorder.set_recording(True)
            self.assertTrue(self.recorder.record("before_pause"))
            self.recorder.set_recording(False)
            self.assertTrue(self.recorder.record("after_pause"))
        finally:
            self.recorder.set_batch(None)
            batch.close()
        events = [json.loads(line)["event"] for line in batch.output_path.read_text().splitlines()]
        self.assertEqual(events, ["before_pause", "after_pause"])


if __name__ == "__main__":
    unittest.main()
