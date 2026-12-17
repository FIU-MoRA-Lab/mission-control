"""Exercise generic producers and durable sensor data without a vehicle/server."""
import base64
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import time
import unittest

from mcap.reader import make_reader
from rerun.chunk import RrdReader

from boats.bluerobotics.backend.logger.records import sensor_record
from boats.bluerobotics.backend.logger.session_recorder import SessionRecorder
from boats.bluerobotics.backend.execution.recording import RunRecording
from boats.bluerobotics.backend.sensors import SensorManager


def wait_finished(manager):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if all(s['status'] in {'finished', 'error'} for s in manager.state().values()):
            return
        time.sleep(.01)
    raise AssertionError(manager.state())


class SensorRecordingTests(unittest.TestCase):
    def test_sensor_only_cli_records_without_network_or_vehicle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / 'sensors.json'
            config.write_text(json.dumps({'sensors': [{'id': 'water', 'command': [
                sys.executable, '-u', '-c', 'print(\'{"data":{"temperature":21.5}}\')'
            ]}]}))
            result = subprocess.run([sys.executable, '-m', 'boats.bluerobotics.backend.logger', '--no-fleet',
                                     '--sensor-only', '--sensors', str(config), '--duration', '0.5',
                                     '--formats', 'mcap,jsonl,rrd', '--output', str(root/'capture')],
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Saved 1 records', result.stdout)
            self.assertEqual(json.loads((root/'capture.jsonl').read_text())['data'], {'temperature': 21.5})
            self.assertFalse(list(root.glob('*.partial*')))

    def test_clock_validation_and_data_snapshot(self):
        values = {'depth': 1.5}
        record = sensor_record('depth', values, receive_timestamp_ns=100)
        values['depth'] = 9
        self.assertEqual(record.payload['data']['depth'], 1.5)
        self.assertIsNone(record.timestamp_ns)
        self.assertEqual(record.clock, 'unavailable')
        self.assertEqual(record.receive_timestamp_ns, 100)
        for kwargs in ({'timestamp_ns': 123}, {'clock': 'sensor_boot'},
                       {'timestamp_ns': True, 'clock': 'sensor_unix'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                sensor_record('depth', {}, **kwargs)
        with self.assertRaises(ValueError): sensor_record('../bad', {})
        with self.assertRaises(TypeError): sensor_record('binary', {'blob': b'\xff'})

    def test_command_samples_round_trip_all_formats_and_runs(self):
        binary = base64.b64encode(bytes(range(256))).decode()
        sample = {'data': {'depth': 1.5, 'blob': binary, 'encoding': 'base64'},
                  'timestamp_ns': 123456789, 'clock': 'sensor_boot'}
        command = [sys.executable, '-u', '-c', 'import json; print(' + repr(json.dumps(sample)) + ')']
        config = {'sensors': [{'id': 'depth', 'command': command, 'metadata': {'units': {'depth': 'm'}}}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            recorder = SessionRecorder(root/'session')
            recorder.open()
            run = RunRecording(root/'run', recorder)
            recorder.subscribe_live(run.copy)
            manager = SensorManager(config, lambda: recorder)
            try:
                manager.start()
                wait_finished(manager)
                self.assertEqual(manager.state()['depth']['status'], 'finished', manager.state())
                self.assertEqual(manager.state()['depth']['samples'], 1)
            finally:
                manager.close()
                errors = run.close()
                recorder.close()
            self.assertEqual(errors + recorder.errors, [])
            for stem in (root/'session', root/'run'/'recording'):
                with stem.with_suffix('.mcap').open('rb') as handle:
                    messages = list(make_reader(handle).iter_messages())
                self.assertEqual(len(messages), 1)
                _, channel, message = messages[0]
                self.assertEqual(channel.topic, '/sensors/depth')
                payload = json.loads(message.data)
                self.assertEqual(payload['data'], sample['data'])
                self.assertEqual(message.publish_time, sample['timestamp_ns'])
                self.assertEqual(message.log_time, payload['receive_timestamp_ns'])
                self.assertEqual(json.loads(payload['sensor_metadata']), config['sensors'][0]['metadata'])
                self.assertEqual(json.loads(stem.with_suffix('.jsonl').read_text()), payload)
                chunks = list(RrdReader(stem.with_suffix('.rrd')).stream())
                depth = [chunk.to_record_batch() for chunk in chunks if chunk.entity_path == '/sensors/depth/depth']
                self.assertTrue(depth)
                self.assertTrue(any('sensor_boot_depth' in batch.schema.names for batch in depth))
                self.assertFalse(any('ground_station_time' in batch.schema.names for batch in depth))

    def test_bad_producer_does_not_stop_other_sensors_and_idle_shutdown_is_bounded(self):
        class Sink:
            def write(self, record): pass
        config = {'sensors': [
            {'id': 'invalid', 'command': [sys.executable, '-c', 'print("bad json")']},
            {'id': 'idle', 'command': [sys.executable, '-c', 'import time; time.sleep(60)']},
            {'id': 'exit', 'command': [sys.executable, '-c', 'raise SystemExit(3)']},
        ]}
        manager = SensorManager(config, Sink)
        manager.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(manager.state()[name]['status'] != 'error' for name in ('invalid', 'exit')):
            time.sleep(.01)
        self.assertEqual(manager.state()['invalid']['status'], 'error')
        self.assertEqual(manager.state()['exit']['status'], 'error')
        self.assertEqual(manager.state()['idle']['status'], 'running')
        started = time.monotonic()
        manager.close()
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(manager.state()['idle']['status'], 'stopped')

    def test_rotating_recorder_and_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = SessionRecorder(Path(tmp)/'first', formats=('jsonl',))
            second = SessionRecorder(Path(tmp)/'second', formats=('jsonl',))
            first.open(defer_files=True)
            second.open()
            current = [first]
            manager = SensorManager({'sensors': []}, lambda: current[0])
            spec = {'id': 'water'}
            line = b'{"data":{"temperature":21.5}}'
            manager._states['water'] = dict(samples=0)
            manager._sample(spec, line, 100)
            current[0] = second
            manager._sample(spec, line, 200)
            first.close()
            second.close()
            self.assertFalse(first.json_path.exists())
            payload = json.loads(second.json_path.read_text())
            self.assertEqual(payload['receive_timestamp_ns'], 200)
            self.assertIsNone(payload['timestamp_ns'])


if __name__ == '__main__': unittest.main()
