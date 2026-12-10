"""Output caps survive restarts and require confirmed vehicle parameter echoes."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pymavlink import mavutil
from boats.bluerobotics.backend.controller.thruster_limits import ThrusterLimits, endpoints


class ThrusterLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path_patch = patch("boats.bluerobotics.backend.controller.thruster_limits.data_directory", return_value=Path(self.temp.name))
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.vehicle = {"MOT_PWM_TYPE": 0}
        for channel, function in ((1, 73), (3, 74)):
            self.vehicle.update({f"SERVO{channel}_{field}": value for field, value in
                                 dict(FUNCTION=function, MIN=1100, TRIM=1500, MAX=1900,
                                      REVERSED=int(channel == 3)).items()})
        self.original = dict(self.vehicle)
        self.sent = []
        self.controller = SimpleNamespace(
            connected=True, running=True, master=SimpleNamespace(target_system=1),
            connection_str="test", autopilot_component=1,
            autopilot_type=mavutil.mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA,
            is_armed=False, _confirmed_armed=False, mission_started=False,
            is_uploading_mission=False, is_starting_mission=False,
            _mav_send_lock=threading.RLock(), _control_parameters={},
            check_vehicle_link=lambda: self.controller.connected,
            set_status_msg=lambda *a, **kw: None,
            transport=SimpleNamespace(send=self.send))
        self.limits = ThrusterLimits(self.controller)

    def send(self, kind, system, component, name, *args):
        key = name.decode()
        self.sent.append((kind, key, args))
        if kind == "param_set":
            self.vehicle[key] = args[0]
        self.controller._control_parameters[key] = (self.vehicle[key], time.monotonic())

    def run_limits(self, percentages=None):
        self.limits.start(percentages)
        self.limits.worker.join(2)
        self.assertFalse(self.limits.busy)
        return self.limits.state()

    def test_independent_scaling_neutral_reverse_and_restore_across_restart(self):
        state = self.run_limits({"left": 100, "right": 88})
        self.assertTrue(state["ready"], state["status"])
        self.assertEqual(self.vehicle["SERVO1_MAX"], 1900)
        self.assertEqual(self.vehicle["SERVO3_MIN"], 1148)
        self.assertEqual(self.vehicle["SERVO3_MAX"], 1852)
        self.assertEqual(self.vehicle["SERVO3_TRIM"], 1500)
        self.assertEqual(state["sides"]["right"]["percent"], 88)
        self.limits = ThrusterLimits(self.controller)
        self.assertEqual(self.run_limits()["sides"]["right"]["percent"], 88)
        self.run_limits({"left": 0, "right": 50})
        self.assertEqual(self.vehicle["SERVO1_MIN"], 1500)
        self.assertEqual(self.vehicle["SERVO1_MAX"], 1500)
        self.assertEqual(self.vehicle["SERVO3_MAX"], 1700)
        self.run_limits({"left": 100, "right": 100})
        self.assertEqual(self.vehicle, self.original)

    def test_uses_confirmed_function_mapping_including_swapped_channels(self):
        self.vehicle["SERVO1_FUNCTION"], self.vehicle["SERVO3_FUNCTION"] = 74, 73
        state = self.run_limits({"left": 75, "right": 100})
        self.assertTrue(state["ready"], state["status"])
        self.assertEqual(state["sides"]["left"]["channel"], 3)
        self.assertEqual(self.vehicle["SERVO3_MAX"], 1800)
        self.assertEqual(self.vehicle["SERVO1_MAX"], 1900)

    def test_invalid_inputs_armed_disconnected_and_unsupported_output_never_write(self):
        for value in (-1, 101, True, float("nan"), 1.5, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.limits.start({"left": value, "right": 100})
        for key in ("is_armed", "_confirmed_armed", "mission_started", "is_uploading_mission", "is_starting_mission"):
            setattr(self.controller, key, True)
            with self.assertRaises(ValueError): self.limits.start()
            setattr(self.controller, key, False)
        self.controller.connected = False
        with self.assertRaises(ValueError): self.limits.start()
        self.controller.connected = True
        self.vehicle["MOT_PWM_TYPE"] = 5
        self.assertFalse(self.run_limits({"left": 50, "right": 50})["ready"])
        self.assertFalse(any(call[0] == "param_set" for call in self.sent))

    def test_external_calibration_change_is_not_silently_overwritten(self):
        self.run_limits({"left": 80, "right": 100})
        self.vehicle["SERVO1_TRIM"] = 1520
        self.sent.clear()
        state = self.run_limits({"left": 100, "right": 100})
        self.assertFalse(state["ready"])
        self.assertIn("calibration changed", state["status"])
        self.assertFalse(any(call[0] == "param_set" for call in self.sent))

    def test_partial_writes_can_be_read_and_restored(self):
        self.run_limits({"left": 80, "right": 100})
        exchange = self.limits._exchange
        def fail_partway(expected=None):
            if expected is None: return exchange()
            key = next(iter(expected))
            self.vehicle[key] = expected[key]
            raise ValueError("Vehicle did not confirm remaining writes")
        with patch.object(self.limits, "_exchange", side_effect=fail_partway):
            self.assertFalse(self.run_limits({"left": 70, "right": 90})["ready"])
        self.limits = ThrusterLimits(self.controller)
        self.assertTrue(self.run_limits()["ready"])
        self.assertIsNone(self.limits.state()["sides"]["left"]["percent"])
        self.assertTrue(self.run_limits({"left": 100, "right": 100})["ready"])
        self.assertEqual(self.vehicle, self.original)

    def test_stale_cache_cannot_confirm_rejected_write(self):
        # Advance the deadline without slowing this test down.
        self.controller._control_parameters = {key: (value, 0) for key, value in self.vehicle.items()}
        self.controller.transport.send = lambda *args: None
        clock = iter([10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20])
        with patch("boats.bluerobotics.backend.controller.thruster_limits.time.monotonic", side_effect=lambda: next(clock)):
            with self.assertRaisesRegex(ValueError, "did not confirm"):
                self.limits._exchange({"SERVO1_MAX": 1900})

    def test_baseline_is_saved_before_first_write(self):
        original_send = self.controller.transport.send
        def send(kind, *args):
            if kind == "param_set":
                files = list(Path(self.temp.name).rglob("*.json"))
                self.assertEqual(len(files), 1)
                self.assertEqual(json.loads(files[0].read_text())["baseline"], self.original)
            original_send(kind, *args)
        self.controller.transport.send = send
        self.assertTrue(self.run_limits({"left": 75, "right": 100})["ready"])

    def test_nonstandard_trim_and_asymmetric_baseline(self):
        self.assertEqual(endpoints({"SERVO1_MIN": 1050, "SERVO1_TRIM": 1490, "SERVO1_MAX": 1950}, 1, 50),
                         {"SERVO1_MIN": 1270, "SERVO1_MAX": 1720})

    def test_runtime_routes_commands_and_blocks_driving_during_confirmation(self):
        from boats.bluerobotics.backend.controller.runtime import ControllerRuntime
        from boats.bluerobotics.backend.controller.vehicle_control import VehicleController
        from boats.bluerobotics.backend.logger.session_recorder import SessionRecorder
        controller = VehicleController(recorder=SessionRecorder(auto_path=False, formats=("mcap",)))
        runtime = ControllerRuntime(controller, SimpleNamespace(last_error=""), inputs=False)
        with patch.object(controller.thruster_limits, "start") as start:
            self.assertEqual(runtime.command("thruster_limits_read", {}), {"ok": True})
            start.assert_called_once_with(None)
            runtime.command("thruster_limits_apply", {"left": 100, "right": 88})
            start.assert_called_with({"left": 100, "right": 88})
        controller.thruster_limits.busy = True
        for action, data in (("arm", {}), ("manual", {}), ("upload", {}),
                             ("start", {}), ("manual_active", {"active": True}),
                             ("sdk", {"operation": "acquire"})):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "confirmation"):
                runtime.command(action, data)
        self.assertFalse(controller.set_arm(True))
        with self.assertRaisesRegex(ValueError, "confirmation"):
            runtime.programmatic.acquire({"mode": "simulation"})
        self.assertEqual(runtime.command("manual_active", {"active": False}), {"ok": True})

    def test_link_loss_during_apply_does_not_report_confirmation(self):
        original_send = self.controller.transport.send
        def send(kind, *args):
            original_send(kind, *args)
            if kind == "param_set": self.controller.connected = False
        self.controller.transport.send = send
        state = self.run_limits({"left": 80, "right": 100})
        self.assertFalse(state["ready"])
        self.assertIn("fresh vehicle link", state["status"])


if __name__ == "__main__":
    unittest.main()
