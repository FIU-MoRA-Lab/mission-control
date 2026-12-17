"""Recovery, relay delivery and bounded-input tests independent of boat hardware."""
import hashlib
import hmac
from pathlib import Path
import tempfile
import threading
import unittest
import zlib

from backend.fleet.store import Store, digest
from backend.fleet.wire import MAGIC, MAX_PACKET, decode, encode


def synchronize(source, target):
    while True:
        page = source.page(target.cursor(source.node, source.epoch), max_bytes=1024, limit=7)
        if not page["items"]:
            return
        target.accept_page(source.node, page)


class FleetTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.stores = []

    def tearDown(self):
        for store in self.stores:
            store.close()
        self.directory.cleanup()

    def store(self, name):
        store = Store(Path(self.directory.name) / f"{name}.sqlite", name)
        self.stores.append(store)
        return store

    def test_disconnected_origin_to_relay_to_shore_and_receipt_return(self):
        origin, relay, shore = (self.store(name) for name in ("pi", "relay", "gcs"))
        for index in range(101):
            origin.append("/sensors/arbitrary", dict(data=dict(index=index, measurement=index / 13),
                                                   clock="sensor_boot", timestamp_ns=index * 98765))
        synchronize(origin, relay)
        self.assertEqual(relay.status()["pending"], 101)
        # Origin is now offline: shore only contacts the relay.
        synchronize(relay, shore)
        self.assertEqual(len(shore.records()), 101)
        self.assertEqual(shore.records()[77]["sample"]["data"]["measurement"], 77 / 13)
        self.assertEqual(shore.status()["pending"], 0)
        synchronize(shore, relay)
        synchronize(relay, origin)
        self.assertEqual(origin.status()["pending"], 0)
        synchronize(origin, shore)
        self.assertEqual(len(shore.records()), 101)

    def test_restart_cursor_and_no_duplicate_samples(self):
        origin, sink = self.store("pi"), self.store("gcs")
        for index in range(15):
            origin.append("water", dict(data={"reading": index}))
        page = origin.page(0, limit=3)
        self.assertTrue(sink.accept_page("pi", page))
        sink.close()
        self.stores.remove(sink)
        sink = self.store("gcs")
        self.assertEqual(sink.cursor("pi", origin.epoch), 3)
        self.assertFalse(sink.accept_page("pi", page))
        synchronize(origin, sink)
        self.assertEqual(len(sink.records()), 15)

    def test_failed_page_is_atomic_and_does_not_advance_cursor(self):
        origin, sink = self.store("pi"), self.store("gcs")
        origin.append("water", dict(value=1))
        origin.append("water", dict(value=2))
        page = origin.page(0)
        page["items"][1][1]["body"]["sample"]["value"] = 999
        with self.assertRaisesRegex(ValueError, "checksum"):
            sink.accept_page("pi", page)
        self.assertEqual(sink.tip, 0)
        self.assertEqual(sink.cursor("pi", origin.epoch), 0)
        synchronize(origin, sink)
        self.assertEqual(len(sink.records()), 2)

    def test_source_sequence_collision_rejected(self):
        origin, sink = self.store("pi"), self.store("gcs")
        origin.append("water", dict(value=1))
        synchronize(origin, sink)
        page = origin.page(0)
        item = page["items"][0][1]
        item["body"]["sample"] = dict(value=2)
        item["id"] = digest(item["body"])
        with self.assertRaises(Exception):
            sink.accept_page("another", page)
        self.assertEqual(len(sink.records()), 1)

    def test_quota_failure_preserves_existing_records(self):
        origin = self.store("pi")
        origin.quota_bytes = 1000
        origin.append("water", dict(value=1))
        with self.assertRaisesRegex(OSError, "quota"):
            origin.append("water", dict(value="x" * 1000))
        self.assertEqual(len(origin.records()), 1)

    def test_batched_capture_is_atomic_and_sequences_do_not_skip_on_failure(self):
        origin, sink = self.store("pi"), self.store("gcs")
        origin.append_many("water", [dict(value=n) for n in range(50)])
        with self.assertRaises(ValueError):
            origin.append_many("water", [dict(value=50), dict(value=float("nan"))])
        origin.append_many("water", [dict(value=n) for n in range(50, 75)])
        synchronize(origin, sink)
        rows = sink.records()
        self.assertEqual([row["seq"] for row in rows], list(range(1, 76)))
        self.assertEqual([row["sample"]["value"] for row in rows], list(range(75)))

    def test_large_pages_preserve_every_sample_and_default_page_compatibility(self):
        origin, sink = self.store("pi"), self.store("gcs")
        for batch in range(8):
            origin.append_many("burst", [dict(index=batch * 128 + n) for n in range(128)])
        self.assertEqual(len(origin.page(0)["items"]), 128)
        page = origin.page(0, limit=512)
        self.assertEqual(len(page["items"]), 512)
        sink.accept_page("pi", page)
        synchronize(origin, sink)
        rows = sink.records(limit=2000)
        self.assertEqual([row["sample"]["index"] for row in rows], list(range(1024)))

    def test_concurrent_arbitrary_sensor_streams(self):
        store = self.store("pi")
        failures = []
        def produce(stream):
            try:
                for index in range(50):
                    store.append(stream, dict(data={"vector": [1.2, 3.4], "index": index}))
            except Exception as exc:
                failures.append(exc)
        threads = [threading.Thread(target=produce, args=(f"sensor-{n}",)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(failures)
        self.assertEqual(len(store.records()), 200)

    def test_existing_sensor_manager_persists_every_produced_sample(self):
        import sys
        from backend.fleet.__main__ import SensorSink
        from boats.bluerobotics.backend.sensors.runtime import SensorManager
        store = self.store("pi")
        sink = SensorSink(store, "gcs")
        manager = SensorManager({"sensors": [dict(id="test_v1", command=[sys.executable, "-m", "backend.fleet.demo_sensor",
                               "--rate", "200", "--count", "100"], metadata=dict(units={"value": "unitless"}))]}, lambda: sink)
        manager.start()
        try:
            manager._threads[0].join(timeout=10)
            self.assertEqual(manager.state()["test_v1"]["status"], "finished")
            self.assertEqual(manager.state()["test_v1"]["samples"], 100)
            rows = store.records()
            self.assertEqual(len(rows), 100)
            self.assertEqual([row["sample"]["data"]["index"] for row in rows], list(range(100)))
            self.assertEqual(rows[0]["sample"]["metadata"]["units"], {"value": "unitless"})
        finally:
            manager.close()

    def test_batched_sensor_manager_flushes_tail_and_idle_samples(self):
        import sys
        import time
        from backend.fleet.__main__ import SensorSink
        from boats.bluerobotics.backend.sensors.runtime import SensorManager
        store = self.store("pi")
        sink = SensorSink(store, "gcs")
        script = "import json,time; [print(json.dumps({'data':{'index':n}}),flush=True) for n in range(137)]; time.sleep(.5)"
        manager = SensorManager({"sensors": [dict(id="burst", command=[sys.executable, "-c", script])]},
                                lambda: sink, batch_size=128, batch_interval=.01)
        manager.start()
        try:
            deadline = time.monotonic() + 3
            while len(store.records()) < 137 and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(len(store.records()), 137)
            self.assertEqual(manager.state()["burst"]["samples"], 137)
            self.assertEqual([row["sample"]["data"]["index"] for row in store.records()], list(range(137)))
        finally:
            manager.close()

    def test_batched_sensor_shutdown_commits_a_partial_batch(self):
        import sys
        import time
        from backend.fleet.__main__ import SensorSink
        from boats.bluerobotics.backend.sensors.runtime import SensorManager
        store = self.store("pi")
        sink = SensorSink(store, "gcs")
        manager = SensorManager({"sensors": [dict(id="tail", command=[sys.executable, "-c",
            "import time; print('{\"data\":{\"value\":1}}',flush=True); time.sleep(60)"])]},
            lambda: sink, batch_size=128, batch_interval=1)
        manager.start()
        time.sleep(.2)
        manager.close()
        self.assertEqual(len(store.records()), 1)

    def test_data_survives_abrupt_producer_process_exit(self):
        import subprocess
        import sys
        path = str(Path(self.directory.name) / "crash.sqlite")
        script = "from backend.fleet.store import Store; import os,sys; s=Store(sys.argv[1], 'pi'); s.append('water', {'value': 1.234}); os._exit(9)"
        result = subprocess.run([sys.executable, "-c", script, path], check=False)
        self.assertEqual(result.returncode, 9)
        recovered = Store(path, "pi")
        try:
            self.assertEqual(recovered.records()[0]["sample"]["value"], 1.234)
        finally:
            recovered.close()

    def test_live_lane_deduplicates_against_archive_and_expires_missions(self):
        origin, sink = self.store("pi"), self.store("gcs")
        origin.append("gps", dict(lat=25.0, lon=-80.0), kind="position")
        origin.append("plan", dict(revision=1), destination="pi", kind="mission", expires_ns=1)
        items = origin.live_items()
        self.assertEqual(len(items), 1)
        sink.accept_live(items)
        synchronize(origin, sink)
        self.assertEqual(len(sink.records()), 2)
        with self.assertRaisesRegex(ValueError, "expiry"):
            origin.append("plan", dict(revision=2), kind="mission")

    def test_packet_authentication_and_decompression_bound(self):
        key = b"k" * 32
        message = dict(type="test", data=[1.25, 2**60, "arbitrary"])
        packet = encode(message, key)
        self.assertEqual(decode(packet, key), message)
        with self.assertRaisesRegex(ValueError, "authentication"):
            decode(packet, b"x" * 32)
        body = MAGIC + zlib.compress(b"x" * (MAX_PACKET + 1))
        bomb = body + hmac.digest(key, body, hashlib.sha256)
        with self.assertRaisesRegex(ValueError, "oversized"):
            decode(bomb, key)


if __name__ == "__main__":
    unittest.main()
