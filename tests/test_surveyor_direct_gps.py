"""Direct GPS navigation through the real SDK request/JSON path, without a boat."""
import json
import time
import unittest
from unittest.mock import Mock, patch

import requests
from requests.adapters import BaseAdapter

from boats.surveyor.backend.bridge.runtime import SurveyorBackend
from boats.surveyor.backend.controller import ControllerRuntime, SurveyorController
from boats.surveyor.backend.recording import SurveyorRecorder
from boats.surveyor.backend.sdk import MissionControl
from boats.surveyor.backend.searobotics.commands import encode_sentence
from boats.surveyor.backend.searobotics.native_telemetry import NativeTelemetryStreams
from boats.surveyor.backend.searobotics.network import SurveyorEndpoints
from test_surveyor_controller import ScriptedTransport, STATUS, frame
from test_surveyor_native_telemetry import wire


class StateAdapter(BaseAdapter):
    """Replace only TCP transport; serialize the actual backend state as HTTP JSON."""
    def __init__(self, backend):
        self.backend = backend

    def send(self, request, **kwargs):
        assert request.method == "GET" and request.url.endswith('/sdk/state')
        assert request.headers['Authorization'] == 'Bearer test-token'
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(self.backend.state()).encode()
        response.headers['Content-Type'] = 'application/json'
        return response

    def close(self):
        pass


class DirectGpsTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.record = Mock(return_value=False)  # Paused/disabled recorder.
        self.streams = NativeTelemetryStreams(SurveyorEndpoints(host='surveyor.local'), self.record,
                                              clock=lambda: self.now)
        self.streams._status('gps', connected=True)
        self.controller = SurveyorController(transport=ScriptedTransport(), allow_commands=True,
                                             clock=lambda: self.now)
        self.backend = SurveyorBackend(self.controller, record=False, clock=lambda: self.now)
        self.backend.runtime.native_telemetry = self.streams
        self.controller.connect()
        self.controller.accept_sentence(STATUS)
        self.controller.accept_sentence(frame('GPGGA,120000,2445.000,N,08022.500,W,1,08,1,0,M,0,M,,'))
        session = requests.Session()
        session.mount('http://', StateAdapter(self.backend))
        with patch('boats.surveyor.backend.sdk.client.requests.Session', return_value=session):
            self.sdk = MissionControl('http://127.0.0.1:9999', 'test-token')
        self.addCleanup(self.sdk.close)
        self.addCleanup(self.backend.close)

    def feed(self, body, *, source='gps', connection='first'):
        self.streams._decode(source, connection, encode_sentence(body), bytearray(), int(self.now*1e9))

    def gga(self, i=0, talker='GP'):
        return f'{talker}GGA,12000{i/10:.1f},2545.{i:04d},N,08022.500,W,2,28,0.5,0,M,0,M,,'

    def test_sdk_uses_ten_distinct_direct_fixes_between_operator_updates(self):
        identities = []
        for i in range(10):
            self.now = 100 + i/10
            self.feed(self.gga(i))
            state = self.sdk.state()
            nav = state['navigation']
            self.assertTrue(state['gps_ready'])
            self.assertEqual(state['gps_source'], 'direct')
            self.assertEqual(nav['position']['port'], 8200)
            self.assertEqual(nav['position']['host'], 'surveyor.local')
            self.assertEqual(state['messages']['GPGGA']['received_ns'], int(self.now*1e9))
            self.assertGreater(state['values']['latitude_deg'], 25)
            self.assertLess(state['operator_navigation']['values']['latitude_deg'], 25)
            identities.append(nav['position']['sequence'])
        self.assertEqual(len(set(identities)), 10)
        self.assertEqual(self.controller.transport.sent, [])

    def test_reading_or_duplicate_gga_does_not_refresh_the_sample(self):
        self.feed(self.gga())
        before = self.sdk.navigation()['position']
        self.now += .3
        self.feed(self.gga())
        after = self.sdk.navigation()['position']
        self.assertEqual(before['sequence'], after['sequence'])
        self.assertEqual(before['received_ns'], after['received_ns'])
        self.assertAlmostEqual(after['age_s'], .3)
        self.now += .21
        state = self.sdk.state()
        self.assertFalse(state['gps_ready'])
        self.assertNotIn('latitude_deg', state['values'])
        self.assertTrue(self.sdk.state(gps_source='operator')['gps_ready'])

    def test_no_fix_from_new_talker_invalidates_previous_good_position(self):
        self.feed(self.gga())
        self.assertTrue(self.sdk.state()['gps_ready'])
        self.feed('GNGGA,120001,,,,,0,,,,M,,M,,')
        nav = self.sdk.navigation()
        self.assertFalse(nav['ready'])
        self.assertEqual(nav['position']['sentence_type'], 'GNGGA')
        self.assertFalse(nav['position']['valid'])
        self.assertNotIn('latitude_deg', self.sdk.state()['values'])

    def test_invalid_bytes_and_fresh_speed_do_not_keep_position_fresh(self):
        self.feed(self.gga())
        self.now += .51
        self.streams._decode('gps', 'first', b'$GPGGA,broken*00\r\n', bytearray(), int(self.now*1e9))
        self.feed('GNVTG,90,T,97,M,1.0,N,1.85,K,D')
        nav = self.sdk.navigation()
        self.assertFalse(nav['ready'])
        self.assertTrue(nav['position']['stale'])
        self.assertFalse(nav['speed']['stale'])
        self.assertEqual(self.sdk.state()['values']['speed_over_ground_knots'], 1)

    def test_stale_or_invalid_speed_never_leaks_operator_speed(self):
        self.controller.accept_sentence(frame('GPVTG,90,T,97,M,5,N,9.26,K,D'))
        self.feed('GPVTG,90,T,97,M,1,N,1.85,K,D')
        self.now += .51
        self.feed(self.gga(1))
        state = self.sdk.state()
        self.assertTrue(state['gps_ready'])
        self.assertNotIn('speed_over_ground_knots', state['values'])
        self.feed('GPVTG,90,T,97,M,2,N,3.7,K,N')
        self.assertNotIn('speed_over_ground_knots', self.sdk.state()['values'])
        self.assertNotIn('GPVTG', self.sdk.state()['messages'])

    def test_source_loss_reports_unready_without_operator_fallback(self):
        self.feed(self.gga())
        self.streams._status('gps', connected=False, error='connection lost')
        state = self.sdk.state()
        self.assertFalse(state['gps_ready'])
        self.assertTrue(state['operator_navigation']['gps_ready'])
        self.assertEqual(state['navigation']['error'], 'connection lost')
        self.assertNotIn('latitude_deg', state['values'])

    def test_fresh_native_data_cannot_refresh_authority_or_control_lease(self):
        self.controller.set_heading_mode(20, 90)
        self.now += 4
        self.feed(self.gga())
        self.feed('PSEAD,L,0,0,0,,,1,1', source='controller')
        state = self.sdk.state()
        self.assertTrue(state['gps_ready'])
        self.assertFalse(state['status_fresh'])
        self.assertTrue(self.controller.link_expired())
        self.controller.expire_controls()
        self.assertTrue(self.controller.snapshot()['stop_latched'])
        with self.assertRaises(RuntimeError):
            self.controller.set_heading_mode(20, 90)

    def test_readers_exist_without_a_recorder(self):
        controller = SurveyorController(SurveyorEndpoints(telemetry_ports=(('gps', 8200),)))
        runtime = ControllerRuntime(controller, record=False)
        sockets = {8001: wire(), 8200: wire(encode_sentence(self.gga()))}
        try:
            with patch('socket.create_connection', side_effect=lambda address, **_: sockets[address[1]]):
                runtime.start()
                deadline = time.monotonic()+2
                while not runtime.snapshot()['navigation']['ready'] and time.monotonic() < deadline:
                    time.sleep(.005)
                self.assertIsNone(controller.recorder)
                self.assertTrue(runtime.snapshot()['navigation']['ready'])
                runtime.close()
        finally:
            runtime.close()

    def test_recording_errors_and_snapshot_mutation_do_not_affect_navigation(self):
        self.controller.recorder = Mock()
        self.controller.recorder.record.side_effect = OSError('disk full')
        self.streams.record = self.controller._record
        self.feed(self.gga())
        state = self.sdk.state()
        state['navigation']['position']['values']['latitude_deg'] = 0
        self.assertGreater(self.sdk.navigation()['position']['values']['latitude_deg'], 25)
        self.assertTrue(self.sdk.state()['gps_ready'])
        self.assertIn('disk full', self.controller.recorder.error)

    def test_disabled_source_and_old_backend_do_not_silently_fallback(self):
        self.backend.runtime.native_telemetry = None
        self.assertFalse(self.sdk.state()['gps_ready'])
        self.assertTrue(self.sdk.state(gps_source='operator')['gps_ready'])
        original = self.backend.state
        def old_backend_state():
            result = original()
            result.pop('navigation')
            return result
        with patch.object(self.backend, 'state', side_effect=old_backend_state):
            self.assertFalse(self.sdk.state()['gps_ready'])
            self.assertIn('updated backend', self.sdk.navigation()['error'])
        with self.assertRaises(ValueError):
            self.sdk.state(gps_source='anything')

    def test_reconnect_clears_previous_connection_fix_until_new_data(self):
        streams = NativeTelemetryStreams(SurveyorEndpoints(telemetry_ports=(('gps', 8200),)),
                                         Mock(), reconnect_delay=.01)
        first = wire(encode_sentence(self.gga()), b'')
        second = wire()
        with patch('socket.create_connection', side_effect=[first, second]):
            try:
                streams.start()
                deadline = time.monotonic()+2
                while streams.snapshot()['gps']['connections'] < 2 and time.monotonic() < deadline:
                    time.sleep(.005)
                self.assertEqual(streams.snapshot()['gps']['connections'], 2)
                self.assertFalse(streams.navigation_snapshot()['ready'])
                second.inputs.put(encode_sentence(self.gga(1)))
                while not streams.navigation_snapshot()['ready'] and time.monotonic() < deadline:
                    time.sleep(.005)
                nav = streams.navigation_snapshot()
                self.assertTrue(nav['ready'])
                self.assertEqual(nav['position']['sequence'], 2)
            finally:
                streams.close()
        self.assertFalse(streams.navigation_snapshot()['ready'])


if __name__ == '__main__':
    unittest.main()
