"""Deployment dispatch, saved GCS connections and onboard update protections."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import launch
from backend.ros import deploy
from backend.ros.client import ZenohClient


class DeployTests(unittest.TestCase):
    def test_motion_requires_explicit_choice(self):
        for option, expected in (([], None), (["--enable-motion"], True), (["--disable-motion"], False)):
            with patch.object(sys, "argv", ["mission-control", "--boat", "heron", "deploy", *option]), \
                    patch.object(deploy, "deploy") as install:
                launch.main()
                self.assertIs(install.call_args.args[0].motion, expected)

    def test_bench_cannot_enable_motion(self):
        with patch("sys.stderr"), self.assertRaises(SystemExit), patch.object(deploy, "deploy") as install:
            deploy.main(["--boat", "bench", "deploy", "--enable-motion"])
        install.assert_not_called()

    def test_saved_endpoint_is_used_by_sdk(self):
        with tempfile.TemporaryDirectory() as folder, patch("backend.ros.client.deployment_path") as profile:
            profile.return_value = Path(folder) / "blueboat.json"
            profile.return_value.write_text(json.dumps({"endpoint": "tcp/192.168.2.31:7447"}))
            client = ZenohClient.for_boat("blueboat")
            self.assertEqual(client.endpoint, "tcp/192.168.2.31:7447")
            self.assertEqual(client.namespace, "/blueboat")

    def test_ssh_target_cannot_be_an_option(self):
        with self.assertRaises(ValueError):
            deploy.ssh_command("heron", "-oProxyCommand=echo")


@unittest.skipIf(sys.platform == "win32", "The onboard installer targets Linux")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("installer", deploy.DEPLOY / "install.py")
        self.module = importlib.util.module_from_spec(spec)
        with patch.object(sys, "argv", ["-", "apply", "heron", "{}"]), patch("shutil.which", return_value="docker"):
            spec.loader.exec_module(self.module)
        self.current = {"motion": {"State": {"Running": True}, "Id": "123",
                                   "Config": {"Env": ["MISSION_CONTROL_ENABLE_MOTION=1"]}}}
        self.module.config = dict(revision={"motion": "123"}, services={}, topics="{}")

    def test_preserve_motion_setting(self):
        with patch("platform.machine", return_value="aarch64"), \
                patch.object(self.module, "run", return_value=""), patch("builtins.print") as output:
            self.module.inspect(self.current)
            self.assertEqual(json.loads(output.call_args.args[0])["settings"]["ENABLE_MOTION"], "1")

    def test_busy_boat_refuses_restart(self):
        for state in ({"recording_status": "recording"}, {"armed": True}, {"control": True},
                      {"sdk": {"control": {"status": "active"}}}, {"mission": {"status": "running"}}):
            with patch.object(self.module, "check_stack", return_value=state), \
                    patch.object(self.module, "run") as docker, self.assertRaisesRegex(SystemExit, "disarm"):
                self.module.apply(self.current)
            docker.assert_not_called()

    def test_concurrent_deployment_refused(self):
        with self.assertRaisesRegex(SystemExit, "Another deployment"):
            self.module.apply({})

    def test_failed_launch_restores_old_containers_in_dependency_order(self):
        installer = self.module
        current = {key: {"State": {"Running": True}, "Config": {"Labels": {}}, "Id": key}
                   for key in installer.names}
        installer.config.update(revision=installer.revision(current), services=dict.fromkeys(current, {}))
        with tempfile.TemporaryDirectory() as folder, patch.object(installer, "root", Path(folder)), \
                patch.object(installer, "check_stack", return_value={"recording_status": "paused"}), \
                patch.object(installer, "launch", side_effect=RuntimeError("launch failed")), \
                patch.object(installer, "run") as docker, patch("subprocess.run"), patch("sys.stderr"):
            with self.assertRaisesRegex(RuntimeError, "launch failed"):
                installer.apply(current)
        started = [call.args[1] for call in docker.call_args_list if call.args[0] == "start"]
        self.assertEqual(started, list(installer.names.values()))


class BlueBoatMigrationTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("installer", deploy.DEPLOY / "install.py")
        self.installer = importlib.util.module_from_spec(spec)
        with patch.object(sys, "argv", ["-", "apply", "blueboat", "{}"]), patch("shutil.which", return_value="docker"):
            spec.loader.exec_module(self.installer)
        self.old = {key: {"State": {"Running": True}, "Config": {"Labels": {}}, "Id": key}
                    for key in self.installer.names if key != "blueboat"}
        self.installer.config.update(revision=self.installer.revision(self.old),
                                     services={"blueboat": {"image": "new"}}, topics="{}")

    def test_failed_migration_restores_legacy_services(self):
        m = self.installer
        with tempfile.TemporaryDirectory() as folder, patch.object(m, "root", Path(folder)), \
                patch.object(m, "check_stack", return_value={"recording_status": "paused"}), \
                patch.object(m, "launch", side_effect=RuntimeError("launch failed")) as launch_one, \
                patch.object(m, "run") as docker, patch("subprocess.run"), patch("sys.stderr"):
            with self.assertRaisesRegex(RuntimeError, "launch failed"):
                m.apply(self.old)
        self.assertEqual(launch_one.call_count, 1)
        self.assertEqual(launch_one.call_args.args[0], "blueboat")
        self.assertEqual([c.args[1] for c in docker.call_args_list if c.args[0] == "start"],
                         [m.names[k] for k in self.old])

    def test_single_health_check_uses_local_discovery(self):
        m = self.installer
        reply = json.dumps({"result": {"boat": "blueboat", "recording_available": True}})
        with patch.object(m, "existing", return_value={"blueboat": {}}), \
                patch.object(m, "run", side_effect=["running", reply]) as docker:
            self.assertTrue(m.check_stack()["recording_available"])
            self.assertIn("ZENOH_CONFIG_OVERRIDE", docker.call_args.args)

    def test_single_preserves_port_and_motion(self):
        item = {"Config": {"Env": ["MISSION_CONTROL_ENABLE_MOTION=0"]},
                "HostConfig": {"PortBindings": {"7447/tcp": [{"HostPort": "17448"}]}}, "Id": "id"}
        with patch("platform.machine", return_value="aarch64"), \
                patch.object(self.installer, "run", return_value=""), patch("builtins.print") as output:
            self.installer.inspect({"blueboat": item})
        info = json.loads(output.call_args.args[0])
        self.assertEqual(info["port"], 17448)
        self.assertEqual(info["settings"]["ENABLE_MOTION"], "0")
