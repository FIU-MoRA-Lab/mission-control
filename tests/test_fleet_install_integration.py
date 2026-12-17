"""Opt-in offline install test with a real venv/node and isolated process services.

No launchd/systemd registrations or SSH hosts are changed. Set FLEET_INSTALL_TEST=1
and FLEET_WHEELHOUSE to an offline wheelhouse for this machine.
"""
import copy
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import unittest

from backend.fleet import deploy, remote_install


@unittest.skipUnless(os.environ.get("FLEET_INSTALL_TEST") == "1", "requires local sockets and offline wheels")
class OfflineInstallTest(unittest.TestCase):
    def test_real_offline_environment_collects_samples_and_update_preserves_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "node"
            processes, logs = [], []
            inventory = copy.deepcopy(deploy.EXAMPLE)
            inventory["transport"] = "zenoh"
            node = inventory["nodes"][1]
            node.update(connect=[], listen=["tcp/127.0.0.1:0"], sensors=[dict(id="test",
                command=["{python}", "-m", "backend.fleet.demo_sensor", "--rate", "20", "--count", "10"])])
            class ProcessService:
                name = "isolated-test"
                def __init__(self, *_):
                    pass
                def write(self):
                    pass
                def restart(self):
                    for process in processes:
                        if process.poll() is None:
                            process.terminate()
                            process.wait(timeout=10)
                    current = root / "current"
                    log = tempfile.TemporaryFile()
                    logs.append(log)
                    processes.append(subprocess.Popen([str(current / ".venv/bin/python"), "-m", "backend.fleet",
                        "--config", str(current / "node.json"), "run"], cwd=current / "app", stdout=log, stderr=log))
                def health(self):
                    time.sleep(2)
                    if processes[-1].poll() is not None:
                        logs[-1].seek(0)
                        raise RuntimeError(logs[-1].read().decode())
                def stop(self):
                    for process in processes:
                        if process.poll() is None:
                            process.terminate()
            def count():
                with sqlite3.connect(root / "data/journal.sqlite") as db:
                    return db.execute("SELECT count(*) FROM journal WHERE kind='sample'").fetchone()[0]
            try:
                _, payload = deploy.bundle(inventory, node, b"i" * 32, wheelhouse=os.environ["FLEET_WHEELHOUSE"])
                first = remote_install.install(root, payload, service_class=ProcessService)
                self.assertEqual(count(), 10)
                inventory["bytes_per_second"] = 8192
                _, payload = deploy.bundle(inventory, node, b"i" * 32, wheelhouse=os.environ["FLEET_WHEELHOUSE"])
                second = remote_install.install(root, payload, service_class=ProcessService)
                self.assertEqual(second["previous"], first["release"])
                self.assertEqual(count(), 20)
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=10)
                for log in logs:
                    log.close()


if __name__ == "__main__":
    unittest.main()
