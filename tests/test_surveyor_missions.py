"""Route wire format, mission state transitions, and SDK execution against a fake boat."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
from control_fixtures import mission_geometry

from backend.bridge.http_server import make_server
from backend.sdk import MissionControl, Waypoint as SDKWaypoint
from boats.surveyor.backend.bridge.runtime import SurveyorBackend
from boats.surveyor.backend.controller import SurveyorController
from boats.surveyor.backend.controller.missions import Route, Waypoint, upload_bodies, waypoint_body
from boats.surveyor.backend.recording import SurveyorRecorder
from boats.surveyor.backend.sdk import Mission
from boats.surveyor.backend.searobotics.commands import encode_sentence
from test_surveyor_controller import ScriptedTransport, STATUS, NO_FIX, frame


def route():
    return Route((Waypoint(25.75, -80.375), Waypoint(25.751, -80.375)), Waypoint(25.749, -80.375), 20)


class RouteTests(unittest.TestCase):
    def test_upload_count_indexes_and_single_framing(self):
        bodies = upload_bodies(route())
        self.assertEqual(bodies, [
            "PSEAC,L,0,0,0,", "PSEAC,F,4,000,000,", "PSEAR,0,000,20,0,000",
            "OIWPL,2544.9400,N,08022.5000,W,0", "OIWPL,2545.0000,N,08022.5000,W,1",
            "OIWPL,2545.0600,N,08022.5000,W,2", "PSEAC,F,000,000,000", "PSEAC,L,0,0,0,",
        ])
        for body in bodies:
            packet = encode_sentence(body)
            self.assertEqual(packet.count(b"$"), 1)
            self.assertEqual(packet.count(b"*"), 1)
            self.assertEqual(packet.count(b"\r\n"), 1)

    def test_coordinate_padding_carry_and_hemispheres(self):
        self.assertEqual(waypoint_body(Waypoint(-1.000001, 2.000001), 1), "OIWPL,0100.0001,S,00200.0001,E,1")
        self.assertEqual(waypoint_body(Waypoint(89.999999999, -179.999999999), 1), "OIWPL,9000.0000,N,18000.0000,W,1")

    def test_invalid_routes_fail_before_any_transmission(self):
        for data in (
            dict(waypoints=[], recovery_point={}),
            dict(waypoints=[dict(latitude=91, longitude=0)], recovery_point=dict(latitude=0, longitude=0)),
            dict(waypoints=[dict(latitude=True, longitude=0)], recovery_point=dict(latitude=0, longitude=0)),
            dict(waypoints=[dict(latitude=0, longitude=0)], recovery_point=None),
            dict(waypoints=[dict(latitude=0, longitude=0)], recovery_point=dict(latitude=0, longitude=0), throttle_pct=0),
            dict(waypoints=[dict(latitude=0, longitude=0)], recovery_point=dict(latitude=0, longitude=0), throttle_pct=101),
            dict(waypoints=[dict(latitude=0, longitude=0)], recovery_point=dict(latitude=0, longitude=0), throttle_pct=2.5),
        ):
            with self.subTest(data=data), self.assertRaises(ValueError):
                Route.from_dict(data)


class MissionTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.transport = ScriptedTransport()
        self.controller = SurveyorController(transport=self.transport, allow_commands=True, clock=lambda: self.now)
        self.controller.mission_geometry = mission_geometry()
        self.backend = SurveyorBackend(self.controller, record=False, clock=lambda: self.now)
        self.controller.connect()
        self.controller.accept_sentence(STATUS)
        self.control_id = self.backend.command("acquire", {"label": "mission test"})["id"]
        self.addCleanup(self.backend.close)

    def call(self, action, **data):
        return self.backend.command(action, dict(id=self.control_id, **data))

    def upload(self, plan=None):
        mission = self.call("route_upload", **(plan or route()).to_dict())["mission"]
        for _ in range(20):
            self.call("renew")
            self.backend._tick()
            if self.backend.state()["mission"]["status"] != "uploading":
                break
            self.now += 0.11
        self.assertEqual(self.backend.state()["mission"]["status"], "uploaded")
        return mission["id"]

    def position(self, latitude_minutes):
        self.controller.accept_sentence(frame(f"GPGGA,120000,{latitude_minutes},N,08022.5000,W,1"))

    def test_upload_is_nonblocking_and_transmission_is_not_acknowledgment(self):
        identifier = self.upload()
        mission = self.backend.state()["mission"]
        self.assertEqual(mission["id"], identifier)
        self.assertEqual(mission["frames_sent"], len(upload_bodies(route())))
        self.assertFalse(mission["upload_confirmed"])
        self.assertEqual(mission["upload_outcome"], "transmitted")
        self.assertNotIn("PSEAC,W,0,0,0,", self.transport.sent)
        self.assertEqual(self.transport.sent, upload_bodies(route()))

    def test_recording_failure_does_not_abort_upload_or_mission_execution(self):
        self.controller.recorder = Mock(error="disk full")
        self.controller.recorder.record.side_effect = OSError("disk full")
        identifier = self.upload()
        self.position("2545.0000")
        self.call("mission_start", mission_id=identifier)
        self.controller.accept_sentence(frame("PSEAD,W,0,20,0,,,1,1"))
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "running")
        self.assertFalse(self.backend.state()["stop_latched"])
        self.assertIn("disk full", self.backend.state()["recording_error"])

    def test_start_requires_upload_and_gps(self):
        identifier = self.call("route_upload", **route().to_dict())["mission"]["id"]
        with self.assertRaises(RuntimeError):
            self.call("mission_start", mission_id=identifier)
        self.call("mission_cancel", mission_id=identifier)
        identifier = self.upload()
        with self.assertRaises(RuntimeError):
            self.call("mission_start", mission_id=identifier)
        self.assertNotIn("PSEAC,W,0,0,0,", self.transport.sent)

    def test_progress_requires_post_start_mode_and_new_position_samples(self):
        identifier = self.upload()
        self.position("2545.0000")
        self.call("mission_start", mission_id=identifier)
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "starting")
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["waypoints_reached"], 0)
        self.position("2545.0000")
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["waypoints_reached"], 1)
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["waypoints_reached"], 1)
        self.position("2545.0600")
        self.backend._tick()
        mission = self.backend.state()["mission"]
        self.assertEqual(mission["status"], "completed")
        self.assertEqual(mission["waypoints_reached"], 2)
        self.assertFalse(mission["completion_confirmed"])
        self.assertEqual(mission["progress_source"], "gps_proximity_estimate")
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_cancel_upload_prevents_remaining_frames_and_movement(self):
        identifier = self.call("route_upload", **route().to_dict())["mission"]["id"]
        self.backend._tick()
        self.now += 0.11
        self.backend._tick()
        self.call("mission_cancel", mission_id=identifier)
        before = list(self.transport.sent)
        self.backend._tick()
        self.assertEqual(self.transport.sent, before)
        self.assertEqual(before[-1], "PSEAC,L,0,0,0,")
        self.assertNotIn("PSEAC,F,000,000,000", before)
        self.assertEqual(self.backend.state()["mission"]["upload_outcome"], "incomplete")

    def test_replacement_and_stale_cancel_are_rejected(self):
        first = self.call("route_upload", **route().to_dict())["mission"]["id"]
        with self.assertRaises(RuntimeError):
            self.call("route_upload", **route().to_dict())
        self.call("mission_cancel", mission_id=first)
        second = self.call("route_upload", **route().to_dict())["mission"]["id"]
        with self.assertRaises(RuntimeError):
            self.call("mission_cancel", mission_id=first)
        self.assertEqual(self.backend.state()["mission"]["id"], second)
        self.assertEqual(self.backend.state()["mission"]["status"], "uploading")

    def test_manual_mode_changes_blocked_during_upload(self):
        self.call("route_upload", **route().to_dict())
        with self.assertRaises(RuntimeError):
            self.call("thruster", thrust=20, thrust_diff=0)
        self.assertEqual(self.transport.sent, [])

    def test_owner_expiry_cancels_upload_and_latches_stop(self):
        self.call("route_upload", **route().to_dict())
        self.backend._tick()
        self.now += 0.8
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "cancelled")
        self.assertIsNone(self.backend.state()["control"])
        self.assertTrue(self.backend.state()["stop_latched"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_release_and_shutdown_abort_upload_before_runtime_closes(self):
        self.call("route_upload", **route().to_dict())
        self.backend._tick()
        self.call("release")
        self.assertEqual(self.backend.state()["mission"]["status"], "cancelled")
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")
        self.control_id = self.backend.command("acquire", {})["id"]
        self.call("route_upload", **route().to_dict())
        self.backend.close()
        self.assertEqual(self.backend.state()["mission"]["status"], "cancelled")

    def test_reconnect_invalidates_uploaded_route_without_replaying(self):
        identifier = self.upload()
        before = list(self.transport.sent)
        self.controller.disconnect("lost link")
        self.controller.connect()
        self.controller.accept_sentence(STATUS)
        with self.assertRaises(RuntimeError):
            self.call("mission_start", mission_id=identifier)
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")
        self.assertEqual(self.transport.sent, before)

    def test_upload_write_failure_marks_uncertain_and_never_retries(self):
        self.call("route_upload", **route().to_dict())
        self.transport.send_body = lambda body: (_ for _ in ()).throw(OSError("broken link"))
        self.backend._tick()
        mission = self.backend.state()["mission"]
        self.assertEqual(mission["status"], "failed")
        self.assertEqual(mission["upload_outcome"], "uncertain")
        self.assertFalse(self.backend.state()["connected"])

    def test_mode_confirmation_timeout_fails_stopped(self):
        identifier = self.upload()
        self.position("2545.0000")
        self.call("mission_start", mission_id=identifier, mode_timeout_s=1)
        for _ in range(5):
            self.now += 0.21
            self.call("renew")
            self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")
        self.assertIn("Waypoint mode", self.backend.state()["mission"]["reason"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_gps_loss_fails_running_mission_and_requests_standby(self):
        identifier = self.upload()
        self.position("2544.0000")
        self.call("mission_start", mission_id=identifier)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "running")
        self.controller.accept_sentence(NO_FIX)
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")
        self.assertIn("GPS", self.backend.state()["mission"]["reason"])
        self.assertTrue(self.backend.state()["stop_latched"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_leaving_waypoint_mode_fails(self):
        identifier = self.upload()
        self.position("2544.0000")
        self.call("mission_start", mission_id=identifier, timeout_s=1)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.backend._tick()
        self.controller.accept_sentence(STATUS)
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")
        self.assertIn("left waypoint mode", self.backend.state()["mission"]["reason"])

    def test_final_station_keep_with_fresh_gps_inside_radius_completes(self):
        identifier = self.upload()
        self.position("2545.0000")
        self.call("mission_start", mission_id=identifier, arrival_radius_m=3)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.position("2545.0000")
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["waypoints_reached"], 1)
        # A newer fix 2.78 m from the final target and station-keeping status
        # can arrive before the same mission tick, as on the observed boat.
        self.position("2545.0585")
        self.controller.accept_sentence(frame("PSEAD,R,0,0,0,,,1,1"))
        self.backend._tick()
        mission = self.backend.state()["mission"]
        self.assertEqual(mission["status"], "completed")
        self.assertAlmostEqual(mission["distance_to_next_m"], 2.78, places=2)
        self.assertFalse(mission["completion_confirmed"])
        self.assertFalse(self.backend.state()["stop_latched"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_station_keep_before_final_waypoint_still_fails(self):
        identifier = self.upload()
        self.position("2544.0000")
        self.call("mission_start", mission_id=identifier, arrival_radius_m=3)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.backend._tick()
        self.position("2545.0000")
        self.controller.accept_sentence(frame("PSEAD,R,0,0,0,,,1,1"))
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")

    def test_station_keep_far_from_final_waypoint_still_fails(self):
        identifier = self.upload()
        self.position("2545.0000")
        self.call("mission_start", mission_id=identifier, arrival_radius_m=3)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.position("2545.0000")
        self.backend._tick()
        self.position("2545.0300")
        self.controller.accept_sentence(frame("PSEAD,R,0,0,0,,,1,1"))
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "running")
        for _ in range(26):
            self.now += 0.21
            self.call("renew")
            self.position("2545.0300")
            self.controller.accept_sentence(frame("PSEAD,R,0,0,0,,,1,1"))
            self.backend._tick()
            if self.backend.state()["mission"]["status"] == "failed":
                break
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")
        self.assertIn("was not confirmed within 5 s", self.backend.state()["mission"]["reason"])
        self.assertTrue(self.backend.state()["stop_latched"])

    def test_station_keep_without_new_gps_waits_instead_of_failing(self):
        identifier = self.upload()
        self.position("2545.0000")
        self.call("mission_start", mission_id=identifier, arrival_radius_m=3)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.position("2545.0000")
        self.backend._tick()
        self.controller.accept_sentence(frame("PSEAD,R,0,0,0,,,1,1"))
        self.backend._tick()
        for _ in range(3):
            self.now += 0.21
            self.call("renew")
            self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "running")
        self.assertEqual(self.backend.state()["mission"]["waypoints_reached"], 1)
        self.assertFalse(self.backend.state()["stop_latched"])

    def test_recorded_gps_before_station_keep_order_waits_for_confirmed_arrival(self):
        # Last two actual GPS/status pairs from batch fcc4b7f0e1c34b59be20014e82f8880a.
        target = Waypoint(25.75832, -80.37384)
        identifier = self.upload(Route((target,), target, 30))
        self.controller.accept_sentence(frame("GPGGA,205719.20,2545.5000424,N,08022.4271795,W,2"))
        self.call("mission_start", mission_id=identifier, arrival_radius_m=3)
        self.controller.accept_sentence(frame("PSEAD,W,255.5,28.0,2.7,THR_ON,,1,1"))
        self.backend._tick()
        self.controller.accept_sentence(frame("GPGGA,205720.20,2545.4998684,N,08022.4277921,W,2"))
        self.backend._tick()  # GPS is consumed before the mode report arrives.
        self.assertAlmostEqual(self.backend.state()["mission"]["distance_to_next_m"], 4.5256768)
        self.controller.accept_sentence(frame("PSEAD,R,257.2,3.3,-3.3,THR_ON,,1,1"))
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "running")
        self.assertEqual(self.backend.state()["mission"]["waypoints_reached"], 0)
        self.assertNotIn("PSEAC,T,0,0,0,", self.transport.sent)
        # A subsequent synthetic fix confirms arrival; R alone never did.
        self.controller.accept_sentence(frame("GPGGA,205721.20,2545.4996,N,08022.4290,W,2"))
        self.backend._tick()
        mission = self.backend.state()["mission"]
        self.assertEqual(mission["status"], "completed")
        self.assertLess(mission["distance_to_next_m"], 3)
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_gps_loss_during_final_confirmation_still_fails(self):
        identifier = self.upload()
        self.position("2545.0000")
        self.call("mission_start", mission_id=identifier, arrival_radius_m=3)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.position("2545.0000")
        self.backend._tick()
        self.controller.accept_sentence(frame("PSEAD,R,0,0,0,,,1,1"))
        self.backend._tick()
        self.controller.accept_sentence(NO_FIX)
        self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")
        self.assertTrue(self.backend.state()["stop_latched"])

    def test_recorded_arrival_passes_only_with_explicit_five_metre_radius(self):
        target = Waypoint(25.75832, -80.37384)
        identifier = self.upload(Route((target,), target, 30))
        self.controller.accept_sentence(frame("GPGGA,205719.20,2545.5000424,N,08022.4271795,W,2"))
        self.call("mission_start", mission_id=identifier, arrival_radius_m=5)
        self.controller.accept_sentence(frame("PSEAD,W,255.5,28.0,2.7,THR_ON,,1,1"))
        self.backend._tick()
        self.controller.accept_sentence(frame("GPGGA,205720.20,2545.4998684,N,08022.4277921,W,2"))
        self.backend._tick()
        self.controller.accept_sentence(frame("PSEAD,R,257.2,3.3,-3.3,THR_ON,,1,1"))
        self.backend._tick()
        mission = self.backend.state()["mission"]
        self.assertEqual(mission["status"], "completed")
        self.assertAlmostEqual(mission["distance_to_next_m"], 4.5256768)
        self.assertFalse(self.backend.state()["stop_latched"])

    def test_execution_timeout_requests_standby(self):
        identifier = self.upload()
        self.position("2544.0000")
        self.call("mission_start", mission_id=identifier, timeout_s=1)
        self.controller.accept_sentence(frame("PSEAD,W,0,0,0,,,1,1"))
        self.backend._tick()
        for _ in range(5):
            self.now += 0.21
            self.call("renew")
            self.backend._tick()
        self.assertEqual(self.backend.state()["mission"]["status"], "failed")
        self.assertIn("execution timed out", self.backend.state()["mission"]["reason"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_release_completed_upload_can_start_in_new_scope(self):
        identifier = self.upload()
        self.call("release")
        self.assertEqual(self.backend.state()["mission"]["status"], "uploaded")
        self.control_id = self.backend.command("acquire", {})["id"]
        self.position("2544.0000")
        self.call("mission_start", mission_id=identifier)
        self.assertEqual(self.backend.state()["mission"]["status"], "starting")


class MissionSdkTests(unittest.TestCase):
    def test_terminal_failure_does_not_attempt_redundant_cancellation(self):
        control = Mock(lease_s=0.75)
        control.client.state.return_value = {"mission": {
            "id": "specific-mission", "status": "failed", "reason": "left waypoint mode"}}
        mission = Mission(control, {"id": "specific-mission"})
        with self.assertRaisesRegex(RuntimeError, "left waypoint mode") as caught:
            mission.wait_until_finished()
        control._call.assert_not_called()
        self.assertFalse(getattr(caught.exception, "__notes__", []))

    def test_wait_timeout_cancels_only_its_mission(self):
        control = Mock(lease_s=0.75)
        control.client.state.return_value = {"mission": {"id": "specific-mission", "status": "uploading"}}
        mission = Mission(control, {"id": "specific-mission"})
        with self.assertRaises(TimeoutError):
            mission.wait_until_uploaded(timeout=0.005)
        control.renew.assert_called()
        control._call.assert_called_once_with("mission_cancel", mission_id="specific-mission")

    def test_sdk_upload_start_progress_and_structured_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            transport = ScriptedTransport()
            controller = SurveyorController(transport=transport, allow_commands=True, recorder=SurveyorRecorder(path))
            controller.mission_geometry = mission_geometry()
            backend = SurveyorBackend(controller)
            backend.missions.upload_interval = 0.005
            backend.start()
            running = threading.Event()

            def feed():
                while not running.wait(0.01):
                    waypoint_mode = "PSEAC,W,0,0,0," in transport.sent
                    transport.inputs.put(frame("PSEAD,W,0,0,0,,,1,1") if waypoint_mode else STATUS)
                    transport.inputs.put(frame("GPGGA,120000,2545.0000,N,08022.5000,W,1"))

            feeder = threading.Thread(target=feed, daemon=True)
            feeder.start()
            server = make_server(backend, "test-token")
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 1
                while not backend.state()["status_fresh"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                endpoint = Path(tmp) / "connection.json"
                endpoint.write_text(json.dumps(dict(boat="surveyor", api_version=1,
                                                    url=f"http://127.0.0.1:{server.server_port}",
                                                    token="test-token")))
                with MissionControl.connect(endpoint, boat="surveyor") as mc:
                    with mc.control() as control:
                        plan = Route((Waypoint(25.75, -80.375),), Waypoint(25.75, -80.375), 10)
                        result = control.go_to(SDKWaypoint(25.75, -80.375),
                                               recovery_point=SDKWaypoint(25.75, -80.375),
                                               throttle_pct=10, timeout_s=3)
                        self.assertEqual(result["upload_outcome"], "transmitted")
                        self.assertEqual(result["status"], "completed")
            finally:
                server.shutdown()
                server.server_close()
                running.set()
                feeder.join(timeout=1)
                backend.close()
                thread.join(timeout=1)
            self.assertEqual(transport.sent, upload_bodies(plan) + ["PSEAC,W,0,0,0,", "PSEAC,L,0,0,0,"])
            events = [json.loads(line) for line in path.read_text().splitlines()]
            transitions = [event["data"]["mission"]["status"] for event in events if event["event"] == "mission_transition"]
            self.assertEqual(transitions, ["uploaded", "starting", "running", "completed"])
            self.assertEqual(sum(event["event"] == "mission_upload_frame" for event in events), len(upload_bodies(plan)))


if __name__ == "__main__":
    unittest.main()
