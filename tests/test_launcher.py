"""The offline app must not require vehicle Ethernet setup."""
import unittest
from unittest.mock import Mock, patch

from backend.launch import main


class LauncherTests(unittest.TestCase):
    def invoke(self, args, *, network_ready=True):
        process = Mock()
        process.wait.return_value = 0
        with patch('sys.argv', ['mission-control', *args]), \
             patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip', return_value=network_ready) as network, \
             patch('backend.launch.launch_viewer', return_value=process) as viewer:
            with self.assertRaises(SystemExit) as exit:
                main()
        return exit.exception.code, network, viewer

    def test_demo_launches_without_network_setup(self):
        for args in (['--boat', 'heron', '--demo'], ['--demo'],
                     ['--boat', 'heron', '--demo', '--recording', 'offline.mcap']):
            with self.subTest(args=args):
                code, network, viewer = self.invoke(args, network_ready=False)
                self.assertEqual(code, 0)
                network.assert_not_called()
                viewer.assert_called_once()
                self.assertIn('--demo', viewer.call_args.args[0])

    def test_live_launch_still_configures_vehicle_network(self):
        code, network, viewer = self.invoke(['--boat', 'heron'])
        self.assertEqual(code, 0)
        network.assert_called_once_with()
        viewer.assert_called_once_with([])

    def test_live_network_failure_still_prevents_launch(self):
        with patch('sys.stderr'):
            code, network, viewer = self.invoke(['--boat', 'heron'], network_ready=False)
        self.assertEqual(code, 1)
        network.assert_called_once_with()
        viewer.assert_not_called()

    def test_ros_mode_delegates_without_consuming_sdk_script_flags(self):
        args = ["--boat", "bench", "run", "motion.py", "--boat", "boat_a"]
        with patch("sys.argv", ["mission-control", "--transport", "ros", *args]), \
             patch("backend.ros.client.main", return_value=0) as ros:
            self.assertEqual(main(), 0)
            ros.assert_called_once_with(args)
