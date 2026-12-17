"""Regression coverage for control failures found in the repository safety audit."""
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from boats.bluerobotics.backend.application.runtime import ApplicationRuntime, PendingStopError
from boats.bluerobotics.backend.input.manual_control import ManualControlState
from boats.bluerobotics.backend.mavlink.telemetry import VehicleTelemetry
from boats.bluerobotics.backend.vehicle.vehicle import Vehicle
from boats.bluerobotics.backend.vehicle.actuation import LiveActuator
from boats.bluerobotics.backend.vehicle.input_calibration import PARAMETERS, pwm
from boats.bluerobotics.backend.execution.auto_transfer import AutoTransfer
from boats.bluerobotics.backend.mapping.constraints import OperatingArea
from boats.bluerobotics.backend.models import Waypoint
from boats.surveyor.backend.controller import SurveyorController
from boats.surveyor.backend.controller.missions import MissionSession, Route, Waypoint as SurveyPoint
from control_fixtures import input_parameters
from test_programmatic_control import lake, point
from test_surveyor_controller import ScriptedTransport, frame


def calibration(now=None, steer=0):
    return input_parameters(now, steer=steer, low=1100, high=1900)


def vehicle():
    with patch('boats.bluerobotics.backend.mavlink.transport.SessionRecorder'):
        c = Vehicle()
    c.master = SimpleNamespace(target_system=1, target_component=1, close=Mock())
    c.connected = c._confirmed_armed = True
    c.autopilot_component = 1
    c.mode_str = c._confirmed_mode = 'MANUAL'
    c._last_vehicle_heartbeat = c._last_position_at = c._last_heading_at = c._last_fix_at = time.monotonic()
    c._control_parameters = calibration()
    c.fix_type = 3
    return c


class InputSafetyTests(unittest.TestCase):
    def test_sender_expires_throttle_when_input_worker_is_not_running(self):
        c = vehicle()
        m = ManualControlState(c)
        with patch('boats.bluerobotics.backend.input.manual_control.time.monotonic', return_value=100):
            m.set_axes(600, 0, 'GAMEPAD')
        with patch.object(c, 'send_manual_control') as send, \
             patch('boats.bluerobotics.backend.input.manual_control.time.monotonic', return_value=100.8):
            m.send_tick()
        send.assert_called_once_with(0, 0)
        self.assertEqual(m.throttle, 0)

    def test_failed_nonzero_send_neutralizes_and_latches_stop(self):
        c = vehicle(); m = ManualControlState(c)
        m.set_axes(600, 0, 'GAMEPAD')
        with patch.object(c, 'send_manual_control', side_effect=[False, True]) as send, \
             patch.object(c, 'emergency_stop') as stop:
            m.send_tick()
        self.assertEqual([call.args for call in send.call_args_list], [(600, 0), (0, 0)])
        self.assertEqual(m.throttle, 0)
        stop.assert_called_once()

    def test_invalid_sample_does_not_partially_replace_axes(self):
        m = ManualControlState(vehicle())
        m.set_axes(100, 200, 'GAMEPAD')
        with self.assertRaises(ValueError):
            m.set_axes(600, float('nan'), 'GAMEPAD')
        self.assertEqual((m.throttle, m.yaw), (100, 200))

    def test_worker_fault_latches_stop_and_clears_throttle(self):
        c = vehicle()
        b = ApplicationRuntime(c, Mock(), inputs=False)
        b.manual.active = True
        b.manual.set_axes(600, 0, 'GAMEPAD')
        b._input_queue.put((float('nan'), 0, 'GAMEPAD'))
        def stop_tick():
            b._stop.set()
        with patch.object(c, 'emergency_stop', side_effect=lambda: setattr(c, 'emergency_stopped', True)), \
             patch.object(b.execution, 'tick', side_effect=stop_tick):
            b._input_loop()
        self.assertFalse(b.manual.active)
        self.assertEqual((b.manual.throttle, b.manual.yaw), (0, 0))
        self.assertTrue(c.emergency_stopped)

    def test_uncalibrated_or_stale_input_cannot_send_motion(self):
        for values in ({}, calibration(now=0)):
            c = vehicle(); c._control_parameters = values
            with patch.object(c.transport, 'send') as send:
                self.assertFalse(c.send_manual_control(600, 0))
            send.assert_not_called()

    def test_invalid_neutral_parameters_cannot_crash_stop_output(self):
        c = vehicle()
        c._control_parameters['RC1_TRIM'] = (float('nan'), time.monotonic())
        c._control_parameters['RC3_TRIM'] = (9000, time.monotonic())
        with patch.object(c.transport, 'send') as send:
            self.assertTrue(c.send_manual_control(0, 0))
        self.assertEqual(send.call_args_list[0].args, ('manual_control', 1, 0, 0, 0, 0, 0))
        self.assertEqual(send.call_args_list[1].args[3:6], (0, 0, 0))

    def test_nonstandard_channel_mapping_cannot_drive_the_wrong_channels(self):
        c = vehicle()
        c._control_parameters['RCMAP_ROLL'] = (2, time.monotonic())
        with patch.object(c.transport, 'send') as send:
            self.assertFalse(c.send_manual_control(600, 0))
            send.assert_not_called()
            self.assertTrue(c.send_manual_control(0, 0))
        self.assertEqual(send.call_args_list[-1].args[3:6], (0, 0, 0))

    def test_pwm_uses_asymmetric_trim_ranges_and_reversal(self):
        values = calibration(now=100)
        values['RC1_TRIM'] = (1400, 100)
        self.assertEqual(pwm(values, 1, 500, 100), 1650)
        self.assertEqual(pwm(values, 1, -500, 100), 1250)
        values['RC1_REVERSED'] = (1, 100)
        self.assertEqual(pwm(values, 1, 500, 100), 1250)

    def test_sdk_rejects_unknown_or_paddle_steering_configuration(self):
        for values in ({}, calibration(steer=1)):
            c = vehicle(); c._control_parameters = values
            a = LiveActuator(c, Waypoint(0, 0), 0); a.testing_without_gps = True
            with patch.object(c.transport, 'send') as send:
                with self.assertRaises(ValueError):
                    a.apply({'kind': 'axes', 'throttle': .5, 'steering': 0}, .05)
                send.assert_not_called()
                a.neutral()
                send.assert_called_once_with('manual_control', 1, 0, 0, 0, 0, 0)


class TelemetrySafetyTests(unittest.TestCase):
    def test_foreign_system_and_component_cannot_update_control_state(self):
        c = vehicle(); receiver = VehicleTelemetry(c)
        for system, component in ((2, 1), (1, 194)):
            for kind in ('GLOBAL_POSITION_INT', 'HEARTBEAT', 'ATTITUDE', 'MISSION_ACK', 'PARAM_VALUE'):
                message = SimpleNamespace(get_type=lambda: kind, get_srcSystem=lambda: system,
                                          get_srcComponent=lambda: component)
                receiver.accept(message)
        self.assertEqual((c.lat, c.lon), (0, 0))
        self.assertTrue(c._mission_req_queue.empty())

    def test_selected_system_position_is_accepted(self):
        c = vehicle()
        message = SimpleNamespace(get_type=lambda: 'GLOBAL_POSITION_INT', get_srcSystem=lambda: 1,
                                  get_srcComponent=lambda: 1, lat=100000000, lon=200000000, hdg=9000)
        VehicleTelemetry(c).accept(message)
        self.assertEqual((c.lat, c.lon), (10, 20))

    def test_broken_link_is_invalidated_and_reconnected_with_backoff(self):
        c = vehicle()
        def reconnect():
            self.assertFalse(c.connected)
            self.assertTrue(c.emergency_stopped)
            self.assertEqual(c._control_parameters, {})
            self.assertIsNone(c._confirmed_mode)
            c.running = False
            c.master = SimpleNamespace(target_system=1)
        with patch.object(c.transport, 'recv_match', side_effect=[OSError('broken'), None]), \
             patch.object(c.transport, 'connect', side_effect=reconnect) as connect, \
             patch('boats.bluerobotics.backend.mavlink.telemetry.time.sleep') as sleep:
            VehicleTelemetry(c).run()
        connect.assert_called_once()
        sleep.assert_called_once_with(.25)

    def test_recovered_link_reissues_stop_instead_of_resuming_motion(self):
        c = vehicle()
        heartbeat = SimpleNamespace(get_type=lambda: 'HEARTBEAT', get_srcSystem=lambda: 1,
            get_srcComponent=lambda: 1, autopilot=3, type=11, base_mode=128, custom_mode=10)
        calls = []
        def receive(**kwargs):
            if not calls:
                calls.append('lost')
                raise OSError('lost link')
            c.running = False
            return heartbeat
        def connect():
            c.master = SimpleNamespace(target_system=1, probably_vehicle_heartbeat=lambda message: True)
        with patch.object(c.transport, 'recv_match', side_effect=receive), \
             patch.object(c.transport, 'connect', side_effect=connect), \
             patch.object(c.transport, 'send'), patch.object(c, 'emergency_stop') as stop, \
             patch('boats.bluerobotics.backend.mavlink.telemetry.time.sleep'):
            VehicleTelemetry(c).run()
        stop.assert_called_once()
        self.assertTrue(c.emergency_stopped)

    def test_calibration_requests_include_every_required_input_parameter(self):
        c = vehicle()
        with patch.object(c.transport, 'send') as send:
            VehicleTelemetry(c)._request_input_calibration()
        self.assertEqual({call.args[3].decode() for call in send.call_args_list}, set(PARAMETERS))


class StopSafetyTests(unittest.TestCase):
    def transfer(self):
        c = vehicle(); c._confirmed_mode = 'AUTO'
        c.set_mode = Mock(return_value=False)
        s = SimpleNamespace(adapter=SimpleNamespace(mode='live', neutral=Mock()), vehicle=c)
        transfer = AutoTransfer(s, None, 1, 1, None); transfer.phase = 'travel'
        return c, transfer

    def test_failed_mode_request_is_retried_and_stale_manual_cannot_confirm_stop(self):
        c, transfer = self.transfer()
        self.assertTrue(transfer.cancel())
        now = transfer.stop_started
        self.assertFalse(transfer.poll_stop(now))
        self.assertFalse(transfer.poll_stop(now + .3))
        self.assertEqual(c.set_mode.call_count, 2)
        c._confirmed_mode = 'MANUAL'
        c._last_vehicle_heartbeat = now - 1
        self.assertFalse(transfer.poll_stop(now + .6))
        c._last_vehicle_heartbeat = now + .6
        self.assertTrue(transfer.poll_stop(now + .6))

    def test_unconfirmed_stop_escalates_once_without_reporting_completion(self):
        c, transfer = self.transfer(); transfer.cancel()
        with patch.object(c, 'emergency_stop') as stop:
            self.assertFalse(transfer.poll_stop(transfer.stop_started + 8))
            self.assertFalse(transfer.poll_stop(transfer.stop_started + 9))
        stop.assert_called_once()

    def test_release_blocks_new_control_until_fresh_stop_confirmation(self):
        c = vehicle(); c.lat, c.lon = point(0, 0).lat, point(0, 0).lon
        geometry = SimpleNamespace(lake_geojson=lambda: lake(), safety_padding_m=2)
        b = ApplicationRuntime(c, Mock(), geometry=geometry, inputs=False)
        with patch.object(c.transport, 'send'):
            info = b.execution.acquire({'mode': 'live'})
            transfer = AutoTransfer(b.execution, point(0, 5), 1, 1, None)
            transfer.phase = 'travel'; b.execution.navigator = transfer
            c._confirmed_mode = 'AUTO'
            with patch.object(c, 'set_mode', return_value=False):
                b.execution.release(info['id'])
                self.assertIsNone(b.execution.owner)
                self.assertTrue(b.execution.busy)
                self.assertEqual(b.execution.last['status'], 'stopping')
                with self.assertRaises(ValueError): b.execution.acquire({'mode': 'live'})
                b.execution.tick()
                with self.assertRaises(PendingStopError):
                    b.request_shutdown(confirmed_armed=True)
                self.assertTrue(c.running)
                with self.assertRaises(ValueError): b.command('arm', {})
                c._confirmed_mode = 'MANUAL'
                c._last_vehicle_heartbeat = time.monotonic()
                b.execution.tick()
            self.assertFalse(b.execution.busy)
            self.assertEqual(b.execution.last['status'], 'cancelled')


class RouteSafetyTests(unittest.TestCase):
    def test_route_checks_crossings_approach_and_recovery(self):
        area = OperatingArea(lake(fountains=[(0, 0)]))
        with self.assertRaisesRegex(ValueError, 'fountain_exclusion'):
            area.validate_route([point(-10, 0), point(10, 0)])
        with self.assertRaises(ValueError):
            area.validate_route([point(10, 0)], start=point(-10, 0))
        with self.assertRaises(ValueError):
            area.validate_route([point(-10, 0)], recovery=point(10, 0))
        area.validate_route([point(-10, 0), point(-10, 10)])

    def test_live_vehicle_rejects_unsafe_upload_before_clearing_onboard_mission(self):
        c = vehicle(); c.mission_geometry = SimpleNamespace(lake_geojson=lambda: lake())
        c.waypoints = [{'lat': 0, 'lon': 0}]
        with patch.object(c.transport, 'send') as send:
            self.assertFalse(c.upload_mission())
        send.assert_not_called()

    def test_surveyor_rejects_unsafe_upload(self):
        transport = ScriptedTransport()
        c = SurveyorController(transport=transport, allow_commands=True)
        c.connect(); c.accept_sentence(frame('PSEAD,L,0,0,0,,,1,1'))
        c.mission_geometry = SimpleNamespace(lake_geojson=lambda: lake())
        session = MissionSession(c)
        with self.assertRaises(ValueError):
            session.upload(Route((SurveyPoint(0, 0),), SurveyPoint(0, 0)), 'owner')
        self.assertEqual(transport.sent, [])

    def test_surveyor_revalidates_geometry_before_start(self):
        transport = ScriptedTransport()
        c = SurveyorController(transport=transport, allow_commands=True)
        c.connect(); c.accept_sentence(frame('PSEAD,L,0,0,0,,,1,1'))
        c.mission_geometry = SimpleNamespace(lake_geojson=lambda: lake())
        here = point(0, 0)
        session = MissionSession(c, upload_interval=0)
        info = session.upload(Route((SurveyPoint(here.lat, here.lon),), SurveyPoint(here.lat, here.lon)), 'owner')
        while session.snapshot()['status'] == 'uploading': session.tick()
        c.accept_sentence(frame('GPGGA,120000,2545.4800,N,08022.4400,W,1'))
        c.mission_geometry = SimpleNamespace(lake_geojson=lambda: lake(fountains=[(0, 0)]))
        transport.sent.clear()
        with self.assertRaises(ValueError): session.start(info['id'], 'owner')
        self.assertEqual(transport.sent, [])

    def test_direct_surveyor_waypoint_mode_cannot_bypass_route_validation(self):
        transport = ScriptedTransport()
        c = SurveyorController(transport=transport, allow_commands=True)
        c.connect(); c.accept_sentence(frame('PSEAD,L,0,0,0,,,1,1'))
        with self.assertRaisesRegex(RuntimeError, 'validated route'): c.set_waypoint_mode()
        self.assertEqual(transport.sent, [])

    def test_unknown_surveyor_authority_blocks_motion_but_allows_stop(self):
        transport = ScriptedTransport()
        c = SurveyorController(transport=transport, allow_commands=True)
        c.connect(); c.accept_sentence(frame('PSEAD,L,0,0,0'))
        with self.assertRaises(RuntimeError): c.set_thruster_mode(20, 0)
        self.assertEqual(transport.sent, [])
        c.stop()
        self.assertEqual(transport.sent[-1], 'PSEAC,L,0,0,0,')
