"""Second-pass regressions for uncertain stops and stalled control workers."""
from types import SimpleNamespace
import queue
import threading
import time
import unittest
from unittest.mock import Mock, patch

from boats.bluerobotics.backend.application.runtime import ApplicationRuntime, PendingStopError
from boats.bluerobotics.backend.execution.auto_transfer import AutoTransfer
from boats.bluerobotics.backend.input.joystick import JoystickReader
from boats.bluerobotics.backend.mavlink.telemetry import VehicleTelemetry
from boats.surveyor.backend.controller import ControllerRuntime, SurveyorController
from test_control_safety import vehicle
from test_programmatic_control import lake, point
from test_surveyor_controller import ScriptedTransport, STATUS


def runtime():
    c = vehicle()
    c.lat, c.lon = point(0, 0).lat, point(0, 0).lon
    geometry = SimpleNamespace(lake_geojson=lambda: lake(), safety_padding_m=2)
    return ApplicationRuntime(c, Mock(), inputs=False, geometry=geometry)


class StopDeliveryTests(unittest.TestCase):
    def test_failed_neutral_keeps_control_and_shutdown_blocked_until_delivery(self):
        b = runtime(); c = b.vehicle
        with patch.object(c.transport, 'send'):
            info = b.execution.acquire({'mode': 'live'})
            with patch.object(b.execution.adapter, 'neutral', side_effect=OSError('write failed')) as neutral, \
                 patch.object(c, 'emergency_stop', side_effect=lambda: setattr(c, 'emergency_stopped', True)):
                b.execution.release(info['id'])
                self.assertTrue(b.execution.stopping)
                self.assertEqual(b.execution.last['status'], 'stopping')
                b.execution.tick(time.monotonic() + 1)
                self.assertTrue(b.execution.busy)
                with self.assertRaises(ValueError): b.execution.acquire({'mode': 'live'})
                with self.assertRaises(PendingStopError): b.request_shutdown(confirmed_armed=True)
                self.assertTrue(c.running)
                neutral.side_effect = None
                b.execution.tick(time.monotonic() + 2)
                self.assertFalse(b.execution.stopping)
                self.assertTrue(c.emergency_stopped)

    def test_uncertain_auto_write_still_requires_verified_manual_stop(self):
        b = runtime(); c = b.vehicle
        with patch.object(c.transport, 'send'), patch.object(c, 'upload_mission', return_value=True):
            b.execution.acquire({'mode': 'live'})
            b.execution.adapter.navigation = True
            transfer = AutoTransfer(b.execution, point(0, 5), 1, 1, None)
            b.execution.navigator = transfer
            def uncertain(mode):
                c._confirmed_mode = mode
                return False
            with patch.object(c, 'set_mode', side_effect=uncertain) as mode:
                transfer._upload()
                b.execution.tick()
                self.assertTrue(b.execution.stopping)
                b.execution.tick()
                mode.assert_called_with('MANUAL')


class SurveyorWorkerTests(unittest.TestCase):
    def controller(self, **kwargs):
        transport = ScriptedTransport()
        c = SurveyorController(transport=transport, allow_commands=True, **kwargs)
        c.connect(); c.accept_sentence(STATUS); c.set_thruster_mode(10, 0)
        return c, transport

    def test_callback_exception_stops_motion_and_does_not_escape_worker(self):
        c, transport = self.controller()
        runtime = ControllerRuntime(c, record=False, reconnect_delay=.001)
        calls = []
        def tick():
            if not calls:
                calls.append(True)
                raise TypeError('unexpected callback failure')
            runtime._stop.set()
        runtime.on_tick = tick
        runtime._run()
        self.assertTrue(c.snapshot()['stop_latched'])
        self.assertIn('PSEAC,L,0,0,0,', transport.sent)
        c.close()

    def test_independent_watchdog_stops_motion_while_callback_is_blocked(self):
        c, transport = self.controller(control_lease=.05)
        entered, release = threading.Event(), threading.Event()
        def blocked():
            entered.set(); release.wait(2)
        runtime = ControllerRuntime(c, record=False, on_tick=blocked)
        runtime.start()
        try:
            self.assertTrue(entered.wait(.5))
            deadline = time.monotonic() + .5
            while 'PSEAC,L,0,0,0,' not in transport.sent and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertIn('PSEAC,L,0,0,0,', transport.sent)
        finally:
            release.set(); runtime.close()

    def test_reconnect_delivers_standby_after_losing_active_motion(self):
        c, transport = self.controller()
        c.disconnect(OSError('lost link'))
        c.connect()
        self.assertEqual(transport.sent[-1], 'PSEAC,L,0,0,0,')
        self.assertTrue(c.snapshot()['stop_latched'])
        c.close()

    def test_uncertain_first_motion_write_also_requests_standby_on_reconnect(self):
        transport = ScriptedTransport()
        c = SurveyorController(transport=transport, allow_commands=True)
        c.connect(); c.accept_sentence(STATUS)
        with patch.object(transport, 'send_body', side_effect=OSError('uncertain write')):
            with self.assertRaises(OSError): c.set_thruster_mode(10, 0)
        c.connect()
        self.assertEqual(transport.sent[-1], 'PSEAC,L,0,0,0,')
        c.close()


class InputFreshnessTests(unittest.TestCase):
    def test_delayed_queued_sample_cannot_gain_a_new_input_lease(self):
        b = runtime(); b.manual.active = True
        reader = JoystickReader(b._input_queue)
        with patch('time.monotonic', return_value=100): reader._publish((600, 0, 'GAMEPAD'))
        with patch('time.monotonic', return_value=101), \
             patch.object(b.execution, 'tick', side_effect=b._stop.set):
            b._input_loop()
        self.assertFalse(b.manual.active)
        self.assertEqual(b.manual.throttle, 0)

    def test_missing_hid_reports_cannot_refresh_old_throttle_forever(self):
        samples = []; clock = [100.]
        reader = JoystickReader(queue.Queue(maxsize=1), lambda *sample: samples.append(sample))
        reads = []
        class Pad:
            def open_path(self, path): pass
            def set_nonblocking(self, enabled): pass
            def get_report_descriptor(self):
                return bytes.fromhex('05010905a101150026ff007508950409300931093309348102c0')
            def close(self): pass
            def read(self, *args):
                reads.append(True)
                if len(reads) == 1: return [128, 0, 255, 128]
                clock[0] += .5
                if len(reads) == 3: reader.running = False
                return []
        hid = SimpleNamespace(enumerate=lambda: [dict(usage_page=1, usage=5, path=b'pad')], device=Pad)
        with patch('boats.bluerobotics.backend.input.joystick.hid', hid, create=True), \
             patch('boats.bluerobotics.backend.input.joystick._HID_AVAILABLE', True), \
             patch('time.monotonic', side_effect=lambda: clock[0]):
            reader._run_hid()
        self.assertEqual(samples[-1][2], 'NO JOYSTICK')


class ReconnectRegressionTests(unittest.TestCase):
    def heartbeat(self, component=1):
        return SimpleNamespace(get_type=lambda: 'HEARTBEAT', get_srcSystem=lambda: 1,
            get_srcComponent=lambda: component, autopilot=3, type=11, base_mode=128, custom_mode=0)

    def test_heartbeat_budget_starts_after_connection_establishment(self):
        c = vehicle(); c.connected = False; c.master = None; c._last_vehicle_heartbeat = None
        clock = [100.]; connections = []
        def connect():
            connections.append(True); clock[0] += 5
            c.master = SimpleNamespace(target_system=1, probably_vehicle_heartbeat=lambda msg: True, close=Mock())
            if len(connections) > 1: c.running = False
        def receive(**kwargs):
            c.running = False
            return self.heartbeat()
        with patch('time.monotonic', side_effect=lambda: clock[0]), \
             patch.object(c.transport, 'connect', side_effect=connect), \
             patch.object(c.transport, 'recv_match', side_effect=receive) as recv, \
             patch.object(c.transport, 'send'), patch('time.sleep'):
            VehicleTelemetry(c).run()
        recv.assert_called_once()
        self.assertTrue(c.connected)

    def test_reconnect_cannot_replace_pinned_autopilot_with_companion(self):
        c = vehicle(); c.connected = False; c.vehicle_system = 1
        c.master.probably_vehicle_heartbeat = lambda msg: True
        messages = [self.heartbeat(194), self.heartbeat(1)]
        def receive(**kwargs):
            message = messages.pop(0)
            if not messages: c.running = False
            return message
        with patch.object(c.transport, 'recv_match', side_effect=receive), patch.object(c.transport, 'send'):
            VehicleTelemetry(c).run()
        self.assertEqual(c.autopilot_component, 1)


class NavigationFreshnessTests(unittest.TestCase):
    def test_old_gps_fix_metadata_cannot_authorize_live_control(self):
        b = runtime(); c = b.vehicle
        c._last_fix_at = time.monotonic() - 10
        with patch.object(c.transport, 'send') as send:
            with self.assertRaisesRegex(ValueError, 'GPS fix'):
                b.execution.acquire({'mode': 'live'})
        send.assert_not_called()

    def test_stale_heartbeat_cannot_start_a_live_mission(self):
        b = runtime(); c = b.vehicle
        c._last_vehicle_heartbeat = time.monotonic() - 4
        c.waypoints = [dict(lat=c.lat, lon=c.lon)]
        c.mission_uploaded = True
        with patch.object(c.transport, 'send') as send:
            c._start_mission_worker()
        send.assert_not_called()
        self.assertFalse(c.mission_started)

    def test_lost_live_link_cannot_silently_stage_a_simulated_mission(self):
        b = runtime(); c = b.vehicle
        c.vehicle_system = 1; c.connected = False; c.master = None
        c.waypoints = [dict(lat=c.lat, lon=c.lon)]
        self.assertFalse(c.upload_mission())
        self.assertFalse(c.mission_uploaded)

    def test_lost_live_link_cannot_silently_start_an_offline_simulation(self):
        b = runtime(); c = b.vehicle
        c.vehicle_system = 1; c.connected = False; c.master = None
        c.waypoints = [dict(lat=c.lat, lon=c.lon)]
        c.mission_uploaded = True
        with patch.object(c, 'start_simulated_mission') as simulate:
            c._start_mission_worker()
        simulate.assert_not_called()


class StopConfirmationTests(unittest.TestCase):
    def test_manual_mode_alone_cannot_complete_an_auto_stop_with_failed_neutral(self):
        b = runtime(); c = b.vehicle
        b.execution.adapter = SimpleNamespace(mode="live", neutral=Mock(side_effect=OSError("failed")))
        transfer = AutoTransfer(b.execution, point(0, 5), 1, 1, None)
        transfer.phase = 'travel'; transfer.cancel()
        c._last_vehicle_heartbeat = time.monotonic()
        with patch.object(c, 'set_mode', return_value=True), \
             patch.object(b.execution, 'adapter', SimpleNamespace(mode='live', neutral=Mock(side_effect=OSError('failed'))), create=True):
            self.assertFalse(transfer.poll_stop(time.monotonic()))

    def test_blue_reset_requires_safe_vehicle_state_and_neutral_delivery(self):
        b = runtime(); c = b.vehicle; c.emergency_stopped = True
        c._confirmed_mode = 'AUTO'
        with self.assertRaises(ValueError): b.command('reset_stop', {})
        self.assertTrue(c.emergency_stopped)
        c._confirmed_mode = 'MANUAL'
        with self.assertRaises(ValueError): b.command('reset_stop', {})
        c.stop_requested_at = time.monotonic()
        c.last_manual_send = dict(sent=True, throttle=0, yaw=0, time=c.stop_requested_at - 1)
        with self.assertRaises(ValueError): b.command('reset_stop', {})
        c.last_manual_send['time'] = time.monotonic()
        b.command('reset_stop', {})
        self.assertFalse(c.emergency_stopped)

    def test_surveyor_reset_requires_a_new_standby_report(self):
        c = SurveyorController(transport=ScriptedTransport(), allow_commands=True)
        c.connect(); c.accept_sentence(STATUS); c.stop()
        with self.assertRaises(RuntimeError): c.reset_stop()
        from test_surveyor_controller import frame
        c.accept_sentence(frame('PSEAD,T,0,10,0,,,1,1'))
        with self.assertRaises(RuntimeError): c.reset_stop()
        c.accept_sentence(STATUS); c.reset_stop()
        self.assertFalse(c.snapshot()['stop_latched'])
        c.close()

    def test_surveyor_approach_uses_the_gps_fix_not_an_unrelated_position_sentence(self):
        from boats.surveyor.backend.controller.missions import MissionSession, Route, Waypoint
        from test_surveyor_controller import frame
        c = SurveyorController(transport=ScriptedTransport(), allow_commands=True)
        c.connect(); c.accept_sentence(STATUS)
        c.mission_geometry = SimpleNamespace(lake_geojson=lambda: lake())
        here = point(0, 0)
        session = MissionSession(c, upload_interval=0)
        info = session.upload(Route((Waypoint(here.lat, here.lon),), Waypoint(here.lat, here.lon)), 'owner')
        while session.snapshot()['status'] == 'uploading': session.tick()
        c.accept_sentence(frame('GPGGA,120000,2545.4800,N,08022.3200,W,1'))
        c.accept_sentence(frame('GPGLL,2545.4800,N,08022.4400,W,120000,A'))
        c.transport.sent.clear()
        with self.assertRaises(ValueError): session.start(info['id'], 'owner')
        self.assertEqual(c.transport.sent, [])
        c.close()


class UploadIsolationTests(unittest.TestCase):
    def test_an_old_upload_cannot_continue_after_transport_replacement(self):
        b = runtime(); c = b.vehicle
        c.waypoints = [dict(lat=c.lat, lon=c.lon)]
        def send(kind, *args):
            if kind == 'mission_clear_all': c.link_generation += 1
            elif kind == 'mission_count':
                c._mission_req_queue.put(SimpleNamespace(get_type=lambda: 'MISSION_ACK', type=1))
        with patch.object(c.transport, 'send', side_effect=send) as wire, \
             patch('boats.bluerobotics.backend.vehicle.vehicle.time.sleep'):
            self.assertFalse(c.upload_mission())
        self.assertEqual([call.args[0] for call in wire.call_args_list], ['mission_clear_all'])

    def test_active_auto_mission_cannot_be_cleared_by_a_new_upload(self):
        b = runtime(); c = b.vehicle
        c._confirmed_mode = 'AUTO'
        c.waypoints = [dict(lat=c.lat, lon=c.lon)]
        with patch.object(c.transport, 'send', side_effect=OSError('unexpected hardware write')) as wire:
            self.assertFalse(c.upload_mission())
        wire.assert_not_called()


class AdmissionAndManualStopTests(unittest.TestCase):
    def test_failed_initial_sdk_neutral_is_retained_as_a_pending_stop(self):
        from boats.bluerobotics.backend.vehicle.actuation import LiveActuator
        b = runtime(); c = b.vehicle
        with patch.object(LiveActuator, 'neutral', side_effect=OSError('failed initial neutral')) as neutral, \
             patch.object(c, 'emergency_stop', side_effect=lambda: setattr(c, 'emergency_stopped', True)):
            with self.assertRaises(OSError): b.execution.acquire({'mode': 'live'})
            self.assertIsNone(b.execution.owner)
            self.assertTrue(b.execution.stopping)
            self.assertTrue(c.emergency_stopped)
            neutral.side_effect = None
            b.execution.tick()
            self.assertFalse(b.execution.stopping)

    def test_failed_manual_neutral_latches_and_retries_after_expiry(self):
        from boats.bluerobotics.backend.input.manual_control import ManualControlState
        c = vehicle(); manual = ManualControlState(c)
        manual.set_axes(600, 0, 'GAMEPAD')
        with patch.object(c, 'send_manual_control', side_effect=[True, False, True]) as send, \
             patch.object(c, 'emergency_stop') as stop:
            manual.send_tick()
            manual.zero()
            manual.send_tick()
            stop.assert_called_once()
            manual.send_tick()
        self.assertEqual([call.args for call in send.call_args_list], [(600, 0), (0, 0), (0, 0)])

    def test_vehicle_action_neutral_failure_cannot_leave_controls_unlatched(self):
        b = runtime(); c = b.vehicle
        with patch.object(c.transport, 'send', side_effect=OSError('neutral failed')), \
             patch.object(c, 'emergency_stop', side_effect=lambda: setattr(c, 'emergency_stopped', True)):
            with self.assertRaises((OSError, ValueError)):
                b.commands.command('vehicle_action', {'command': 'arm'})
        self.assertTrue(c.emergency_stopped)
