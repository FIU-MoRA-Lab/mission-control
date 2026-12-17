"""Common workspace backed by Surveyor data and commands, without hardware."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from mcap.reader import make_reader
from rerun.chunk import RrdReader

from boats.surveyor.backend.bridge.workspace import SurveyorWorkspace
from boats.surveyor.backend.controller import SurveyorController
from boats.surveyor.backend.recording import SurveyorRecorder
from boats.surveyor.backend.sensor_service import SensorService
from boats.surveyor.backend.searobotics.native_telemetry import NativeTelemetryStreams
from boats.surveyor.backend.searobotics.network import SurveyorEndpoints
from boats.surveyor.backend.searobotics.commands import encode_sentence
from boats.surveyor.backend.navigation import navigation_state
from test_surveyor_controller import ScriptedTransport, STATUS, frame


class SurveyorRecordingLifecycleTests(unittest.TestCase):
    def workspace(self, path):
        recorder = SurveyorRecorder(path)
        controller = SurveyorController(transport=ScriptedTransport(), recorder=recorder)
        tiles = Mock()
        tiles.metadata.return_value = dict(crs="EPSG:4326", bounds=[-81,25,-80,26], center=[25.758,-80.374])
        backend = SurveyorWorkspace(controller, SensorService(enabled=(), recorder=recorder),
                                    tiles, None, inputs=False)
        self.addCleanup(backend.close)
        return backend

    def test_open_close_pause_and_save_without_record_create_no_files(self):
        for operation in (None, "pause", "save"):
            with self.subTest(operation=operation), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)/"session"
                backend = self.workspace(directory/"events.jsonl")
                backend.start()
                try:
                    backend.controller.accept_sentence(STATUS)
                    backend.visualization.snapshot(backend.state(), [])
                    self.assertEqual(backend.state()["recording_status"], "paused")
                    self.assertFalse(directory.exists())
                    if operation:
                        backend.command("recording_control", {"operation": operation})
                finally:
                    backend.close()
                self.assertFalse(directory.exists())

    def test_record_pause_resume_and_save_preserve_only_admitted_events(self):
        import rerun as rr
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"session"/"events.jsonl"
            backend = self.workspace(path)
            recorder = backend.controller.recorder
            recorder.open(defer_files=True)
            recorder.record("marker", phase="before")
            backend.command("recording_control", {"operation": "record"})
            recorder.record("marker", phase="recording")
            backend.command("recording_control", {"operation": "pause"})
            recorder.record("marker", phase="paused")
            backend.visualization.stream.log("paused_only", rr.Scalars(123))
            backend.command("recording_control", {"operation": "record"})
            recorder.record("marker", phase="resumed")
            backend.command("recording_control", {"operation": "save"})
            events = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([event["data"]["phase"] for event in events], ["recording", "resumed"])
            with path.with_suffix(".mcap").open("rb") as source:
                self.assertEqual([json.loads(message.data) for _, _, message in make_reader(source).iter_messages()], events)
            reader = RrdReader(path.with_suffix(".rrd"))
            chunks = list(reader.stream(store=reader.recordings()[0]))
            self.assertNotIn("/paused_only", {chunk.entity_path for chunk in chunks})
            self.assertEqual(sum(chunk.num_rows for chunk in chunks if chunk.entity_path == "/events/messages"), 2)
            self.assertIn("/surveyor/PSEAD/thrust_pct/schema", {chunk.entity_path for chunk in chunks})


class SurveyorWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"events.jsonl"
        self.recorder=SurveyorRecorder(self.path)
        self.transport=ScriptedTransport()
        self.controller=SurveyorController(transport=self.transport,allow_commands=True,recorder=self.recorder)
        self.tiles=Mock()
        self.tiles.metadata.return_value=dict(crs="EPSG:4326",bounds=[-81,25,-80,26],center=[25.758,-80.374])
        self.backend=SurveyorWorkspace(self.controller,SensorService(enabled=(),recorder=self.recorder),self.tiles,None,inputs=False)
        self.addCleanup(self.backend.close)
        self.recorder.open()
        self.recorder.set_recording(True)
        self.controller.connect()
        self.controller.accept_sentence(STATUS)

    def direct_gps(self, body='GPGGA,120000,2545.000,N,08022.500,W,2,28,0.5,0,M,0,M,,'):
        streams = self.backend.runtime.native_telemetry
        if streams is None:
            streams = NativeTelemetryStreams(SurveyorEndpoints(), self.controller._record)
            streams._status('gps', connected=True)
            self.backend.runtime.native_telemetry = streams
        streams._decode('gps', 'test', encode_sentence(body), bytearray(), time.time_ns())
        return streams

    def test_ui_uses_direct_position_speed_and_preserves_operator_view(self):
        self.controller.accept_sentence(frame('GPGGA,120001,2445.000,N,08022.500,W,1'))
        self.controller.accept_sentence(frame('VCGLL,2645.000,N,08022.500,W,,A'))
        self.controller.accept_sentence(frame('GPVTG,90,T,97,M,5,N,9.26,K,D'))
        self.direct_gps()
        self.direct_gps('GPVTG,90,T,97,M,1,N,1.852,K,D')
        state = self.backend.state()
        self.assertEqual(state['gps_source'], 'direct')
        self.assertTrue(state['gps_position_available'])
        self.assertAlmostEqual(state['lat'], 25.75)
        self.assertAlmostEqual(state['speed'], 1.852/3.6)
        self.assertEqual(state['fix'], 2)
        self.assertEqual(state['satellites'], 28)
        self.assertAlmostEqual(state['operator_navigation']['values']['latitude_deg'], 26.75)
        self.assertNotIn('VCGLL', state['messages'])
        # SDK projection of a workspace HTTP response preserves the original operator feed.
        again = navigation_state(state)
        self.assertEqual(again['operator_navigation'], state['operator_navigation'])
        self.assertEqual(navigation_state(state, gps_source='operator')['messages']['GPGGA']['values']['latitude_deg'], 24.75)

    def test_ui_and_map_do_not_fallback_when_direct_fix_is_stale_or_invalid(self):
        self.controller.accept_sentence(frame('GPGGA,120001,2445.000,N,08022.500,W,1'))
        streams = self.direct_gps()
        self.recorder.flush()
        visualization = self.backend.visualization
        self.assertAlmostEqual(visualization.last_gps[0], 25.75)
        with patch.object(streams, '_clock', return_value=time.monotonic()+1):
            state = self.backend.state()
            self.assertFalse(state['gps_ready'])
            self.assertIsNone(state['lat'])
            self.assertIsNone(state['speed'])
            with patch.object(visualization.stream, 'log') as log:
                visualization.snapshot(state, [])
                self.assertIn('geo/vehicle', [c.args[0] for c in log.call_args_list])
            self.assertIsNone(visualization.last_gps)
        self.direct_gps('GPGGA,120002,,,,,0,,,,M,,M,,')
        self.recorder.flush()
        self.assertIsNone(self.backend.state()['lat'])
        self.assertIsNone(visualization.last_gps)

    def test_operator_events_cannot_move_or_clear_the_direct_map_marker(self):
        self.direct_gps()
        self.recorder.flush()
        visualization = self.backend.visualization
        position = list(visualization.last_gps)
        stamp = visualization.last_gps_ns
        with patch.object(visualization.stream, 'log') as log:
            self.controller.accept_sentence(frame('GPGGA,120001,2445.000,N,08022.500,W,1'))
            self.controller.accept_sentence(frame('VCGLL,2645.000,N,08022.500,W,,A'))
            self.controller.accept_sentence(frame('GPGGA,120002,,,,,0,,,,M,,M,,'))
            self.recorder.flush()
            paths = [c.args[0] for c in log.call_args_list]
        self.assertNotIn('geo/vehicle', paths)
        self.assertIn('/surveyor/GPGGA/latitude_deg', paths)
        self.assertEqual(visualization.last_gps, position)
        self.assertEqual(visualization.last_gps_ns, stamp)

    def test_map_updates_from_direct_cache_while_recording_is_paused(self):
        self.direct_gps()
        self.recorder.flush()
        self.recorder.set_recording(False)
        self.direct_gps('GPGGA,120001,2545.060,N,08022.500,W,2,28,0.5,0,M,0,M,,')
        state = self.backend.state()
        visualization = self.backend.visualization
        with patch.object(visualization.stream, 'log') as log:
            visualization.snapshot(state, [])
            self.assertIn('geo/vehicle', [c.args[0] for c in log.call_args_list])
        self.assertAlmostEqual(visualization.last_gps[0], 25.751)
        self.assertEqual(visualization.last_gps_ns, state['navigation']['position']['received_ns'])
        stamp = visualization.last_gps_ns
        visualization.snapshot(self.backend.state(), [])
        self.assertEqual(visualization.last_gps_ns, stamp)

    def test_catalog_and_chrome_use_surveyor_fields_without_invented_values(self):
        state=self.backend.state()
        self.assertEqual(state["boat"],"surveyor")
        self.assertEqual(state["mode"],"Standby")
        self.assertIsNone(state["speed"])
        self.assertIsNone(state["lat"])
        self.assertFalse(state["arming_supported"])
        self.assertTrue(state["chart_presets"])
        self.assertTrue(all(field["id"].startswith(("/surveyor/","/input/joystick/")) for field in state["field_catalog"]))
        self.assertFalse(any("mavlink" in field["id"].lower() for field in state["field_catalog"]))
        self.assertTrue(state["session_directory"])

    def test_battery_percentage_uses_fresh_nmea_charge_counters(self):
        self.assertIsNone(self.backend.state()["battery_pct"])
        self.controller.accept_sentence(frame("PSEAB,28.3,53358,0.9,22.2,4242"))
        self.assertAlmostEqual(self.backend.state()["battery_pct"], 92.6354166667)
        with patch.object(self.controller, "_clock", return_value=time.monotonic()+4):
            self.assertIsNone(self.backend.state()["battery_pct"])
        for remaining, used, expected in [(0, 57600, 0), (57600, 0, 100),
                                         (0, 0, None), (-1, 10, None),
                                         (10, -1, None), (10, "", None), ("", 10, None)]:
            with self.subTest(remaining=remaining, used=used):
                self.controller.accept_sentence(frame(f"PSEAB,28.3,{remaining},0.9,22.2,{used}"))
                self.assertEqual(self.backend.state()["battery_pct"], expected)

    def test_native_thruster_control_owns_scope_and_pausing_requests_standby(self):
        self.backend.command("ui_thruster",dict(thrust=20,thrust_diff=-10))
        self.assertIn("PSEAC,T,0,20,-10,",self.transport.sent)
        self.assertEqual(self.backend.state()["control"]["label"],"Native Surveyor UI")
        self.backend.command("manual_active",dict(active=False))
        self.assertEqual(self.transport.sent[-1],"PSEAC,L,0,0,0,")
        self.assertIsNone(self.backend.state()["control"])

    def test_paused_and_saved_recording_allow_modes_and_joystick_without_resuming(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        for operation in ("pause", "save"):
            with self.subTest(operation=operation):
                self.backend.command("recording_control", {"operation": operation})
                self.assertFalse(self.recorder.recording)
                for action, data, body in [
                    ("ui_heading", dict(thrust=20, degrees=90), "PSEAC,C,90,20,,"),
                    ("ui_speed", dict(speed_knots=1.5, degrees=90), "PSEAC,G,90,1.5,,"),
                    ("ui_mode", dict(mode="compass_cal"), "PSEAC,3,,,,"),
                ]:
                    self.backend.command(action, data)
                    self.assertEqual(self.transport.sent[-1], body)
                    self.backend.command("ui_mode", dict(mode="standby"))
                self.backend._joystick_sample(0, 0, "GAMEPAD", {})
                self.backend.command("manual", {})
                self.backend._joystick_sample(500, -250, "GAMEPAD", {})
                with patch.object(self.backend._stop_ui, "wait", side_effect=[False, True]):
                    self.backend._loop()
                self.assertEqual(self.transport.sent[-1], "PSEAC,T,0,50,-25,")
                self.backend.command("manual_active", dict(active=False))
                self.assertFalse(self.recorder.recording)
                self.assertIsNone(self.recorder.error)

    def test_recorder_exceptions_do_not_disable_joystick_or_revoke_owner(self):
        with patch.object(self.recorder, "record", side_effect=OSError("disk full")):
            self.backend._joystick_sample(0, 0, "GAMEPAD", {})
            self.backend.command("manual", {})
            owner = self.backend._ui_id
            for thrust in (100, 300, 500):
                self.backend._joystick_sample(thrust, -100, "GAMEPAD", {})
                self.backend._last_input_record = 0
                with patch.object(self.backend._stop_ui, "wait", side_effect=[False, True]):
                    self.backend._loop()
                self.backend._tick()
                self.assertEqual(self.backend._ui_id, owner)
                self.assertTrue(self.backend._manual_active)
                self.assertFalse(self.controller.snapshot()["stop_latched"])
            self.assertEqual(self.transport.sent[-1], "PSEAC,T,0,50,-10,")
            self.assertIn("disk full", self.backend.state()["recording_error"])
            self.backend.command("manual_active", dict(active=False))
            self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_ui_polls_do_not_renew_an_sdk_owner(self):
        identifier=self.backend.command("acquire",{"label":"SDK"})["id"]
        before=self.backend._owner["until"]
        self.backend.state(refresh_ui=True)
        self.backend.state(refresh_ui=False)
        self.assertEqual(self.backend._owner["until"],before)
        with self.assertRaises(RuntimeError): self.backend.command("ui_thruster",dict(thrust=20,thrust_diff=0))
        self.assertEqual(self.backend._owner["id"],identifier)
        self.assertEqual(self.transport.sent,[])

    def test_native_navigation_modes_use_owned_commands(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        for mode, body in [("hypack", "PSEAC,I,,,,")]:
            with self.subTest(mode=mode):
                self.backend.command("ui_mode", {"mode": mode})
                self.assertEqual(self.transport.sent[-1], body)
                self.assertEqual(self.backend.state()["control"]["label"], "Native Surveyor UI")
                self.backend.command("ui_mode", {"mode": "standby"})
                self.assertIsNone(self.backend.state()["control"])

    def test_waypoint_mode_requires_a_validated_upload(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        with self.assertRaisesRegex(RuntimeError, "validated route"):
            self.backend.command("ui_mode", {"mode": "waypoint"})
        self.assertNotIn("PSEAC,W,0,0,0,", self.transport.sent)

    def test_unverified_modes_cannot_send_commands(self):
        for mode in ["speed", "thrusters_on", "thrusters_off"]:
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.backend.command("ui_mode", {"mode": mode})
        self.assertEqual(self.transport.sent, [])

    def test_ui_sensor_power_does_not_pause_manual_control(self):
        self.backend._joystick_sample(0,0,"GAMEPAD",{})
        self.backend.command("manual", {})
        self.backend.command("ui_power", {"device":"sonar", "enabled":False})
        self.assertTrue(self.backend._manual_active)
        self.assertEqual(self.transport.sent[-1], "PSEAC,,,,,SONAR_OFF")
        self.assertIsNotNone(self.controller.snapshot()["control_lease_remaining_s"])
        self.backend.command("ui_power", {"device":"thrusters", "enabled":False})
        self.assertFalse(self.backend._manual_active)
        self.assertIsNone(self.backend._ui_id)
        self.assertIsNone(self.backend.state()["control"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,THR_OFF")

    def test_ui_speed_and_calibration_dispatch(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        self.backend.command("ui_speed", {"speed_knots":1.5,"degrees":90})
        self.assertEqual(self.transport.sent[-1], "PSEAC,G,90,1.5,,")
        self.backend.command("ui_mode", {"mode":"compass_cal"})
        self.assertEqual(self.transport.sent[-1], "PSEAC,3,,,,")

    def test_joystick_requires_connection_and_centered_sticks(self):
        with self.assertRaises(ValueError): self.backend.command("manual",{})
        self.backend._joystick_sample(500,0,"GAMEPAD",{})
        with self.assertRaises(ValueError): self.backend.command("manual",{})
        self.assertEqual(self.transport.sent,[])
        self.backend._joystick_sample(0,0,"GAMEPAD",{})
        self.backend.command("manual",{})
        self.assertTrue(self.backend.state()["manual"]["active"])
        before=self.backend._last_ui
        self.backend._ui_command("thruster",dict(thrust=0,thrust_diff=0),touch_ui=False)
        self.assertEqual(self.backend._last_ui,before)

    def test_missing_ui_heartbeat_stops_manual_control_even_with_fresh_hid(self):
        self.backend._joystick_sample(0,0,"GAMEPAD",{})
        self.backend.command("manual",{})
        self.backend._last_ui=time.monotonic()-1
        with patch.object(self.backend._stop_ui,"wait",side_effect=[False,True]): self.backend._loop()
        self.assertFalse(self.backend._manual_active)
        self.assertIsNone(self.backend._ui_id)
        self.assertEqual(self.transport.sent[-1],"PSEAC,L,0,0,0,")

    def test_recording_joystick_booleans_does_not_block_thruster_control(self):
        # The first connected HID sample is recorded even before manual control
        # is enabled. A visualization exception here used to fail the recorder
        # and make the controller reject every subsequent motion request.
        self.backend._joystick_sample(0,0,"GAMEPAD",dict(left_x=0.,left_y=0.,right_x=0.,right_y=0.))
        with patch.object(self.backend._stop_ui,"wait",side_effect=[False,True]): self.backend._loop()
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            if self.recorder.error or any(field["id"]=="/input/joystick/active" for field in self.backend.visualization.catalog()): break
            time.sleep(.01)
        self.assertIsNone(self.recorder.error)
        field=next(field for field in self.backend.visualization.catalog() if field["id"]=="/input/joystick/active")
        self.assertEqual(field["data_type"],"bool")
        self.backend.command("manual",{})
        self.backend._joystick_sample(500,-250,"GAMEPAD",dict(left_x=0.,left_y=.5,right_x=-.25,right_y=0.))
        self.backend._last_input_record=0
        with patch.object(self.backend._stop_ui,"wait",side_effect=[False,True]): self.backend._loop()
        self.assertIn("PSEAC,T,0,50,-25,",self.transport.sent)
        self.backend.command("manual_active",dict(active=False))
        self.backend.close()
        self.assertIsNone(self.recorder.error)
        self.assertTrue(self.path.exists())
        self.assertTrue(self.path.with_suffix(".rrd").exists())
        self.assertEqual(self.transport.sent[-1],"PSEAC,L,0,0,0,")

    def test_renderer_stall_cannot_block_stick_control_or_http_state(self):
        import threading
        locked=threading.Event(); release=threading.Event(); done=threading.Event(); errors=[]
        def renderer():
            with self.backend.visualization.lock:
                locked.set(); release.wait(3)
        blocked=threading.Thread(target=renderer); blocked.start(); self.assertTrue(locked.wait(1))
        def operate():
            try:
                self.backend._joystick_sample(0,0,"GAMEPAD",{})
                self.backend.command("manual",{})
                self.backend._joystick_sample(500,-500,"GAMEPAD",{})
                with patch.object(self.backend._stop_ui,"wait",side_effect=[False,True]): self.backend._loop()
                self.backend.state()
                self.backend.joystick_state()
            except Exception as exc: errors.append(exc)
            finally: done.set()
        control=threading.Thread(target=operate); control.start()
        try:
            self.assertTrue(done.wait(.5),"Rerun lock blocked the live control/state path")
            self.assertEqual(errors,[])
            self.assertIn("PSEAC,T,0,50,-50,",self.transport.sent)
        finally:
            release.set(); blocked.join(2); control.join(2)

    def test_left_y_and_right_x_drive_independent_thrust_and_difference(self):
        self.backend._joystick_sample(0,0,"GAMEPAD",{})
        self.backend.command("manual",{})
        for thrust,difference,expected_thrust,expected_difference in ((1000,0,100,0),(0,1000,0,100),(-1000,0,-100,0),(0,-1000,0,-100),(500,0,50,0),(0,-500,0,-50)):
            with self.subTest(thrust=thrust,difference=difference):
                self.backend._joystick_sample(thrust,difference,"GAMEPAD",{})
                with patch.object(self.backend._stop_ui,"wait",side_effect=[False,True]): self.backend._loop()
                target=self.backend.joystick_target(thrust,difference)
                self.assertEqual(self.transport.sent[-1],f"PSEAC,T,0,{target['thrust']},{target['thrust_diff']},")
                self.assertEqual(target["thrust"],expected_thrust)
                self.assertEqual(target["thrust_diff"],expected_difference)

    def test_manual_scheduler_uses_latest_target_and_skips_missed_ticks(self):
        # Simulated time avoids an OS-scheduling-dependent latency assertion.
        # Include slow writes to catch work+sleep drift and catch-up bursts.
        now = [time.monotonic()]
        clock = Mock()
        clock.monotonic.side_effect = lambda: now[0]
        waits = []
        sends = []
        original_send = self.transport.send_body
        def send(body):
            result = original_send(body)
            sends.append(now[0])
            now[0] += .012 if len(sends) == 1 else .120
            return result
        def wait(timeout):
            waits.append(timeout)
            if len(waits) == 4:
                return True
            now[0] += timeout
            # Multiple reports in a tick collapse to the newest position.
            for thrust in (100, 300, 700):
                self.backend._joystick_sample(thrust, 0, "GAMEPAD", {})
            return False
        with patch("boats.surveyor.backend.bridge.workspace.time", clock):
            self.backend._joystick_sample(0,0,"GAMEPAD",{})
            self.backend.command("manual",{})
            self.transport.send_body = send
            with patch.object(self.backend._stop_ui, "wait", side_effect=wait):
                self.backend._loop()
        self.assertAlmostEqual(waits[0], .050, places=6)
        self.assertAlmostEqual(waits[1], .038, places=6)
        self.assertEqual(waits[2], 0)
        self.assertAlmostEqual(sends[1]-sends[0], .050, places=6)
        self.assertEqual(self.transport.sent[-3:], ["PSEAC,T,0,70,0,"] * 3)


    def test_local_route_edit_save_load_and_recovery_send_no_boat_commands(self):
        self.backend.command("add_waypoint",dict(lat=25.75,lon=-80.37))
        self.backend.command("recovery_point",dict(lat=25.74,lon=-80.36))
        self.backend.command("mission_throttle",dict(percent=25))
        route=Path(self.temp.name)/"route.json"
        self.backend.command("save",dict(path=str(route)))
        self.backend.command("clear",{})
        self.backend.command("load",dict(path=str(route)))
        state=self.backend.state()
        self.assertEqual(state["waypoints"],[dict(lat=25.75,lon=-80.37)])
        self.assertEqual(state["mission_throttle_pct"],25)
        self.assertEqual(state["recovery_point"],dict(lat=25.74,lon=-80.36))
        self.assertEqual(self.transport.sent,[])

    def test_sdk_draft_and_map_move_share_the_same_points(self):
        first = dict(lat=25.75, lon=-80.37)
        second = dict(lat=25.751, lon=-80.37)
        self.backend.command("route_set", {"waypoints": [first]})
        self.backend.command("move_waypoint", dict(second, index=0))
        self.assertEqual(self.backend.command("route_get", {})["waypoints"], [second])
        self.assertEqual(self.backend.state()["waypoints"], [second])
        self.assertEqual(self.transport.sent, [])

    def test_constant_input_states_are_compacted_visually_but_all_events_are_recorded(self):
        for _ in range(5): self.recorder.record("joystick",active=False,requested_throttle=0,requested_difference=0)
        self.backend.close()
        with self.path.with_suffix(".mcap").open("rb") as source:
            events=[json.loads(message.data) for _,_,message in make_reader(source).iter_messages()]
        self.assertEqual(sum(event["event"]=="joystick" for event in events),5)
        reader=RrdReader(self.path.with_suffix(".rrd"))
        state_rows=sum(chunk.num_rows for chunk in reader.stream(store=reader.recordings()[0]) if chunk.entity_path=="/input/joystick/active")
        self.assertEqual(state_rows,1)

    def test_source_events_write_mcap_rrd_and_jsonl_with_real_plot_values(self):
        self.controller.accept_sentence(frame("PSEAA,1,2,235,0,35,0,0,-1,0"))
        self.controller.accept_sentence(frame("GPGGA,120000,2545.000,N,08022.500,W,1,08,1,0,M,0,M,,"))
        self.direct_gps()
        self.recorder.record("sensor_sample",sensor="exo2",acquired_ns=time.time_ns(),data={"readings":[dict(code=1,value=7.2,name="Example sonde field",unit="mg/L")]})
        self.backend.close()
        self.assertIsNone(self.recorder.error)
        for suffix in (".jsonl",".mcap",".rrd"): self.assertTrue(self.path.with_suffix(suffix).exists())
        with self.path.with_suffix(".mcap").open("rb") as source:
            events=[json.loads(message.data) for _,_,message in make_reader(source).iter_messages()]
        self.assertTrue(any(event["data"].get("values",{}).get("heading_magnetic_deg")==235 for event in events))
        reader=RrdReader(self.path.with_suffix(".rrd"))
        paths={chunk.entity_path for chunk in reader.stream(store=reader.recordings()[0])}
        self.assertIn("/geo/vehicle",paths)
        self.assertIn("/surveyor/PSEAA/heading_magnetic_deg",paths)
        self.assertIn("/sensors/exo2/1_0",paths)
        field=next(f for f in self.backend.visualization.catalog() if f["id"]=="/sensors/exo2/1_0")
        self.assertEqual(field["unit"],"mg/L")

    def test_jsonl_replay_never_sends_motion_or_merges_heron_fields(self):
        source=Path(self.temp.name)/"old.jsonl"
        source.write_text(json.dumps(dict(boat="surveyor",event="telemetry",timestamp_ns=time.time_ns(),data=dict(sentence_type="PSEAD",raw=STATUS,values=dict(thrust_pct=33))))+"\n")
        info=self.backend.command("load_recording",dict(path=str(source)))
        self.assertEqual(info["messageCount"],1)
        self.assertTrue(all(f["id"].startswith(("/surveyor/","/input/joystick/")) for f in info["field_catalog"]))
        self.assertEqual(self.transport.sent,[])
        self.assertTrue(Path(info["rerun_path"]).exists())

    def test_rrd_replay_preserves_geography_and_uses_surveyor_plot_units(self):
        self.controller.accept_sentence(frame("PSEAA,1,2,235,0,35,0,0,-1,0"))
        self.recorder.flush()
        self.controller.set_thruster_mode(20, 0)
        self.backend.close()
        from boats.surveyor.backend.visualization import open_rrd
        target=Path(self.temp.name)/"replayed.rrd"
        info=open_rrd(self.path.with_suffix(".rrd"),destination=target)
        field=next(field for field in info["field_catalog"] if field["id"]=="/surveyor/PSEAA/heading_magnetic_deg")
        self.assertEqual(field["unit"],"°")
        self.assertEqual(field["data_type"], "number")
        fields = {item["id"]: item for item in info["field_catalog"]}
        self.assertEqual(fields["/surveyor/PSEAD/link_has_control"]["data_type"], "bool")
        self.assertEqual(fields["/surveyor/commands/sent_body"]["data_type"], "text")
        commands = []
        for chunk in RrdReader(target).stream():
            if chunk.entity_path == "/surveyor/commands/sent_body":
                batch = chunk.to_record_batch()
                for index, column in enumerate(batch.schema):
                    if (column.metadata or {}).get(b"rerun:component") == b"value":
                        commands.extend(value for values in batch.column(index).to_pylist() if values for value in values)
        self.assertEqual(commands[0], "PSEAC,T,0,20,0,")
        self.assertTrue(target.exists())
        self.assertNotEqual(info["recording_id"],self.backend.visualization.stream.disk.get_recording_id())


class SurveyorNativeBridgeTests(unittest.TestCase):
    def test_managed_workspace_streams_to_rerun_controls_and_finalizes_all_formats(self):
        self.check_managed_workspace(record=True)

    def test_managed_workspace_without_record_creates_no_recording_files(self):
        self.check_managed_workspace(record=False)

    def check_managed_workspace(self, *, record):
        import os
        import selectors
        import socket
        import subprocess
        import sys
        import threading
        import requests
        import rerun as rr
        from backend.paths import ROOT

        receiver=rr.RecordingStream("surveyor-workspace-test-receiver")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1",0)); grpc_port=probe.getsockname()[1]
        rr.serve_grpc(grpc_port=grpc_port,recording=receiver,server_memory_limit="32MiB")
        url=f"rerun+http://127.0.0.1:{grpc_port}/proxy"
        finished=threading.Event()
        listener=socket.socket(); listener.bind(("127.0.0.1",0)); listener.listen(); listener.settimeout(.2)
        sent=[]
        def boat():
            while not finished.is_set():
                try: connection,_=listener.accept()
                except socket.timeout: continue
                with connection:
                    connection.settimeout(.05)
                    while not finished.is_set():
                        try:
                            connection.sendall((STATUS+"\r\n"+frame("PSEAA,1,2,235,0,35,0,0,-1,0")+"\r\n").encode())
                            try:
                                data=connection.recv(4096)
                                if not data: break
                                sent.append(data)
                            except socket.timeout: pass
                        except OSError: break
        thread=threading.Thread(target=boat,daemon=True); thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp); log=path/"events.jsonl"; endpoint=path/"connection.json"
                process=subprocess.Popen([sys.executable,"-m","boats.surveyor.backend.bridge","--workspace","--allow-commands",
                    "--host","127.0.0.1","--port",str(listener.getsockname()[1]),"--rerun-url",url,"--managed","--no-ip-setup",
                    "--no-inputs","--log",str(log),"--sensors"],cwd=ROOT,env=dict(os.environ,SURVEYOR_ENDPOINT_FILE=str(endpoint),MISSION_CONTROL_CACHE_DIR=str(path/"cache")),
                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                try:
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout,selectors.EVENT_READ)
                        self.assertTrue(selector.select(timeout=15),"Workspace did not announce readiness")
                    line=process.stdout.readline()
                    if not line:
                        process.wait(timeout=3)
                        self.fail(process.stderr.read())
                    ready=json.loads(line)
                    self.assertEqual(ready["boat"],"surveyor")
                    self.assertIn("center",ready["basemap"])
                    packet=json.loads(process.stdout.readline())
                    self.assertEqual(packet["event"],"joystick")
                    self.assertNotIn("token",packet)
                    # Deliberately stop consuming the display pipe; a full pipe
                    # must not stall HTTP polling, commands or backend shutdown.
                    time.sleep(.3)
                    root=ready["url"]; headers={"Authorization":"Bearer "+ready["token"]}
                    session=requests.Session(); session.trust_env=False
                    self.addCleanup(session.close)
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline:
                        state=session.get(root+"/state",headers=headers,timeout=2).json()
                        if state["status_fresh"] and state["heading"]==235: break
                        time.sleep(.05)
                    self.assertTrue(state["status_fresh"])
                    self.assertEqual(state["heading"],235)
                    self.assertEqual(sent,[],"Opening the app sent a vehicle command")
                    def command(action,**data):
                        response=session.post(root+"/command",headers=headers,json=dict(action=action,**data),timeout=5)
                        self.assertEqual(response.status_code,200,response.text)
                        return response.json()
                    if record:
                        command("recording_control", operation="record")
                    fields=state["chart_presets"][1]["visible_fields"]
                    command("configure_plots",source="live",visible_fields=fields,preset="controls")
                    command("ui_thruster",thrust=10,thrust_diff=0)
                    command("manual_active",active=False)
                    deadline=time.monotonic()+2
                    while time.monotonic()<deadline and not sent: time.sleep(.02)
                    self.assertIn(b"PSEAC,T,0,10,0,",b"".join(sent))
                    process.stdin.close(); process.wait(timeout=15)
                    self.assertEqual(process.returncode,0,process.stderr.read())
                    self.assertFalse(endpoint.exists())
                    for suffix in (".jsonl",".mcap",".rrd"):
                        self.assertEqual(log.with_suffix(suffix).exists(), record)
                        self.assertFalse(log.with_suffix(suffix + ".part").exists())
                finally:
                    if process.poll() is None: process.kill(); process.wait(timeout=5)
                    for stream in (process.stdin,process.stdout,process.stderr): stream.close()
        finally:
            finished.set(); thread.join(timeout=2); listener.close(); receiver.disconnect()
