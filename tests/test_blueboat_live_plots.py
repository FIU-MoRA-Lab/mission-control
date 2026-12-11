"""Live charts keep receiving traffic while session recording is paused/saved."""
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from mcap.reader import make_reader
from pymavlink import mavutil
from rerun.chunk import RrdReader

from backend.mapping.tiles import RasterTiles
from boats.bluerobotics.backend.bridge.runtime import MissionBackend
from boats.bluerobotics.backend.controller.vehicle_control import VehicleController

ROOT = Path(__file__).resolve().parents[1]


class BlueboatLivePlotTests(unittest.TestCase):
    def test_live_traffic_and_snapshots_survive_pause_and_save_without_disk_samples(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "MISSION_CONTROL_DATA_DIR": tmp,
            "MISSION_CONTROL_VEHICLE_PROFILE": "blueboat",
        }):
            controller = VehicleController()
            backend = MissionBackend(controller, RasterTiles(ROOT / "assets/fiu-basemap", tmp),
                                     None, demo=True, inputs=False)
            viewer = Mock()
            speed_seen = threading.Event()
            snapshot_seen = threading.Event()

            def logged(path, *args, **kwargs):
                if path == "telemetry/speed": speed_seen.set()
                if path == "telemetry/manual/throttle": snapshot_seen.set()

            viewer.log.side_effect = logged
            backend.telemetry.stream.viewer = viewer
            backend.start()
            path = controller.recorder.output_path
            encoder = mavutil.mavlink.MAVLink(None, srcSystem=3, srcComponent=1)
            message = encoder.global_position_int_encode(
                1000, 257591000, -803716000, 2000, 0, 300, 400, 0, 9000)
            message.pack(encoder)
            try:
                self.assertFalse(controller.recorder.recording)
                self.assertTrue(snapshot_seen.wait(3), "Paused live snapshots never reached the viewer")
                for phase in ("initial", "record", "pause", "save"):
                    if phase != "initial":
                        backend.command("recording_control", {"operation": phase})
                    speed_seen.clear()
                    snapshot_seen.clear()
                    controller.recorder.log_message(message)
                    self.assertTrue(speed_seen.wait(3), f"No live vehicle sample during {phase}")
                    self.assertTrue(snapshot_seen.wait(3), f"No live snapshot during {phase}")
                    controller.recorder.flush()
                catalog = backend.state(refresh_ui=False)["field_catalog"]
                self.assertTrue(next(field for field in catalog
                                     if field["id"] == "/mavlink/GLOBAL_POSITION_INT/vx")["available"])
                # Saving must keep the live connection attached.
                viewer.disconnect.assert_not_called()
                backend.command("recording_control", {"operation": "record"})
                next_path = controller.recorder.output_path
                self.assertNotEqual(next_path, path)
                backend.telemetry.stream.viewer = viewer
                speed_seen.clear()
                controller.recorder.log_message(message)
                self.assertTrue(speed_seen.wait(3), "Restarted recording lost its live subscription")
                controller.recorder.flush()
            finally:
                backend.close()
            with path.open("rb") as handle:
                messages = list(make_reader(handle).iter_messages())
            self.assertEqual(len(messages), 1)
            samples = []
            reader = RrdReader(path.with_suffix(".rrd"))
            for chunk in reader.stream(store=reader.recordings()[0]):
                if chunk.entity_path == "/telemetry/speed":
                    samples.append(chunk.num_rows)
            self.assertEqual(sum(samples), 1)
            with next_path.open("rb") as handle:
                self.assertEqual(len(list(make_reader(handle).iter_messages())), 1)


if __name__ == "__main__":
    unittest.main()
