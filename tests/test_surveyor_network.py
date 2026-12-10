"""Surveyor Ethernet restoration and startup gating without host mutations."""
import subprocess
import unittest
from unittest.mock import patch

from backend import network as host_network
from boats.surveyor.backend.searobotics import network


class SurveyorNetworkTests(unittest.TestCase):
    def setUp(self):
        self.platform = patch.object(network.platform, 'system', return_value='Darwin')
        self.platform.start()
        self.addCleanup(self.platform.stop)

    def test_switch_from_heron_uses_surveyor_address_and_native_authorization(self):
        with patch.object(host_network, 'saved_macos_adapter', return_value=('en8', 'Renamed LAN')) as adapter, \
             patch.object(host_network, 'has_macos_address', side_effect=[False, True]) as address, \
             patch.object(host_network, 'run_admin_macos') as admin:
            self.assertTrue(network.ensure_gcs_ip())
        adapter.assert_called_once_with('00:e0:4c:68:0a:36', run=network._run)
        admin.assert_called_once_with(['networksetup', '-setmanual', 'Renamed LAN', '192.168.0.200', '255.255.255.0'], run=network._run)
        self.assertEqual(address.call_count, 2)
        address.assert_called_with('en8', '192.168.0.200', '255.255.255.0', run=network._run)

    def test_configured_address_dry_run_and_missing_adapter_do_not_prompt(self):
        for adapter, configured, auto, expected in (
                (('en5', 'LAN'), True, True, True),
                (('en5', 'LAN'), False, False, False),
                ((None, None), False, True, False)):
            with self.subTest(adapter=adapter, configured=configured, auto=auto), \
                 patch.object(host_network, 'saved_macos_adapter', return_value=adapter), \
                 patch.object(host_network, 'has_macos_address', return_value=configured), \
                 patch.object(host_network, 'run_admin_macos') as admin:
                self.assertEqual(network.ensure_gcs_ip(auto=auto), expected)
                admin.assert_not_called()

    def test_cancelled_authorization_and_interface_timeout_fail_setup(self):
        for cancelled in (True, False):
            with self.subTest(cancelled=cancelled), \
                 patch.object(host_network, 'saved_macos_adapter', return_value=('en5', 'LAN')), \
                 patch.object(host_network, 'has_macos_address', return_value=False), \
                 patch.object(host_network, 'run_admin_macos', side_effect=
                              subprocess.CalledProcessError(1, ['osascript']) if cancelled else None), \
                 patch.object(network.time, 'monotonic', side_effect=[0, 11]):
                self.assertFalse(network.ensure_gcs_ip())

    def test_launcher_uses_only_surveyor_setup_and_stops_on_failure(self):
        from backend.launch import main
        with patch('sys.argv', ['mission-control', '--boat', 'surveyor']), \
             patch.object(network, 'ensure_gcs_ip', return_value=False) as setup, \
             patch('boats.bluerobotics.backend.mavlink.network.ensure_gcs_ip') as heron, \
             patch('backend.launch.launch_viewer') as viewer:
            with self.assertRaises(SystemExit) as result:
                main()
        self.assertEqual(result.exception.code, 1)
        setup.assert_called_once_with()
        heron.assert_not_called()
        viewer.assert_not_called()

    def test_standalone_commands_stop_before_connecting_when_setup_fails(self):
        from boats.surveyor.backend import __main__ as telemetry
        from boats.surveyor.backend.bridge import __main__ as bridge
        for module, connection in ((telemetry, 'SurveyorTransport'), (bridge, 'SurveyorController')):
            with self.subTest(module=module.__name__), \
                 patch.object(module, 'ensure_gcs_ip', return_value=False) as setup, \
                 patch.object(module, connection) as connect:
                self.assertEqual(module.main([]), 1)
                setup.assert_called_once_with()
                connect.assert_not_called()

    def test_custom_host_and_opt_out_do_not_change_network(self):
        from boats.surveyor.backend import __main__ as telemetry
        for options in (['--host', '127.0.0.1'], ['--no-ip-setup']):
            with self.subTest(options=options), \
                 patch.object(telemetry, 'ensure_gcs_ip') as setup, \
                 patch.object(telemetry, 'monitor_state', return_value=0) as monitor:
                self.assertEqual(telemetry.main(['--state', *options]), 0)
                setup.assert_not_called()
                monitor.assert_called_once()
