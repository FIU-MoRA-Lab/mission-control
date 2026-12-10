"""Midpoint ramp profile and supervised heading-mode execution, without a boat."""
import unittest
from unittest.mock import MagicMock, Mock, patch

from boats.surveyor.experiments.motion import motion, _acceleration as acceleration


class AccelerationTests(unittest.TestCase):
    def test_triangular_distance_profile(self):
        for progress, thrust in ((-1, 0), (0, 0), (.25, 50), (.5, 100), (.75, 50), (1, 0), (2, 0)):
            with self.subTest(progress=progress):
                self.assertAlmostEqual(acceleration.triangular_thrust(progress), thrust)

    def run_profile(self, *, fault=None, stuck=False, timeout=10):
        points, home, _ = motion.load_route(motion.DEFAULT_ROUTE)
        start, end = points
        fractions = [0, .25, .5, .75, .98, 1]
        index = [0]
        now = [0.0]
        mode = ["L"]
        stamps = [0]
        control = Mock(lease_s=.75)
        mc = Mock()
        headings = []

        def state():
            stamps[0] += 1
            f = fractions[index[0]]
            values = {"latitude_deg": start.latitude + (end.latitude - start.latitude) * f,
                      "longitude_deg": start.longitude + (end.longitude - start.longitude) * f}
            result = {"gps_ready": True, "commands_enabled": True, "values": values, "messages": {}}
            for kind, fields in (
                ("GPGGA", values), ("PSEAD", {"control_mode_code": mode[0]}),
                ("PSEAA", {"heading_magnetic_deg": 97}),
                ("GPVTG", {"track_true_deg": 90, "track_magnetic_deg": 97, "gps_mode": "D"}),
            ):
                result["messages"][kind] = {"received_ns": stamps[0], "stale": False, "values": fields}
            if fault == "alignment":
                result["messages"]["PSEAA"]["values"]["heading_magnetic_deg"] = 277
            elif fault == "mode_start":
                result["messages"]["PSEAD"]["values"]["control_mode_code"] = "L"
            if index[0] and fault:
                if fault == "gps":
                    result["gps_ready"] = False
                elif fault == "attitude":
                    result["messages"]["PSEAA"]["stale"] = True
                elif fault == "course":
                    result["messages"]["GPVTG"]["stale"] = True
                elif fault == "mode":
                    result["messages"]["PSEAD"]["values"]["control_mode_code"] = "L"
                elif fault == "tracking":
                    values["latitude_deg"] += .00006
            return result

        mc.state.side_effect = state

        def target(*, thrust_pct, heading_deg=None):
            if heading_deg is None:
                return
            thrust, degrees = thrust_pct, heading_deg
            headings.append((thrust, degrees))
            if fault == "send" and thrust:
                raise RuntimeError("Heading request failed")
            mode[0] = "C"
            if thrust and index[0] < len(fractions) - 1:
                index[0] = 1 if stuck else index[0] + 1

        def sleep(seconds):
            self.assertGreater(seconds, 0)
            self.assertLessEqual(seconds, control.lease_s / 3)
            now[0] += seconds

        control.set.side_effect = target
        with (patch.object(acceleration.time, "monotonic", side_effect=lambda: now[0]),
              patch.object(acceleration.time, "sleep", side_effect=sleep)):
            if fault or stuck:
                with self.assertRaises((RuntimeError, TimeoutError)):
                    acceleration.run_acceleration(mc, control, end, home, timeout, .5,
                                                  position_from_state=motion._gps_position_from_state)
            else:
                acceleration.run_acceleration(mc, control, end, home, timeout, .5,
                                              position_from_state=motion._gps_position_from_state)
        self.assertEqual(control.set.call_args.kwargs, {"thrust_pct": 0})
        control.stop.assert_called_once()
        return headings

    def test_accelerates_to_midpoint_then_decelerates_with_no_launch_floor_on_falling_half(self):
        headings = self.run_profile()
        thrusts = [thrust for thrust, _ in headings]
        first_forward = next(i for i, thrust in enumerate(thrusts) if thrust)
        self.assertTrue(all(thrust == 0 for thrust in thrusts[:first_forward]))
        self.assertEqual(thrusts[first_forward:], [5, 50, 100, 50, 4])
        self.assertTrue(all(degrees == 97 for _, degrees in headings))

    def test_feedback_or_tracking_loss_stops_without_further_forward_commands(self):
        for fault in ("gps", "attitude", "course", "mode", "tracking", "send"):
            with self.subTest(fault=fault):
                headings = self.run_profile(fault=fault)
                self.assertEqual([t for t, _ in headings if t], [5])

    def test_no_progress_times_out_and_stops(self):
        self.run_profile(stuck=True, timeout=2)

    def test_failed_heading_confirmation_or_alignment_never_requests_forward_thrust(self):
        for fault in ("alignment", "mode_start"):
            with self.subTest(fault=fault):
                headings = self.run_profile(fault=fault, timeout=25)
                self.assertTrue(headings)
                self.assertTrue(all(thrust == 0 for thrust, _ in headings))

    def test_missing_course_conversion_fails_preflight(self):
        state = {"gps_ready": True, "messages": {}}
        with self.assertRaisesRegex(RuntimeError, "PSEAD"):
            acceleration.feedback(state, lambda _: motion.load_route(motion.DEFAULT_ROUTE)[1])

    def test_missing_magnetic_course_does_not_assume_true_equals_magnetic(self):
        state = {"messages": {
            "PSEAD": {"stale": False, "received_ns": 1, "values": {"control_mode_code": "L"}},
            "PSEAA": {"stale": False, "received_ns": 1, "values": {"heading_magnetic_deg": 97}},
            "GPVTG": {"stale": False, "received_ns": 1, "values": {"track_true_deg": 90, "track_magnetic_deg": None}},
        }}
        with self.assertRaisesRegex(RuntimeError, "magnetic GPS course"):
            acceleration.feedback(state, lambda _: motion.load_route(motion.DEFAULT_ROUTE)[1])

    def test_acceleration_route_must_have_room_for_both_halves(self):
        with patch.object(motion.MissionControl, "connect") as connect:
            with self.assertRaisesRegex(ValueError, "longer than twice"):
                motion.run("acceleration", arrival_radius_m=20)
            connect.assert_not_called()

    def test_acceleration_dispatch_preserves_batch_and_recovery_settings(self):
        points, recovery, _ = motion.load_route(motion.DEFAULT_ROUTE)
        mc = MagicMock()
        mc.__enter__.return_value = mc
        mc.state.return_value = {"commands_enabled": True, "gps_ready": True}
        mc.recording_batch.return_value.__enter__.return_value = {"directory": "test-batch"}
        control = mc.control.return_value.__enter__.return_value
        with (patch.object(motion.MissionControl, "connect", return_value=mc),
              patch.object(acceleration, "feedback"),
              patch.object(motion, "_run_acceleration_and_recover") as run):
            motion.run("acceleration", arrival_radius_m=5)
        mc.recording_batch.assert_called_once_with("acceleration")
        run.assert_called_once_with(mc, control, points, recovery, 30, 600, 5)

    def test_acceleration_keeps_pauses_and_returns_only_after_success(self):
        points, recovery, _ = motion.load_route(motion.DEFAULT_ROUTE)
        calls = Mock()
        for failure in (False, True):
            with self.subTest(failure=failure):
                calls.reset_mock()
                with (patch.object(motion, "_navigate_to_waypoint", calls.navigate),
                      patch.object(motion, "_pause_neutral", calls.pause),
                      patch.object(motion, "_reposition_after_pause", calls.reposition),
                      patch.object(acceleration, "run_acceleration", calls.profile)):
                    calls.profile.side_effect = RuntimeError("GPS lost") if failure else None
                    if failure:
                        with self.assertRaises(RuntimeError):
                            motion._run_acceleration_and_recover(Mock(), Mock(), points, recovery, 30, 600, 5)
                    else:
                        motion._run_acceleration_and_recover(Mock(), Mock(), points, recovery, 30, 600, 5)
                names = [c[0] for c in calls.mock_calls]
                self.assertEqual(names, ["navigate", "pause", "reposition", "profile"] + ([] if failure else ["pause", "navigate"]))


if __name__ == "__main__":
    unittest.main()
