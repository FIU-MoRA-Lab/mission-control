"""Experiment sequencing without sending commands to a boat."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from boats.surveyor.experiments.motion import motion


class MotionExperimentTests(unittest.TestCase):
    def gps_state(self, position):
        values = {"latitude_deg": position.latitude, "longitude_deg": position.longitude}
        return {"gps_ready": True, "commands_enabled": True, "values": values,
                "messages": {"GPGGA": {"stale": False, "received_ns": 1, "values": values}}}

    def spin_state(self):
        center = motion.load_route(motion.DEFAULT_SPIN)[1]
        mc = Mock()
        mc.state.return_value = self.gps_state(center)
        return mc, center

    def test_spin_differentials_keep_forward_thrust_zero_and_stop(self):
        for difference in (-100, -75, -50, -25, 0, 25, 50, 75, 100):
            with self.subTest(difference=difference):
                control = Mock()
                mc, center = self.spin_state()
                with (patch.object(motion.time, "monotonic", side_effect=[0, 0, 0, 1]),
                      patch.object(motion.time, "sleep")):
                    motion._spin(mc, control, center, 5, 1, difference)
                self.assertEqual(control.mock_calls, [
                    call.set_thruster_mode(0, difference),
                    call.set_thruster_mode(0, 0), call.set_standby_mode()])

    def test_invalid_spin_differential_rejected_before_connecting(self):
        for difference in (-101, 101, 25.5, True, float("nan")):
            with self.subTest(difference=difference), patch.object(motion, "MissionControl") as connect:
                with self.assertRaisesRegex(ValueError, "differential"):
                    motion.run("spin", thrust_diff=difference)
                connect.assert_not_called()

    def test_spin_failure_still_requests_neutral_and_standby(self):
        control = Mock()
        mc, center = self.spin_state()
        control.set_thruster_mode.side_effect = [RuntimeError("interrupted"), None]
        with patch.object(motion.time, "monotonic", return_value=0):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                motion._spin(mc, control, center, 5, 1, -25)
        self.assertEqual(control.mock_calls, [call.set_thruster_mode(0, -25),
                                             call.set_thruster_mode(0, 0), call.set_standby_mode()])

    def test_cli_passes_spin_differential(self):
        with (patch("sys.argv", ["motion", "spin", "--seconds", "3", "--thrust-diff", "-75"]),
              patch.object(motion, "run") as run):
            motion.main()
        run.assert_called_once_with("spin", None, 600, 3, -75, 5, 3, None)

    def test_cli_accepts_explicit_arrival_tolerance_and_larger_spin_radius(self):
        with (patch("sys.argv", ["motion", "spin", "--arrival-radius-m", "5", "--spin-radius-m", "8"]),
              patch.object(motion, "run") as run):
            motion.main()
        run.assert_called_once_with("spin", None, 600, 10, 50, 8, 5, None)

    def test_cli_passes_zigzag_thrust_and_arrival_tolerance(self):
        with (patch("sys.argv", ["motion", "gps-zigzag", "--thrust-pct", "75", "--arrival-radius-m", "5"]),
              patch.object(motion, "run") as run):
            motion.main()
        run.assert_called_once_with("gps-zigzag", None, 600, 10, 50, 5, 5, 75)

    def test_invalid_route_thrust_is_rejected_before_connection(self):
        for thrust in (0, -25, 101, 25.5, True, float("nan")):
            with self.subTest(thrust=thrust), patch.object(motion, "MissionControl") as connect:
                with self.assertRaises(ValueError):
                    motion.run("gps-zigzag", thrust_pct=thrust)
                connect.assert_not_called()

    def test_route_thrust_cannot_silently_override_named_straight_or_spin(self):
        for name in ("straight-25", "thrust-ramp", "spin"):
            with self.subTest(name=name), patch.object(motion, "MissionControl") as connect:
                with self.assertRaisesRegex(ValueError, "--thrust-pct"):
                    motion.run(name, thrust_pct=50)
                connect.assert_not_called()

    def test_invalid_arrival_radius_or_overlapping_spin_limit_rejected_before_control(self):
        for radius in (0, float("nan"), float("inf"), 51, True):
            with self.subTest(radius=radius), patch.object(motion, "MissionControl") as connect:
                with self.assertRaisesRegex(ValueError, "Arrival radius"):
                    motion.run("straight-25", arrival_radius_m=radius)
                connect.assert_not_called()
        with patch.object(motion, "MissionControl") as connect:
            with self.assertRaisesRegex(ValueError, "greater than the 5 m"):
                motion.run("spin", arrival_radius_m=5, spin_radius_m=5)
            connect.assert_not_called()

    def test_spin_stops_on_gps_loss_invalid_coordinates_or_radius_breach(self):
        for bad_state in (
            {"gps_ready": False, "values": {}},
            {"gps_ready": True, "values": {}},
            {"gps_ready": True, "values": {"latitude_deg": float("nan"), "longitude_deg": -80.373675}},
            {"gps_ready": True, "values": {"latitude_deg": 25.7584, "longitude_deg": -80.373675}},
        ):
            with self.subTest(state=bad_state):
                mc, center = self.spin_state()
                mc.state.side_effect = [mc.state.return_value, bad_state]
                control = Mock()
                with (patch.object(motion.time, "monotonic", return_value=0),
                      patch.object(motion.time, "sleep")):
                    with self.assertRaises((RuntimeError, ValueError)):
                        motion._spin(mc, control, center, 5, 10, 25)
                self.assertEqual(control.mock_calls, [call.set_thruster_mode(0, 25),
                                                     call.set_thruster_mode(0, 0), call.set_standby_mode()])

    def test_standby_attempted_even_when_neutral_command_fails(self):
        mc, center = self.spin_state()
        control = Mock()
        control.set_thruster_mode.side_effect = RuntimeError("send failed")
        with patch.object(motion.time, "monotonic", return_value=0):
            with self.assertRaises(RuntimeError):
                motion._spin(mc, control, center, 5, 10)
        control.set_standby_mode.assert_called_once()

    def test_spin_circle_is_north_of_fountains_and_clears_geometry(self):
        _, center = self.spin_state()
        motion._validate_spin_area(center, 5)
        geometry = motion.LakeSafetyGeometry()
        for lat, lon in geometry._fountain_centers:
            self.assertGreater((center.latitude - lat) * 111_000, 5 + geometry.safety_padding_m)
        for radius in (0, 2, 3, float("nan"), 100):
            with self.subTest(radius=radius), self.assertRaises(ValueError):
                motion._validate_spin_area(center, radius)

    def test_spin_navigates_pauses_spins_pauses_and_recovers(self):
        mc, center = self.spin_state()
        control = Mock()
        clock = [0.0]
        control.lease_s = 2
        events = []

        def navigate(*args, **kwargs):
            events.append(("navigate", clock[0]))

        def spin(*args):
            events.append(("spin", clock[0]))
            clock[0] += 10

        def advance(seconds):
            clock[0] += seconds

        with (patch.object(motion, "_navigate_to_waypoint", side_effect=navigate),
              patch.object(motion, "_spin", side_effect=spin),
              patch.object(motion.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(motion.time, "sleep", side_effect=advance)):
            motion._run_spin(mc, control, center, 30, 600, 10, 25, 5)
        self.assertEqual(events, [("navigate", 0), ("spin", 5), ("navigate", 20)])

    def test_failed_spin_does_not_start_return_mission(self):
        mc, center = self.spin_state()
        with (patch.object(motion, "_navigate_to_waypoint") as navigate,
              patch.object(motion, "_pause_neutral"),
              patch.object(motion, "_spin", side_effect=RuntimeError("drift limit"))):
            with self.assertRaisesRegex(RuntimeError, "drift limit"):
                motion._run_spin(mc, Mock(), center, 30, 600, 10, 25, 5)
        navigate.assert_called_once()

    def test_unsafe_approach_is_rejected_before_upload(self):
        mc, center = self.spin_state()
        mc.state.return_value["values"]["latitude_deg"] = 25.75
        control = Mock()
        with self.assertRaisesRegex(ValueError, "safe lake corridor"):
            motion._navigate_to_waypoint(mc, control, center, 30, 600)
        control.upload_route.assert_not_called()

    def test_spin_requires_gps_and_dispatches_to_its_own_waypoint(self):
        for gps_ready in (True, False):
            with self.subTest(gps_ready=gps_ready):
                mc, center = self.spin_state()
                mc.state.return_value["gps_ready"] = gps_ready
                mc.__enter__ = Mock(return_value=mc)
                mc.__exit__ = Mock(return_value=False)
                mc.recording_batch.return_value.__enter__ = Mock(return_value={"directory": "test-batch"})
                mc.recording_batch.return_value.__exit__ = Mock(return_value=False)
                control = Mock()
                mc.control.return_value.__enter__ = Mock(return_value=control)
                mc.control.return_value.__exit__ = Mock(return_value=False)
                with (patch.object(motion, "MissionControl", return_value=mc),
                      patch.object(motion, "_run_spin") as spin):
                    if gps_ready:
                        motion.run("spin", seconds=3, thrust_diff=-25, spin_radius_m=4)
                        spin.assert_called_once_with(mc, control, center, 30, 600, 3, -25, 4, 3)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "fresh GPS"):
                            motion.run("spin")
                        spin.assert_not_called()
                        mc.control.assert_not_called()

    def test_pause_monitors_gps_without_starting_spin(self):
        mc, center = self.spin_state()
        mc.state.return_value["gps_ready"] = False
        control = Mock()
        control.lease_s = 2
        with (patch.object(motion, "_navigate_to_waypoint"),
              patch.object(motion, "_spin") as spin):
            with self.assertRaisesRegex(RuntimeError, "fresh GPS"):
                motion._run_spin(mc, control, center, 30, 600, 10, 25, 5)
        spin.assert_not_called()
        control.set_standby_mode.assert_called_once()

    def test_recovery_is_first_waypoint_even_with_different_configured_erp(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "route.json"
            data = {"waypoints": [{"lat": 25.7583, "lon": -80.3738}],
                    "recovery_point": {"lat": 25.75, "lon": -80.37}}
            for include_erp in (True, False):
                if not include_erp:
                    data.pop("recovery_point")
                path.write_text(json.dumps(data))
                points, recovery, _ = motion.load_route(path)
                self.assertEqual(recovery, points[0])

    def run_experiment(self, name, fail_return=False, start_away=False, fail_approach=False, arrival_radius_m=3, thrust_pct=None):
        route_file = {"gps-zigzag": motion.DEFAULT_ZIGZAG, "gps-loop": motion.DEFAULT_LOOP}.get(name, motion.DEFAULT_ROUTE)
        points, recovery, _ = motion.load_route(route_file)
        position = [motion.Waypoint(points[0].latitude, points[0].longitude + 0.000137) if start_away else points[0]]
        mc, control = Mock(), Mock()
        control.lease_s = 2
        clock = [0.0]
        upload_times = []
        mc.__enter__ = Mock(return_value=mc)
        mc.__exit__ = Mock(return_value=False)
        mc.recording_batch.return_value.__enter__ = Mock(return_value={"directory": "test-batch"})
        mc.recording_batch.return_value.__exit__ = Mock(return_value=False)
        mc.control.return_value.__enter__ = Mock(return_value=control)
        mc.control.return_value.__exit__ = Mock(return_value=False)
        mc.state.side_effect = lambda: self.gps_state(position[0])
        completed = []

        def upload(route):
            upload_times.append(clock[0])
            # A later upload must never overtake arrival at the previous target.
            self.assertEqual(len(completed), control.upload_route.call_count - 1)
            mission = Mock()
            mission.start.side_effect = lambda **kwargs: self.assertEqual(
                kwargs, {"arrival_radius_m": arrival_radius_m, "timeout_s": 600})

            def finish(**kwargs):
                if fail_approach and not completed:
                    raise TimeoutError("approach failed")
                if fail_return and len(completed) == 1 + int(start_away):
                    raise TimeoutError("recovery failed")
                position[0] = route.waypoints[-1]
                completed.append(route)

            mission.wait_until_finished.side_effect = finish
            return mission

        control.upload_route.side_effect = upload
        def advance(seconds):
            self.assertGreater(seconds, 0)
            self.assertLessEqual(seconds, control.lease_s / 3)
            clock[0] += seconds

        with (patch.object(motion, "MissionControl", return_value=mc),
              patch.object(motion.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(motion.time, "sleep", side_effect=advance)):
            if fail_return or fail_approach:
                with self.assertRaisesRegex(TimeoutError, "approach failed" if fail_approach else "recovery failed"):
                    motion.run(name, arrival_radius_m=arrival_radius_m, thrust_pct=thrust_pct)
            else:
                motion.run(name, arrival_radius_m=arrival_radius_m, thrust_pct=thrust_pct)
        for index, elapsed in enumerate(upload_times):
            self.assertAlmostEqual(elapsed, (index + (not start_away)) * 5)
        pauses = len(upload_times) - int(start_away)
        self.assertEqual(control.set_standby_mode.call_count, pauses)
        if pauses:
            self.assertGreater(control.renew.call_count, pauses)
        return points, recovery, control

    def test_boat_13_metres_away_navigates_to_start_before_pause_and_experiment(self):
        points, recovery, control = self.run_experiment("straight-50", start_away=True)
        routes = [call.args[0] for call in control.upload_route.call_args_list]
        self.assertEqual([route.throttle_pct for route in routes], [30, 50, 30])
        self.assertEqual([route.waypoints for route in routes], [(recovery,), points, (recovery,)])

    def test_explicit_arrival_radius_is_used_for_approach_outbound_and_recovery(self):
        self.run_experiment("straight-50", start_away=True, arrival_radius_m=5)

    def test_zigzag_thrust_controls_full_maneuver_without_changing_transfers(self):
        for thrust in (None, 25, 50, 75, 100):
            with self.subTest(thrust=thrust):
                points, recovery, control = self.run_experiment(
                    "gps-zigzag", start_away=True, arrival_radius_m=5, thrust_pct=thrust)
                routes = [call.args[0] for call in control.upload_route.call_args_list]
                self.assertEqual(len(points), 10)  # Eight interior turns.
                self.assertEqual([route.throttle_pct for route in routes], [30, 30 if thrust is None else thrust, 30])
                self.assertEqual(routes[1].waypoints, points)
                self.assertEqual(routes[2].waypoints, (recovery,))

    def test_loop_also_accepts_route_thrust_override(self):
        _, _, control = self.run_experiment("gps-loop", thrust_pct=50)
        routes = [call.args[0] for call in control.upload_route.call_args_list]
        self.assertEqual([route.throttle_pct for route in routes], [50, 30])

    def test_explicit_arrival_radius_is_used_for_initial_position_check(self):
        mc, center = self.spin_state()
        mc.state.return_value["values"]["latitude_deg"] = center.latitude + 4.5 / 111_195
        control = Mock()
        motion._navigate_to_waypoint(mc, control, center, 30, 600, skip_if_arrived=True, arrival_radius_m=5)
        control.upload_route.assert_not_called()
        motion._require_at_start(mc, center, arrival_radius_m=5)
        with self.assertRaises(RuntimeError):
            motion._require_at_start(mc, center, arrival_radius_m=3)

    def test_failed_approach_does_not_start_experiment(self):
        _, _, control = self.run_experiment("straight-50", start_away=True, fail_approach=True)
        self.assertEqual(control.upload_route.call_count, 1)

    def test_each_thrust_completes_full_route_then_returns_before_next_upload(self):
        points, recovery, control = self.run_experiment("thrust-ramp")
        routes = [call.args[0] for call in control.upload_route.call_args_list]
        self.assertEqual([route.throttle_pct for route in routes], [25, 30, 50, 30, 75, 30, 100, 30])
        for outbound, returning in zip(routes[::2], routes[1::2]):
            self.assertEqual(outbound.waypoints, points)
            self.assertEqual(outbound.recovery_point, points[0])
            self.assertEqual(returning.waypoints, (recovery,))

    def test_failed_recovery_prevents_next_thrust(self):
        _, _, control = self.run_experiment("thrust-ramp", fail_return=True)
        self.assertEqual(control.upload_route.call_count, 2)

    def test_individual_straight_run_also_returns(self):
        _, recovery, control = self.run_experiment("straight-50")
        routes = [call.args[0] for call in control.upload_route.call_args_list]
        self.assertEqual([route.throttle_pct for route in routes], [50, 30])
        self.assertEqual(routes[-1].waypoints, (recovery,))

    def test_default_northern_routes_have_wider_spacing_and_safe_returns(self):
        for path in (motion.DEFAULT_ROUTE, motion.DEFAULT_ZIGZAG, motion.DEFAULT_LOOP):
            with self.subTest(route=path.name):
                points, recovery, _ = motion.load_route(path)
                motion._validate_route(points, recovery)
                for start, end in zip(points, points[1:]):
                    self.assertGreater(motion._distance_m(start.latitude, start.longitude, end), 14)
                self.assertTrue(all(p.latitude > 25.7582 for p in points))
        points, _, _ = motion.load_route(motion.DEFAULT_ROUTE)
        self.assertEqual(len(points), 2)

    def test_route_start_uses_consistent_three_metre_arrival_tolerance(self):
        mc, center = self.spin_state()
        mc.state.return_value["values"]["latitude_deg"] = center.latitude + 2.8 / 111_195
        motion._require_at_start(mc, center)
        control = Mock()
        motion._run_route(mc, control, motion._route((center,), center, 30), center, 600)
        control.upload_route.return_value.start.assert_called_once_with(arrival_radius_m=3, timeout_s=600)

    def test_gps_position_uses_mission_fix_instead_of_merged_vessel_center(self):
        mc, center = self.spin_state()
        state = mc.state.return_value
        state["values"] = {"latitude_deg": center.latitude + 0.0001, "longitude_deg": center.longitude}
        self.assertEqual(motion._gps_position(mc), center)
        newer = motion.Waypoint(center.latitude + 0.00001, center.longitude)
        state["messages"]["GNGGA"] = {"stale": False, "received_ns": 2,
                                       "values": {"latitude_deg": newer.latitude, "longitude_deg": newer.longitude}}
        self.assertEqual(motion._gps_position(mc), newer)
        state["messages"]["GNGGA"]["stale"] = True
        self.assertEqual(motion._gps_position(mc), center)
        state["messages"]["GPGGA"]["stale"] = True
        with self.assertRaisesRegex(RuntimeError, "fresh GPS"):
            motion._gps_position(mc)

    def drift_run(self, *, fail_correction=False, unsafe_drift=False, lose_gps=False):
        points, recovery, _ = motion.load_route(motion.DEFAULT_ROUTE)
        mc, control = Mock(), Mock()
        position = [points[0]]
        gps_ready = [True]
        uploaded = []

        def state():
            result = self.gps_state(position[0])
            result["gps_ready"] = gps_ready[0]
            return result

        mc.state.side_effect = state

        def pause(*args, **kwargs):
            # Reproduce drifting across the 5 m threshold during each pause.
            position[0] = motion.Waypoint(
                25.75 if unsafe_drift else position[0].latitude + 5.3 / 111_195,
                position[0].longitude)
            if lose_gps:
                gps_ready[0] = False

        def upload(route):
            uploaded.append((route, position[0]))
            mission = Mock()

            def finish(**kwargs):
                if fail_correction and len(uploaded) == 1:
                    raise TimeoutError("correction failed")
                position[0] = route.waypoints[-1]

            mission.wait_until_finished.side_effect = finish
            return mission

        control.upload_route.side_effect = upload
        with patch.object(motion, "_pause_neutral", side_effect=pause) as pauses:
            failure = (TimeoutError if fail_correction else ValueError if unsafe_drift else RuntimeError if lose_gps else None)
            if failure:
                with self.assertRaises(failure):
                    motion._run_and_recover(mc, control, points, recovery, 25, 30, 600, 5)
            else:
                motion._run_and_recover(mc, control, points, recovery, 25, 30, 600, 5)
                self.assertEqual(pauses.call_count, 2)
                self.assertEqual(position[0], recovery)
        return points, recovery, uploaded

    def test_pause_drift_repositions_once_before_maneuver_and_returns_from_actual_position(self):
        points, recovery, uploaded = self.drift_run()
        self.assertEqual([route.throttle_pct for route, _ in uploaded], [30, 25, 30])
        self.assertEqual([route.waypoints for route, _ in uploaded], [(recovery,), points, (recovery,)])
        self.assertEqual(uploaded[1][1], recovery)
        return_start = uploaded[-1][1]
        self.assertGreater(motion._distance_m(return_start.latitude, return_start.longitude, points[-1]), 5)

    def test_failed_pause_correction_does_not_start_maneuver_or_retry(self):
        _, _, uploaded = self.drift_run(fail_correction=True)
        self.assertEqual(len(uploaded), 1)
        self.assertEqual(uploaded[0][0].throttle_pct, 30)

    def test_unsafe_drift_or_gps_loss_does_not_upload_corrective_mission(self):
        for options in ({"unsafe_drift": True}, {"lose_gps": True}):
            with self.subTest(options=options):
                _, _, uploaded = self.drift_run(**options)
                self.assertEqual(uploaded, [])

    def test_spin_pause_correction_cannot_override_drift_limit(self):
        mc, center = self.spin_state()
        mc.state.return_value["values"]["latitude_deg"] += 8.5 / 111_195
        with patch.object(motion, "_navigate_to_waypoint") as navigate:
            with self.assertRaisesRegex(RuntimeError, "Spin drift limit exceeded"):
                motion._reposition_after_pause(mc, Mock(), center, 30, 600, 5, drift_limit_m=8)
            navigate.assert_not_called()

    def test_spin_pause_repositions_inside_drift_limit_before_spinning(self):
        mc, center = self.spin_state()
        control = Mock()
        events = []

        def navigate(*args, **kwargs):
            events.append("navigate")
            mc.state.return_value = self.gps_state(center)

        def pause(*args, **kwargs):
            events.append("pause")
            mc.state.return_value["values"]["latitude_deg"] += 5.3 / 111_195

        def spin(*args):
            self.assertEqual(motion._gps_position(mc), center)
            events.append("spin")

        with (patch.object(motion, "_navigate_to_waypoint", side_effect=navigate),
              patch.object(motion, "_pause_neutral", side_effect=pause),
              patch.object(motion, "_spin", side_effect=spin)):
            motion._run_spin(mc, control, center, 30, 600, 10, 25, 8, 5)
        self.assertEqual(events, ["navigate", "pause", "navigate", "spin", "pause", "navigate"])


if __name__ == "__main__":
    unittest.main()
