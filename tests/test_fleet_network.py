"""Opt-in real Zenoh sockets: FLEET_NETWORK_TEST=1 python -m unittest discover
-s tests -p test_fleet_network.py -v. No boats or actuators are contacted.
"""
import os
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

from backend.fleet.node import Node
from backend.fleet.store import Store


@unittest.skipUnless(os.environ.get("FLEET_NETWORK_TEST") == "1", "requires local socket permission")
class NetworkTest(unittest.TestCase):
    def test_start_without_peer_then_deliver_after_connection_appears(self):
        with tempfile.TemporaryDirectory() as directory:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                endpoint = f"tcp/127.0.0.1:{sock.getsockname()[1]}"
            source = Store(Path(directory) / "pi.sqlite", "pi")
            sink = Store(Path(directory) / "gcs.sqlite", "gcs")
            key = b"offline-start-integration-key-0000"
            origin = Node(source, key, peers=["gcs"], connect=[endpoint], interval=.2)
            destination = Node(sink, key, peers=["pi"], listen=[endpoint], interval=.2)
            try:
                started = time.monotonic()
                origin.start()
                self.assertLess(time.monotonic() - started, 4, "Offline startup must not wait indefinitely for shore")
                for index in range(50):
                    source.append("water", dict(value=index / 5))
                self.assertEqual(source.status()["pending"], 50)
                destination.start()
                deadline = time.monotonic() + 15
                while source.status()["pending"] and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertEqual(source.status()["pending"], 0)
                self.assertEqual(len(sink.records()), 50)
            finally:
                destination.close()
                origin.close()
                source.close()
                sink.close()

    def test_cli_processes_resume_after_source_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = root / "fleet.key"
            key.write_bytes(b"cross-process-integration-key-000")
            key.chmod(0o600)
            stores, configs, endpoints, processes, logs = {}, {}, {}, {}, []
            for name in ("pi", "relay", "gcs"):
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    endpoints[name] = f"tcp/127.0.0.1:{sock.getsockname()[1]}"
                stores[name] = Store(root / f"{name}.sqlite", name)
            for name in stores:
                configs[name] = root / f"{name}.json"
                configs[name].write_text(json.dumps(dict(node=name, database=f"{name}.sqlite", key_file="fleet.key",
                    peers=list(stores), listen=[endpoints[name]],
                    connect=[endpoints["relay"]] if name != "relay" else [], interval=.2)))
            def start(name):
                log = (root / f"{name}.log").open("a")
                logs.append(log)
                processes[name] = subprocess.Popen([sys.executable, "-m", "backend.fleet", "--config", str(configs[name]), "run"],
                                                   stdout=log, stderr=log)
            def wait(predicate):
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    for name, process in processes.items():
                        self.assertIsNone(process.poll(), (root / f"{name}.log").read_text())
                    if predicate():
                        return
                    time.sleep(.05)
                self.fail("CLI nodes failed to converge: " + "\n".join(path.read_text() for path in root.glob("*.log")))
            try:
                for index in range(37):
                    stores["pi"].append("water", dict(data={"index": index, "value": index / 11}))
                start("relay")
                start("pi")
                wait(lambda: len(stores["relay"].records()) == 37)
                source = processes.pop("pi")
                source.terminate()
                self.assertEqual(source.wait(timeout=10), 0)
                start("gcs")
                wait(lambda: len(stores["gcs"].records()) == 37)
                start("pi")
                wait(lambda: stores["pi"].status()["pending"] == 0)
                self.assertEqual(len(stores["gcs"].records()), 37)
            finally:
                for process in processes.values():
                    process.terminate()
                for process in processes.values():
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                for log in logs:
                    log.close()
                for store in stores.values():
                    store.close()

    def test_real_transport_offline_origin_relay_restart_and_return_receipts(self):
        def endpoint():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                return f"tcp/127.0.0.1:{sock.getsockname()[1]}"

        def wait(predicate, timeout=20):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if predicate():
                    return
                time.sleep(.05)
            self.fail("Fleet did not converge before deadline")

        with tempfile.TemporaryDirectory() as directory:
            stores = {name: Store(Path(directory) / (name + ".sqlite"), name) for name in ("pi", "relay", "gcs")}
            endpoints = {name: endpoint() for name in stores}
            key = b"network-integration-test-key-00000"
            nodes = []
            def start(name, connects):
                node = Node(stores[name], key, peers=list(stores), listen=[endpoints[name]],
                            connect=[endpoints[peer] for peer in connects], interval=.2,
                            page_bytes=1024, bytes_per_second=2048)
                node.start()
                nodes.append(node)
                return node
            try:
                relay = start("relay", [])
                origin = start("pi", ["relay"])
                for index in range(150):
                    stores["pi"].append("arbitrary", dict(data=dict(index=index, measurement=index / 7),
                                                         timestamp_ns=index, clock="sensor_boot"))
                wait(lambda: len(stores["relay"].records()) == 150)
                origin.close()
                nodes.remove(origin)
                shore = start("gcs", ["relay"])
                wait(lambda: len(stores["gcs"].records()) == 150)
                wait(lambda: stores["relay"].status()["pending"] == 0)
                self.assertEqual(stores["gcs"].records()[100]["sample"]["data"]["measurement"], 100 / 7)
                # Reopen origin's connection and recover final receipts from the relay.
                origin = start("pi", ["relay"])
                wait(lambda: stores["pi"].status()["pending"] == 0)
                self.assertEqual(len(stores["gcs"].records()), 150)
                for node in nodes:
                    self.assertEqual(node.errors, 0)
            finally:
                for node in reversed(nodes):
                    node.close()
                for store in stores.values():
                    store.close()


if __name__ == "__main__":
    unittest.main()
