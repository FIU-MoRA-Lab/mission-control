"""Installer tests isolate OS services and exercise actual release files/archives."""
import copy
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from backend.fleet import deploy, remote_install


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.inventory = copy.deepcopy(deploy.EXAMPLE)
        self.inventory["transport"] = "zenoh"
        self.key = b"k" * 32
        self.calls = []
        self.service = None

    def tearDown(self):
        self.temp.cleanup()

    def load(self, value):
        path = self.root / "fleet.json"
        path.write_text(json.dumps(value))
        return deploy.load_inventory(path)

    def fake_runner(self, argv, **kwargs):
        self.calls.append([str(arg) for arg in argv])
        return subprocess.CompletedProcess(argv, 0, "ok")

    def service_class(self, root, node):
        owner = self
        class FakeService:
            name = "test-service"
            def write(self):
                pass
            def restart(self):
                owner.calls.append(["restart", (root / "current").resolve().name])
            def health(self):
                if getattr(owner, "fail_health", False):
                    raise RuntimeError("startup failed")
            def stop(self):
                owner.calls.append(["stop"])
        return FakeService()

    def install(self, inventory=None):
        inventory = inventory or self.inventory
        release, payload = deploy.bundle(inventory, inventory["nodes"][1], self.key)
        result = remote_install.install(self.root / "node", payload, runner=self.fake_runner, service_class=self.service_class)
        self.assertEqual(result["release"], release)
        return result

    def test_default_mesh_has_one_dialer_per_pair_and_all_peers(self):
        inventory = self.load(self.inventory)
        configs = [deploy.node_config(inventory, node) for node in inventory["nodes"]]
        self.assertEqual([len(config["connect"]) for config in configs], [0, 1, 2])
        self.assertEqual(configs[2]["peers"], ["gcs", "boat_a"])
        self.assertEqual(configs[2]["destination"], "gcs")

    def test_linux_working_directory_is_an_absolute_systemd_path(self):
        root = self.root / "install"
        with patch.object(remote_install.sys, "platform", "linux"), patch.object(remote_install.Path, "home", return_value=self.root):
            service = remote_install.Service(root, "pi")
            service.write()
        line = next(line for line in service.path.read_text().splitlines() if line.startswith("WorkingDirectory="))
        self.assertTrue(Path(line.split("=", 1)[1]).is_absolute(), "systemd does not strip quotes from WorkingDirectory")

    def test_mac_restart_retries_transient_launchd_removal_race(self):
        with patch.object(remote_install.sys, "platform", "darwin"), patch.object(remote_install.Path, "home", return_value=self.root):
            service = remote_install.Service(self.root / "install", "gcs")
        results = [subprocess.CompletedProcess([], 0, ""), subprocess.CompletedProcess([], 5, "Input/output error"),
                   subprocess.CompletedProcess([], 0, "")]
        with patch.object(remote_install, "run", side_effect=results) as run, patch.object(remote_install.time, "sleep"):
            service.restart()
        self.assertEqual(sum(call.args[0][1] == "bootstrap" for call in run.call_args_list), 2)

    def test_duplicate_ids_addresses_and_passwords_rejected(self):
        for change in (lambda inv: inv["nodes"][1].update(id="gcs"),
                       lambda inv: inv["nodes"][1].update(address="100.64.0.10"),
                       lambda inv: inv["nodes"][1].update(password="not-allowed")):
            inventory = copy.deepcopy(self.inventory)
            change(inventory)
            with self.assertRaises(ValueError):
                self.load(inventory)

    def test_key_is_private_and_reused_for_updates(self):
        output = self.root / "build"
        key = deploy.fleet_key(output)
        self.assertEqual(key, deploy.fleet_key(output))
        self.assertEqual((output / "fleet.key").stat().st_mode & 0o777, 0o600)

    def test_plan_does_not_create_keys_or_contact_hosts(self):
        inventory = self.root / "fleet.json"
        inventory.write_text(json.dumps(self.inventory))
        output = self.root / "not-created"
        with patch("subprocess.run") as command, patch("sys.stdout", new_callable=io.StringIO) as stdout:
            result = deploy.main(["--inventory", str(inventory), "--output", str(output), "plan"])
        self.assertEqual(result, 0)
        self.assertFalse(output.exists())
        command.assert_not_called()
        self.assertEqual(len(json.loads(stdout.getvalue())["nodes"]), 3)

    def test_install_update_preserves_data_and_is_idempotent(self):
        first = self.install()
        database = self.root / "node/data/journal.sqlite"
        database.parent.mkdir()
        database.write_bytes(b"preserve actual journal here")
        again = self.install()
        self.assertEqual(first["release"], again["release"])
        self.assertEqual(sum("venv" in call for call in self.calls), 1)
        changed = copy.deepcopy(self.inventory)
        changed["bytes_per_second"] = 4096
        second = self.install(changed)
        self.assertEqual(second["previous"], first["release"])
        self.assertEqual(database.read_bytes(), b"preserve actual journal here")
        self.assertEqual((self.root / "node/current").resolve().name, second["release"])

    def test_failed_update_restores_previous_release(self):
        first = self.install()
        changed = copy.deepcopy(self.inventory)
        changed["page_bytes"] = 16384
        self.fail_health = True
        with self.assertRaisesRegex(RuntimeError, "startup failed"):
            self.install(changed)
        self.assertEqual((self.root / "node/current").resolve().name, first["release"])
        state = json.loads((self.root / "node/installation.json").read_text())
        self.assertEqual(state["release"], first["release"])

    def test_first_failed_install_stops_service_and_removes_current(self):
        self.fail_health = True
        with self.assertRaises(RuntimeError):
            self.install()
        self.assertFalse((self.root / "node/current").exists())
        self.assertIn(["stop"], self.calls)

    def test_changed_key_cannot_silently_partition_existing_fleet(self):
        self.install()
        self.key = b"x" * 32
        with self.assertRaisesRegex(ValueError, "different fleet key"):
            self.install()

    def test_offline_wheels_and_sensor_placeholders(self):
        wheelhouse = self.root / "wheels"
        wheelhouse.mkdir()
        (wheelhouse / "example.whl").write_bytes(b"wheel")
        inventory = copy.deepcopy(self.inventory)
        node = inventory["nodes"][1]
        node["sensors"] = [dict(id="sensor", command=["{python}", "{release}/adapter.py"])]
        _, payload = deploy.bundle(inventory, node, self.key, wheelhouse=wheelhouse)
        files, manifest, config = remote_install.unpack(payload)
        self.assertTrue(manifest["offline"])
        self.assertEqual(files["wheels/example.whl"], b"wheel")
        expanded = remote_install.expanded_config(config, self.root / "node", self.root / "release")
        self.assertEqual(expanded["sensors"][0]["command"][0], str(self.root / "release/.venv/bin/python"))

    def test_dtn_bundle_installs_native_binary_and_preserves_queue_location(self):
        inventory = copy.deepcopy(self.inventory)
        inventory["transport"] = "dtn7"
        binary = self.root / "dtnd"
        binary.write_bytes(b"native-target-binary")
        node = inventory["nodes"][1]
        node["dtn7"]["binary_source"] = str(binary)
        config = deploy.node_config(inventory, node)
        self.assertEqual(len(config["dtn7"]["peers"]), 2)
        first = self.install(inventory)
        root = self.root / "node"
        executable = root / "current/app/bin/dtnd"
        self.assertEqual(executable.read_bytes(), b"native-target-binary")
        self.assertTrue(executable.stat().st_mode & 0o100)
        config = json.loads((root / "current/node.json").read_text())
        self.assertEqual(config["dtn7"]["workdir"], str(root / "dtn7-store"))
        self.assertTrue(any("cbor2==5.6.5" in call for call in self.calls))
        self.assertFalse(any("eclipse-zenoh==1.10.2" in call for call in self.calls))
        queue = root / "dtn7-store"
        queue.mkdir(); (queue / "retained").write_bytes(b"pending bundle")
        inventory["bytes_per_second"] = 4096
        second = self.install(inventory)
        self.assertEqual(second["previous"], first["release"])
        self.assertEqual((queue / "retained").read_bytes(), b"pending bundle")

    def test_unsafe_archive_and_modified_bundle_rejected(self):
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            entry = tarfile.TarInfo("../escape")
            entry.size = 1
            archive.addfile(entry, io.BytesIO(b"x"))
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            remote_install.unpack(output.getvalue())
        _, payload = deploy.bundle(self.inventory, self.inventory["nodes"][1], self.key)
        files, _, _ = remote_install.unpack(payload)
        files["node.json"] = files["node.json"].replace(b"boat_a", b"boat_z")
        output = io.BytesIO()
        with tarfile.open(fileobj=output, mode="w:gz") as archive:
            for name, data in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        with self.assertRaisesRegex(ValueError, "checksum"):
            remote_install.unpack(output.getvalue())

    def test_ssh_arguments_do_not_allow_shell_interpolation(self):
        node = self.inventory["nodes"][1]
        node["directory"] = ".local/share/a'$(false)"
        command = deploy.command(node, "status", node["directory"])
        import shlex
        remote = shlex.split(command[-1])
        self.assertEqual(remote[-1], node["directory"])
        self.assertNotIn("password", " ".join(command))

    def test_private_known_hosts_file_keeps_boat_ip_reuse_separate(self):
        node = self.inventory["nodes"][1]
        node["known_hosts_file"] = str(self.root / "known_hosts")
        command = deploy.command(node, "status", ".local/share/mission-fleet/boats")
        self.assertIn("UserKnownHostsFile=" + node["known_hosts_file"], command)


if __name__ == "__main__":
    unittest.main()
