"""BlueBoat shares the implementation while retaining its own identity and state."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.launch import main
from boats.bluerobotics.profile import current_profile, load_profile
from boats.bluerobotics import paths
from boats.bluerobotics.backend.mavlink import network
from boats.bluerobotics.backend.sdk.discovery import endpoint_path


class BlueBoatProfileTests(unittest.TestCase):
    def test_demo_selects_blueboat_for_children_without_network_setup(self):
        process = Mock()
        process.wait.return_value = 0
        previous = os.environ.get('MISSION_CONTROL_VEHICLE_PROFILE')
        with patch('sys.argv', ['mission-control', '--boat', 'blueboat', '--demo']), \
             patch.object(network, 'ensure_gcs_ip') as setup, \
             patch('backend.launch.launch_viewer') as viewer:
            def launch(args):
                self.assertEqual(current_profile().name, 'blueboat')
                self.assertEqual(args, ['--boat', 'blueboat', '--demo'])
                return process
            viewer.side_effect = launch
            with self.assertRaises(SystemExit) as result:
                main()
        self.assertEqual(result.exception.code, 0)
        setup.assert_not_called()
        self.assertEqual(os.environ.get('MISSION_CONTROL_VEHICLE_PROFILE'), previous)

    def test_live_launch_uses_shared_network_with_blueboat_profile(self):
        process = Mock()
        process.wait.return_value = 0
        with patch('sys.argv', ['mission-control', '--boat', 'blueboat']), \
             patch.object(network, 'ensure_gcs_ip') as setup, \
             patch('backend.launch.launch_viewer', return_value=process) as viewer:
            def configure():
                self.assertEqual(current_profile().antenna_ground, '192.168.2.3')
                return True
            setup.side_effect = configure
            with self.assertRaises(SystemExit):
                main()
        setup.assert_called_once_with()
        viewer.assert_called_once_with(['--boat', 'blueboat'])

    def test_state_logs_and_discovery_are_isolated(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'MISSION_CONTROL_DATA_DIR': tmp,
            'MISSION_CONTROL_VEHICLE_PROFILE': 'blueboat',
        }, clear=True):
            self.assertEqual(paths.data_directory(), Path(tmp) / 'state' / 'blueboat')
            self.assertEqual(paths.log_directory(), Path(tmp) / 'logs' / 'blueboat')
            self.assertEqual(endpoint_path(), paths.data_directory() / '.mission-control' / 'connection.json')
            with patch.dict(os.environ, {'MISSION_CONTROL_LOG_DIR': tmp + '/custom'}):
                self.assertEqual(paths.log_directory(), Path(tmp) / 'custom')

    def test_shared_network_resolves_blueboat_adapter_by_mac(self):
        with patch.dict(os.environ, {'MISSION_CONTROL_VEHICLE_PROFILE': 'blueboat'}), \
             patch('backend.network.saved_macos_adapter', return_value=('en5', 'BlueBoat LAN')) as adapter:
            self.assertEqual(network._saved_macos_adapter(), ('en5', 'BlueBoat LAN'))
        self.assertEqual(adapter.call_args.args, ('00:e0:4c:68:00:29',))

    def test_fresh_backend_process_imports_blueboat_resources_and_state(self):
        env = dict(os.environ, MISSION_CONTROL_VEHICLE_PROFILE='blueboat')
        result = subprocess.run([sys.executable, '-c', '''
from boats.bluerobotics.paths import BOAT_ROOT, CONFIG, data_directory
from boats.bluerobotics.backend.controller.vehicle_control import SAVED_MISSION_FILE
from boats.bluerobotics.profile import current_profile
assert BOAT_ROOT.name == 'blueboat'
assert data_directory().name == 'blueboat'
assert SAVED_MISSION_FILE.parent == data_directory()
assert (CONFIG / 'fiu_lake.geojson').is_file()
assert current_profile().mavlink_connection == 'udpin:0.0.0.0:14550'
'''], env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unknown_profile_fails_before_accessing_paths(self):
        with self.assertRaises(ValueError):
            load_profile('../heron')
