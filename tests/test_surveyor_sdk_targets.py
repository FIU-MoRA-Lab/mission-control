"""Convenient SDK calls retain native Surveyor units and NMEA modes."""
import unittest
from unittest.mock import Mock, patch

import test_surveyor_api as api
from test_surveyor_controller import frame
from boats.surveyor.backend.sdk import Control, MissionControl


class TargetTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.control = Control(self.client, dict(id="scope", lease_s=.75))

    def test_shared_axes_and_thrusters_use_normalized_inputs(self):
        self.control.set(throttle=.2, steering=-.05)
        self.client._command.assert_called_with("thruster", id="scope", thrust=20, thrust_diff=-5)
        both = Control(self.client, dict(id="scope", lease_s=.75), kind="thrusters")
        both.set(left=.6, right=.2)
        self.client._command.assert_called_with("thruster", id="scope", thrust=40, thrust_diff=20)

    def test_ambiguous_or_invalid_normalized_inputs_send_nothing(self):
        for target in [dict(throttle=.2), dict(throttle=True, steering=0),
                       dict(throttle=1.1, steering=0), dict(left=1, right=0),
                       dict(throttle=.2, steering=0, thrust_pct=10)]:
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.control.set(**target)
        self.client._command.assert_not_called()

    def test_shared_speed_uses_native_knots(self):
        with patch.object(self.control, "hold") as hold:
            self.control.move(speed_mps=1, heading_deg=90, duration_s=3)
            self.assertAlmostEqual(hold.call_args.kwargs["speed_knots"], 3600 / 1852)
            with self.assertRaises(ValueError):
                self.control.move(speed_mps=1, speed_knots=1, heading_deg=90, duration_s=3)
            hold.assert_called_once()

    def test_shared_waypoint_uses_operator_recovery_and_thrust(self):
        from backend.sdk import Waypoint

        self.client.state.return_value = {"recovery_point": {"lat": 25, "lon": -80},
                                          "mission_throttle_pct": 15}
        with patch.object(self.control, "upload_route") as upload:
            self.control.go_to(Waypoint(25.001, -80))
            route = upload.call_args.args[0]
            self.assertEqual((route.recovery_point.lat, route.recovery_point.lon), (25, -80))
            self.assertEqual(route.throttle_pct, 15)
            self.client.state.return_value = {}
            with self.assertRaisesRegex(ValueError, "recovery point"):
                self.control.go_to(Waypoint(25.001, -80))
            upload.assert_called_once()

    def test_simulation_cannot_acquire_live_surveyor_control(self):
        with self.assertRaises(ValueError):
            MissionControl.control(self.client, mode="simulation")
        self.client._command.assert_not_called()

    def test_set_uses_native_actions_and_units(self):
        for target, action, data in [
            (dict(thrust_pct=20), "thruster", dict(thrust=20, thrust_diff=0)),
            (dict(thrust_pct=20, thrust_diff_pct=-5), "thruster", dict(thrust=20, thrust_diff=-5)),
            (dict(thrust_pct=30, heading_deg=90), "heading", dict(thrust=30, degrees=90)),
            (dict(speed_knots=1.5, heading_deg=180), "speed", dict(speed_knots=1.5, degrees=180)),
        ]:
            with self.subTest(target=target):
                result = self.control.set(**target)
                self.client._command.assert_called_with(action, id="scope", **data)
                self.assertIs(result, self.client._command.return_value)

    def test_invalid_combinations_send_nothing(self):
        for target in [{}, dict(heading_deg=90), dict(speed_knots=1),
                       dict(thrust_pct=20, thrust_diff_pct=0, heading_deg=90),
                       dict(thrust_pct=20, speed_knots=1, heading_deg=90)]:
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.control.set(**target)
        self.client._command.assert_not_called()

    def test_hold_repeats_at_default_20hz_then_stops(self):
        now = [0.0]
        sends = []
        self.client._command.side_effect = lambda action, **data: sends.append((action, now[0]))
        with patch("boats.surveyor.backend.sdk.client.time.monotonic", side_effect=lambda: now[0]), \
             patch("boats.surveyor.backend.sdk.client.time.sleep", side_effect=lambda delay: now.__setitem__(0, now[0] + delay)):
            self.control.hold(.16, thrust_pct=20, heading_deg=90)
        actions = [call.args[0] for call in self.client._command.call_args_list]
        self.assertEqual(actions[0], "heading")
        self.assertEqual(actions.count("heading"), 4)
        self.assertNotIn("renew", actions)
        self.assertEqual(actions[-1], "standby")
        for (_, stamp), expected in zip(sends, [0, .05, .10, .15, .16], strict=True):
            self.assertAlmostEqual(stamp, expected)

    def test_stream_paces_changing_targets_without_replaying_missed_ticks(self):
        now = [0.0]
        sends = []
        samples = []
        def targets():
            for x in range(4):
                samples.append(now[0])
                yield dict(thrust_pct=x, thrust_diff_pct=-x)
        def command(action, **data):
            sends.append((action, now[0], data))
            if action == "thruster" and len(sends) == 2:
                now[0] += .12
        self.client._command.side_effect = command
        with patch("boats.surveyor.backend.sdk.client.time.monotonic", side_effect=lambda: now[0]), \
             patch("boats.surveyor.backend.sdk.client.time.sleep", side_effect=lambda delay: now.__setitem__(0, now[0] + delay)):
            self.control.stream(targets())
        for (_, stamp, _), expected in zip(sends, [0, .05, .17, .22, .27], strict=True):
            self.assertAlmostEqual(stamp, expected)
        self.assertEqual(samples, [stamp for action, stamp, _ in sends if action == "thruster"])
        self.assertEqual([data["thrust"] for action, _, data in sends if action == "thruster"], [0, 1, 2, 3])
        self.assertEqual(sends[-1][0], "standby")

    def test_empty_stream_and_invalid_rate_do_not_touch_active_command(self):
        self.assertIsNone(self.control.stream([]))
        for rate in [True, 0, -1, float("nan"), float("inf"), 1, 5e-324]:
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                self.control.hold(1, rate_hz=rate, thrust_pct=20)
        self.client._command.assert_not_called()

    def test_stream_iterator_failure_requests_standby_without_retrying_target(self):
        def targets():
            yield dict(thrust_pct=10)
            raise RuntimeError("input failed")
        with self.assertRaisesRegex(RuntimeError, "input failed"):
            self.control.stream(targets())
        self.assertEqual([call.args[0] for call in self.client._command.call_args_list], ["thruster", "standby"])

    def test_failed_target_is_not_retried_and_cleanup_preserves_error(self):
        self.client._command.side_effect = [{}, RuntimeError("uncertain target"), RuntimeError("standby failed")]
        with patch("boats.surveyor.backend.sdk.client.time.sleep"), \
             self.assertRaisesRegex(RuntimeError, "uncertain target") as caught:
            self.control.stream([dict(thrust_pct=10), dict(thrust_pct=20)])
        self.assertEqual([call.args[0] for call in self.client._command.call_args_list], ["thruster", "thruster", "standby"])
        self.assertTrue(any("standby failed" in note for note in caught.exception.__notes__))

    def test_invalid_duration_does_not_touch_the_active_command(self):
        for duration in [True, 0, -1, float("nan"), float("inf"), 86401]:
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                self.control.hold(duration, thrust_pct=20, heading_deg=90)
        self.client._command.assert_not_called()

    def test_interruption_requests_standby_and_preserves_original_error(self):
        with patch("boats.surveyor.backend.sdk.client.time.sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.control.hold(1, thrust_pct=20, thrust_diff_pct=0)
        self.client._command.assert_called_with("standby", id="scope")

    def test_move_delegates_native_targets_and_stop_is_scoped(self):
        with patch.object(self.control, "hold") as hold:
            self.control.move(speed_knots=1.2, heading_deg=90, duration_s=5)
            hold.assert_called_once_with(5, rate_hz=20.0, heading_deg=90, speed_knots=1.2, thrust_pct=None)
        self.control.stop()
        self.client._command.assert_called_with("standby", id="scope")
        self.assertFalse(self.control.released)


class NativeHttpTests(unittest.TestCase):
    setUp = api.SurveyorHttpTests.setUp
    tearDown = api.SurveyorHttpTests.tearDown

    def test_shared_inputs_reach_the_controller_and_return_to_standby(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0000,N,08022.5000,W,1"))
        with MissionControl(self.url, "test-token") as mc:
            with mc.control(mode="live") as drive:
                drive.set(throttle=.2, steering=-.05)
                drive.move(speed_mps=1852 / 3600, heading_deg=90, duration_s=.01)
            with mc.control(kind="thrusters") as drive:
                drive.hold(.01, left=.3, right=.1)
        self.assertEqual(self.transport.sent, [
            "PSEAC,T,0,20,-5,", "PSEAC,G,90,1.0,,", "PSEAC,L,0,0,0,",
            "PSEAC,T,0,20,10,", "PSEAC,L,0,0,0,",
        ])

    def test_sdk_stream_continues_when_recording_fails(self):
        self.controller.recorder = Mock(error="disk full")
        self.controller.recorder.record.side_effect = OSError("disk full")
        with MissionControl(self.url, "test-token") as mc:
            with mc.control() as control:
                control.stream(dict(thrust_pct=x, thrust_diff_pct=0) for x in [10, 20, 30])
                self.assertFalse(mc.state()["stop_latched"])
                self.assertIn("disk full", mc.state()["recording_error"])
        self.assertEqual(self.transport.sent, [
            "PSEAC,T,0,10,0,", "PSEAC,T,0,20,0,", "PSEAC,T,0,30,0,", "PSEAC,L,0,0,0,",
        ])

    def test_sdk_stream_emits_native_targets_and_stops_through_http(self):
        with MissionControl(self.url, "test-token") as mc:
            with mc.control() as control:
                control.stream(dict(thrust_pct=x, thrust_diff_pct=-x) for x in [10, 20, 30])
        self.assertEqual(self.transport.sent, [
            "PSEAC,T,0,10,-10,", "PSEAC,T,0,20,-20,", "PSEAC,T,0,30,-30,", "PSEAC,L,0,0,0,",
        ])

    def test_sdk_targets_emit_native_nmea(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0000,N,08022.5000,W,1"))
        with MissionControl(self.url, "test-token") as mc:
            with mc.control() as control:
                control.set(thrust_pct=20, thrust_diff_pct=-5)
                control.set(thrust_pct=30, heading_deg=90)
                control.move(speed_knots=1.5, heading_deg=180, duration_s=.02)
                control.hold(.02, thrust_pct=25, heading_deg=270)
        self.assertEqual(self.transport.sent, [
            "PSEAC,T,0,20,-5,", "PSEAC,C,90,30,,", "PSEAC,G,180,1.5,,",
            "PSEAC,L,0,0,0,", "PSEAC,C,270,25,,", "PSEAC,L,0,0,0,",
        ])


if __name__ == "__main__":
    unittest.main()
