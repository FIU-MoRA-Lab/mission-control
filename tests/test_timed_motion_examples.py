"""Run timed examples through the no-GPS backend with mocked motor transport."""
from contextlib import contextmanager
import time
from types import SimpleNamespace
from control_fixtures import input_parameters
import unittest
from unittest.mock import MagicMock, patch

from boats.bluerobotics.backend.batch import discover, with_seconds, main
from boats.bluerobotics.backend.application.runtime import ApplicationRuntime
from boats.bluerobotics.backend.vehicle.vehicle import Vehicle
from boats.bluerobotics.paths import ROOT


class TimedMotionTests(unittest.TestCase):
    def setUp(self):
        self.now = time.monotonic()
        clock = patch("boats.bluerobotics.backend.execution.engine.time.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        with patch("boats.bluerobotics.backend.mavlink.transport.SessionRecorder"):
            self.vehicle = Vehicle()
            self.vehicle._control_parameters = input_parameters()
        self.vehicle.connected = True
        self.vehicle.mode_str = self.vehicle._confirmed_mode = "MANUAL"
        self.vehicle._last_vehicle_heartbeat = time.monotonic()
        self.vehicle.master = SimpleNamespace(target_system=1, target_component=1)
        self.runtime = ApplicationRuntime(self.vehicle, SimpleNamespace(last_error=None), inputs=False)
        self.runtime.testing_without_gps = True
        self.service = self.runtime.execution
        self.transport = patch.object(self.vehicle.transport, "send")
        self.send = self.transport.start()
        self.addCleanup(self.transport.stop)
        self.entries = discover([ROOT / "boats/bluerobotics/experiments/motion_timed"])

    def tearDown(self):
        self.service.takeover("Test cleanup")

    def client(self, fail=False):
        test = self

        class Client:
            elapsed = 0
            segments = 0
            testing_without_gps = True

            @contextmanager
            def armed_manual(self):
                test.vehicle._confirmed_armed = True
                try:
                    yield self
                finally:
                    test.vehicle._confirmed_armed = False

            @contextmanager
            def control(self):
                test.now += .31
                test.vehicle._last_vehicle_heartbeat = test.now
                test.vehicle._control_parameters = input_parameters(test.now)
                test.service.tick()
                self.id = test.service.acquire({"mode": "live", "kind": "axes"})["id"]
                try:
                    yield self
                finally:
                    test.service.release()

            def execute(self, operation, **data):
                if fail:
                    raise RuntimeError("Injected input failure")
                getattr(test.service, operation)({"id": self.id, **data})
                profile = test.service.profile
                self.elapsed += profile.duration
                self.segments += 1
                # Advance backend time directly: no live vehicle and no wall-clock wait.
                for fraction in (0, .25, .5, .75, 1):
                    test.now = test.service.profile_started + fraction * profile.duration
                    test.vehicle._last_vehicle_heartbeat = test.now
                    test.vehicle._control_parameters = input_parameters(test.now)
                    test.service.tick()
                    test.assertTrue(test.service.busy)
                test.assertTrue(test.service.owner["profile_complete"])
                test.assertEqual(test.service.target["throttle"], 0)
                test.assertEqual(test.service.target["steering"], 0)

            def pulse(self, seconds, **target):
                self.execute("pulse", duration_s=seconds, target=target)

            def play(self, frames):
                self.execute("play", keyframes=frames)

        return Client()

    def test_all_ten_cases_finish_without_gps_and_neutralize(self):
        self.assertEqual(len(self.entries), 10)
        self.assertEqual((self.vehicle.lat, self.vehicle.lon), (0, 0))
        for entry in self.entries:
            with self.subTest(case=entry.name):
                client = self.client()
                entry.function(client)
                expected = {"01_acceleration": 20, "04_zigzag": 40}.get(entry.path.stem, 10)
                self.assertEqual(client.elapsed, expected)
                self.assertEqual(client.segments, 4 if entry.path.stem == "04_zigzag" else 1)
                self.assertFalse(self.service.busy)
                self.assertFalse(self.vehicle._confirmed_armed)
                self.send.assert_called_with("manual_control", 1, 0, 0, 0, 0, 0)

    def test_failed_inputs_release_and_disarm_every_case(self):
        for entry in self.entries:
            with self.subTest(case=entry.name):
                with self.assertRaisesRegex(RuntimeError, "Injected input failure"):
                    entry.function(self.client(fail=True))
                self.assertFalse(self.service.busy)
                self.assertFalse(self.vehicle._confirmed_armed)
                self.send.assert_called_with("manual_control", 1, 0, 0, 0, 0, 0)

    def test_duration_override_runs_each_case_for_ten_seconds(self):
        for entry in with_seconds(self.entries, 10):
            with self.subTest(case=entry.name):
                client = self.client()
                entry.function(client)
                self.assertEqual(client.elapsed, 10)
                self.assertFalse(self.vehicle._confirmed_armed)
                self.assertFalse(self.service.busy)

    def test_ramp_halves_and_zigzag_legs_share_total_duration(self):
        for entry in with_seconds(self.entries, 10):
            client = MagicMock(testing_without_gps=False)
            control = client.control.return_value.__enter__.return_value
            entry.function(client)
            if entry.name == "timed-acceleration":
                frames = control.play.call_args.args[0]
                self.assertEqual([at for at, _ in frames], [0, 5, 10])
                self.assertEqual([target["throttle"] for _, target in frames], [0, 1, 0])
            elif entry.name == "timed-zigzag":
                self.assertEqual([c.args[0] for c in control.pulse.call_args_list], [2.5] * 4)
                self.assertEqual([c.kwargs["steering"] for c in control.pulse.call_args_list], [-.25, .25, -.25, .25])
            else:
                self.assertEqual(control.pulse.call_args.args, (10,))

    def test_invalid_durations_are_rejected_before_arming(self):
        for entry in self.entries:
            for seconds in (0, -1, float("nan"), float("inf"), 3601, 60):
                with self.subTest(case=entry.name, seconds=seconds):
                    client = MagicMock(testing_without_gps=True)
                    with self.assertRaises(ValueError):
                        entry.function(client, seconds=seconds)
                    client.armed_manual.assert_not_called()

    def test_cli_rejects_invalid_duration_before_connecting(self):
        path = str(ROOT / "boats/bluerobotics/experiments/motion_timed")
        for seconds in ("0", "-1", "nan", "inf", "3601"):
            with patch("boats.bluerobotics.backend.batch.backend_session") as backend:
                with self.assertRaises(SystemExit):
                    main([path, "--seconds", seconds])
                backend.assert_not_called()

    def test_seconds_does_not_silently_apply_to_unsupported_experiments(self):
        entries = discover([ROOT / "boats/bluerobotics/experiments/testing"])
        with self.assertRaisesRegex(ValueError, "does not support --seconds"):
            with_seconds(entries, 10)


if __name__ == "__main__":
    unittest.main()
