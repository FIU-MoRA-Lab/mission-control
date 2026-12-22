"""Exercise the same vehicle runtime over both transports, with no physical vehicle."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

from backend.ros.mavlink import MavlinkSession
from boats.bluerobotics.backend.application.runtime import ApplicationRuntime
from boats.bluerobotics.backend.vehicle.vehicle import Vehicle


class MavlinkParityTests(unittest.TestCase):
    def setUp(self):
        self.vehicle = Vehicle(recorder=Mock())
        self.runtime = ApplicationRuntime(self.vehicle, Mock(), inputs=False)
        self.runtime.execution_mode = "live"
        self.vehicle.master = SimpleNamespace(target_system=1, target_component=1)
        self.vehicle.connected = True
        self.vehicle._last_vehicle_heartbeat = time.monotonic()
        self.vehicle.mode_str = self.vehicle._confirmed_mode = "MANUAL"
        self.vehicle.transport.send = Mock()
        self.ros = MavlinkSession(self.runtime)

    def test_arm_and_disarm_use_same_handler(self):
        for dispatch in (self.runtime.command, self.ros.command):
            dispatch("arm", {})
            self.assertEqual(self.vehicle.transport.send.call_args.args[5:7], (1.0, 0.0))
            self.assertFalse(self.vehicle.confirmed_armed)
            dispatch("disarm", {})
            self.assertEqual(self.vehicle.transport.send.call_args.args[5:7], (0.0, 0.0))
            self.assertFalse(self.runtime.manual.active)

    def test_stale_link_and_kill_switch(self):
        self.vehicle._last_vehicle_heartbeat = time.monotonic() - 60
        with self.assertRaises(ValueError):
            self.ros.command("arm", {})
        self.vehicle.emergency_stopped = True
        with self.assertRaisesRegex(ValueError, "Kill switch"):
            self.ros.command("arm", {})
        self.vehicle.transport.send.assert_not_called()

    def test_shared_mode_and_unknown_command(self):
        with patch.object(self.vehicle, "set_mode", return_value=True) as mode:
            self.ros.command("mode", {"mode": "HOLD"})
            mode.assert_called_once_with("HOLD")
        with self.assertRaisesRegex(ValueError, "Unknown command"):
            self.ros.command("bogus", {})
        with self.assertRaisesRegex(ValueError, "joystick-only"):
            self.ros.command("manual_axes", {})

    def test_file_requests_do_not_use_remote_path(self):
        with TemporaryDirectory() as folder:
            target = Path(folder)/"test.geojson"
            result = self.ros.command("export_lake", {"path": str(target)})
            self.assertIn("FeatureCollection", result["content"])
            self.assertFalse(target.exists())
            with self.assertRaises(ValueError):
                self.ros.command("load", {"path": str(target)})

    def test_old_or_replayed_samples_cannot_renew_lease(self):
        data = dict(owner="a"*32, throttle=12, yaw=0)
        with patch("backend.ros.mavlink.time.monotonic", return_value=10):
            data.update(self.ros.input(data))
            self.ros.input(data)
            self.assertEqual(self.runtime._last_gamepad, 10)
        with patch("backend.ros.mavlink.time.monotonic", return_value=10.1):
            data.update(self.ros.input(data))
            self.assertEqual(self.runtime._last_gamepad, 10)
        with patch("backend.ros.mavlink.time.monotonic", return_value=11):
            self.ros.input(data)
            self.assertEqual(self.runtime._last_gamepad, 10)
            with self.assertRaisesRegex(ValueError, "fresh input"):
                self.ros.command("manual", data)

    def test_desktop_mission_round_trip(self):
        from backend.ros.workspace import RosWorkspace
        desktop = RosWorkspace.__new__(RosWorkspace)
        desktop._remote = Mock()
        desktop._remote.request.side_effect = lambda path, body: self.ros.command(body["action"], body)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "route.geojson"
            desktop.command("add_waypoint", dict(lat=25.71, lon=-80.35))
            desktop.command("save", dict(path=str(path)))
            self.assertIn("FeatureCollection", path.read_text())
            desktop.command("clear", {})
            desktop.command("load", dict(path=str(path)))
            self.assertEqual(self.vehicle.waypoints[0]["lat"], 25.71)
            for call in desktop._remote.request.call_args_list:
                self.assertNotIn("path", call.args[1])

    def test_desktop_does_not_forward_recording_paths(self):
        from backend.ros.workspace import RosWorkspace
        desktop = RosWorkspace.__new__(RosWorkspace)
        desktop._remote = Mock()
        desktop._latest = {"commands_enabled": False}
        import threading
        desktop._replay_lock = threading.Lock()
        with self.assertRaisesRegex(ValueError, "MCAP or RRD"):
            desktop.command("load_recording", {"path": "not-a-recording.txt"})
        desktop._remote.request.assert_not_called()

    def test_desktop_joystick_relay_honors_stop_and_reports_rejection(self):
        from backend.ros.workspace import RosWorkspace
        from boats.bluerobotics.backend.input.joystick import JoystickSample
        desktop = RosWorkspace.__new__(RosWorkspace)
        desktop._owner = "b" * 32
        desktop._latest = {"commands_enabled": True, "emergency_stopped": True}
        desktop._input_error = ""
        desktop.gamepad = Mock()
        desktop.gamepad.calibration.snapshot.return_value = {"pending": False}
        desktop._remote = Mock()
        desktop._remote.request.side_effect = lambda path, body: self.ros.command(body["action"], body)
        desktop._input_queue = Mock()
        desktop._input_queue.get.side_effect = lambda **kw: JoystickSample((120, -60, "GAMEPAD"))
        desktop._stop = Mock()

        def relay_pair():
            desktop._ui_poll = time.monotonic()
            desktop._stop.is_set.side_effect = [False, False, True]
            desktop._relay_input()

        relay_pair()
        desktop._remote.request.assert_not_called()
        desktop._latest["emergency_stopped"] = False
        self.vehicle.emergency_stopped = True
        relay_pair()
        self.assertIn("stop", desktop._input_error)
        self.vehicle.emergency_stopped = False
        relay_pair()
        self.assertEqual(desktop._input_error, "")
        self.assertFalse(self.runtime.manual.active)
        with patch.object(self.vehicle, "set_mode", return_value=True):
            desktop._controller_command("manual", {})
        relay_pair()
        self.assertEqual((self.runtime.manual.throttle, self.runtime.manual.yaw), (120, -60))
        self.runtime.expire_inputs(time.monotonic() + 1)
        self.assertFalse(self.runtime.manual.active)
        self.assertEqual(self.runtime.manual.throttle, 0)

    def test_blueboat_type_three_joystick_never_mixes_paddles(self):
        from control_fixtures import input_parameters
        self.vehicle._control_parameters = input_parameters(steer=3, low=1100, high=1900)
        data = dict(owner="x"*32, throttle=0, yaw=0)
        data.update(self.ros.input(data))
        data.update(self.ros.input(data))
        self.runtime.manual.active = True
        for t, y in [(100, 0), (-100, 0), (0, 100), (0, -100), (0, 0)]:
            data.update(self.ros.input(dict(data, throttle=t, yaw=y)))
            self.runtime.manual.send_tick()
            self.assertFalse(self.vehicle.emergency_stopped)
            self.assertFalse(self.vehicle.is_armed)
            output = self.vehicle.last_manual_send
            self.assertTrue(output["sent"])
            self.assertEqual((output["chan1_raw"], output["chan3_raw"]), (1500 + y*.4, 1500 + t*.4))
        self.vehicle._control_parameters = input_parameters(steer=99)
        self.assertFalse(self.vehicle.send_manual_control(10, 0))
        self.vehicle._control_parameters = input_parameters(steer=3, now=time.monotonic() - 60)
        self.assertFalse(self.vehicle.send_manual_control(10, 0))
