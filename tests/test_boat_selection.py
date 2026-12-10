"""Boat selection must resolve before starting a UI or vehicle backend."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.launch import main
from backend.mapping.blueprint import map_view
from backend.paths import ASSETS
from boats.bluerobotics import paths
from boats.bluerobotics.backend.sdk.discovery import endpoint_path


class BoatSelectionTests(unittest.TestCase):
    def test_heron_launches_one_window(self):
        process = Mock()
        process.wait.return_value = 0
        with patch('sys.argv', ['mission-control', '--boat', 'heron', '--demo']), \
             patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip', return_value=True) as setup, \
             patch('backend.launch.launch_viewer', return_value=process) as launch:
            launch.side_effect = lambda *args: (setup.assert_not_called(), process)[1]
            with self.assertRaises(SystemExit) as result:
                main()
        self.assertEqual(result.exception.code, 0)
        launch.assert_called_once_with(['--demo'])

    def test_unknown_boat_does_not_start_a_window(self):
        for boat in ('unknown',):
            with self.subTest(boat=boat), \
                 patch('sys.argv', ['mission-control', '--boat', boat]), \
                 patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip') as setup, \
                 patch('boats.surveyor.backend.searobotics.network.ensure_gcs_ip', return_value=True) as surveyor_setup, \
                 patch('backend.launch.launch_viewer') as launch, \
                 contextlib.redirect_stderr(io.StringIO()) as error:
                with self.assertRaises(SystemExit) as result:
                    main()
                self.assertEqual(result.exception.code, 2)
                self.assertIn('pending' if boat == 'surveyor' else 'invalid choice', error.getvalue())
                launch.assert_not_called()
                setup.assert_not_called()
                self.assertEqual(surveyor_setup.call_count, int(boat == 'surveyor'))

    def test_surveyor_launches_its_own_window_after_setup(self):
        process = Mock()
        process.wait.return_value = 0
        with patch('sys.argv', ['mission-control', '--boat', 'surveyor', '--host', '127.0.0.1', '--no-sensors']), \
             patch('boats.surveyor.backend.searobotics.network.ensure_gcs_ip', return_value=True) as setup, \
             patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip') as heron, \
             patch('backend.launch.launch_viewer', return_value=process) as launch:
            def window(args):
                setup.assert_called_once_with()
                return process
            launch.side_effect = window
            with self.assertRaises(SystemExit) as result:
                main()
        self.assertEqual(result.exception.code, 0)
        heron.assert_not_called()
        launch.assert_called_once_with(['--boat', 'surveyor', '--host', '127.0.0.1', '--no-sensors'])

    def test_surveyor_experiments_do_not_dispatch_to_heron(self):
        with patch('sys.argv', ['mission-control', '--boat', 'surveyor', 'run', 'cases']), \
             patch('boats.surveyor.backend.searobotics.network.ensure_gcs_ip', return_value=True), \
             patch('boats.bluerobotics.backend.batch.main') as batch, \
             patch('backend.launch.launch_viewer') as launch, \
             contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as result:
                main()
        self.assertEqual(result.exception.code, 2)
        batch.assert_not_called()
        launch.assert_not_called()

    def test_boat_flag_can_precede_or_follow_run(self):
        for args in (['--boat', 'heron', 'run', 'cases', '--list'],
                     ['run', 'cases', '--boat', 'heron', '--list']):
            with self.subTest(args=args), patch('sys.argv', ['mission-control', *args]), \
                 patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip') as setup, \
                 patch('boats.bluerobotics.backend.batch.main', return_value=0) as batch, \
                 patch('backend.launch.launch_viewer') as launch:
                with self.assertRaises(SystemExit) as result:
                    main()
                self.assertEqual(result.exception.code, 0)
                batch.assert_called_once_with(['cases', '--list'])
                launch.assert_not_called()
                setup.assert_not_called()

    def test_heron_experiments_setup_network_once_before_dispatch(self):
        for options in ([], ['--mode', 'simulation'], ['--mode', 'live'],
                        ['--attach'], ['--connection', 'udpout:127.0.0.1:14551']):
            with self.subTest(options=options), \
                 patch('sys.argv', ['mission-control', 'run', 'cases', '--boat', 'heron', *options]), \
                 patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip', return_value=True) as setup, \
                 patch('boats.bluerobotics.backend.batch.main') as batch, \
                 patch('backend.launch.launch_viewer') as launch:
                def run(args):
                    setup.assert_called_once_with()
                    return 0
                batch.side_effect = run
                with self.assertRaises(SystemExit) as result:
                    main()
                self.assertEqual(result.exception.code, 0)
                batch.assert_called_once_with(['cases', *options])
                launch.assert_not_called()

    def test_failed_setup_stops_app_and_experiment_startup(self):
        for args in ([], ['run', 'cases']):
            with self.subTest(args=args), \
                 patch('sys.argv', ['mission-control', '--boat', 'heron', *args]), \
                 patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip', return_value=False) as setup, \
                 patch('boats.bluerobotics.backend.batch.main') as batch, \
                 patch('backend.launch.launch_viewer') as launch:
                with self.assertRaises(SystemExit) as result:
                    main()
                self.assertEqual(result.exception.code, 1)
                setup.assert_called_once_with()
                batch.assert_not_called()
                launch.assert_not_called()

    def test_default_heron_also_runs_setup(self):
        process = Mock()
        process.wait.return_value = 0
        with patch('sys.argv', ['mission-control']), \
             patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip', return_value=True) as setup, \
             patch('backend.launch.launch_viewer', return_value=process):
            with self.assertRaises(SystemExit):
                main()
        setup.assert_called_once_with()

    def test_state_and_default_recordings_are_scoped_to_heron(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {'MISSION_CONTROL_DATA_DIR': tmp}, clear=True):
            self.assertEqual(paths.data_directory(), Path(tmp) / 'state' / 'heron')
            self.assertEqual(paths.log_directory(), Path(tmp) / 'logs' / 'heron')
            self.assertEqual(endpoint_path(), paths.data_directory() / '.mission-control' / 'connection.json')
            self.assertEqual(paths.ASSETS, ASSETS)
            self.assertTrue((paths.CONFIG / 'fiu_lake.geojson').is_file())

    def test_shared_map_keeps_identity_when_boat_fields_change(self):
        with patch.dict(os.environ, {'MISSION_CONTROL_CUSTOM_MAP': '0'}):
            self.assertEqual(map_view(['/geo/vehicle/**']).id,
                             map_view(['/geo/vehicle/**', '/geo/sensor/**']).id)
