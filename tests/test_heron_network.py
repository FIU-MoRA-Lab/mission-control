"""Heron address restoration without changing the test machine's network."""
import subprocess
import unittest
from unittest.mock import patch

from boats.bluerobotics.backend.mavlink import network


class HeronNetworkTests(unittest.TestCase):
    def test_saved_adapter_uses_mac_and_actual_service_name(self):
        def run(cmd, **kwargs):
            output = {
                "-listallhardwareports": "Hardware Port: USB LAN\nDevice: en8\nEthernet Address: 00:e0:4c:68:0a:36\n",
                "en8": "status: active\n",
                "-listnetworkserviceorder": "(1) Renamed Heron Adapter\n(Hardware Port: USB LAN, Device: en8)\n",
            }[cmd[-1]]
            return subprocess.CompletedProcess(cmd, 0, output, "")
        with patch.object(network, "_run", side_effect=run):
            self.assertEqual(network._saved_macos_adapter(), ("en8", "Renamed Heron Adapter"))

    def test_wrong_subnet_requires_restoration(self):
        for netmask, expected in (("0xffff0000", False), ("0xffffff00", True)):
            with self.subTest(netmask=netmask), patch.object(network, "_run", return_value=
                    subprocess.CompletedProcess([], 0, f"inet 192.168.2.1 netmask {netmask}\n", "")):
                self.assertEqual(network._macos_has_gcs_address("en5"), expected)

    def test_restore_uses_native_authorization_and_waits_for_live_address(self):
        with patch.object(network, "_saved_macos_adapter", return_value=("en5", "Heron LAN")), \
             patch.object(network, "_find_mikrotik_macos") as discover, \
             patch.object(network, "_macos_has_gcs_address", side_effect=[False, True]), \
             patch.object(network, "_run_admin_macos") as admin:
            self.assertTrue(network.setup_macos())
        discover.assert_not_called()
        admin.assert_called_once_with(["networksetup", "-setmanual", "Heron LAN", "192.168.2.1", "255.255.255.0"])

    def test_correct_address_and_dry_run_do_not_request_authorization(self):
        for configured, auto, expected in ((True, True, True), (False, False, False)):
            with self.subTest(configured=configured, auto=auto), \
                 patch.object(network, "_saved_macos_adapter", return_value=("en5", "Heron LAN")), \
                 patch.object(network, "_macos_has_gcs_address", return_value=configured), \
                 patch.object(network, "_run_admin_macos") as admin:
                self.assertEqual(network.setup_macos(auto=auto), expected)
                admin.assert_not_called()

    def test_cancelled_authorization_fails_setup(self):
        with patch.object(network, "_saved_macos_adapter", return_value=("en5", "Heron LAN")), \
             patch.object(network, "_macos_has_gcs_address", return_value=False), \
             patch.object(network, "_run_admin_macos", side_effect=subprocess.CalledProcessError(1, ["osascript"])):
            self.assertFalse(network.setup_macos())

    def test_admin_command_is_quoted_and_password_is_owned_by_macos(self):
        with patch.object(network, "_run") as run:
            network._run_admin_macos(["networksetup", "-setmanual", "Heron's LAN", network.current_profile().gcs_ip, network.current_profile().gcs_netmask])
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:2], ["osascript", "-e"])
        self.assertTrue(cmd[2].endswith(" with administrator privileges"))
        self.assertIn("192.168.2.1", cmd[2])
        run.assert_called_once_with(cmd, check=True)

