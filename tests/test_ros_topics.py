"""Topic settings and durable cursor behavior for the ROS gateway."""

import json
from pathlib import Path
import tempfile
import unittest

from backend.ros.topic_store import GPS_TOPIC, GPS_TYPE, TopicPolicy, TopicStore, load_policies


class TopicStoreTests(unittest.TestCase):
    def test_policies_default_to_local_only_for_custom_topics(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "topics.json"
            config.write_text(json.dumps({
                "topics": {"water": {"type": "std_msgs/msg/String", "record": True}},
            }))
            policy = load_policies(config)["water"]
            self.assertTrue(policy.record)
            self.assertTrue(policy.bag)
            self.assertFalse(policy.live or policy.latest or policy.history)

            config.write_text(json.dumps({
                "topics": {"water": {"type": "std_msgs/msg/String", "history": True}},
            }))
            with self.assertRaisesRegex(ValueError, "requires local recording"):
                load_policies(config)

    def test_gps_live_publication_is_independent_of_disk_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "topics.json"
            config.write_text(json.dumps({"topics": {GPS_TOPIC: {
                "type": GPS_TYPE, "record": False, "bag": False, "live": False,
            }, "water": {"type": "std_msgs/msg/String", "bag": True}}}))
            policies = load_policies(config)
            self.assertTrue(policies[GPS_TOPIC].live)
            self.assertFalse(policies[GPS_TOPIC].bag or policies[GPS_TOPIC].record)
            self.assertTrue(policies["water"].bag)
            self.assertFalse(policies["water"].record)

    def test_history_cursor_survives_restart_and_retention(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "topics.sqlite"
            policy = TopicPolicy("std_msgs/msg/String", True, True, True, True, 2, 8)
            store = TopicStore(path)
            first = store.record("water", policy, b"first")
            second = store.record("water", policy, b"second")
            third = store.record("water", policy, b"third")
            store.close()

            store = TopicStore(path)
            try:
                self.assertEqual(store.read("water", policy, after=first.sequence), [second, third])
                self.assertEqual(store.read("water", policy, latest=True), [third])
                with self.assertRaisesRegex(ValueError, "size limit"):
                    store.record("water", policy, b"123456789")
                fourth = store.record("water", policy, b"fourth")
                self.assertGreater(fourth.sequence, third.sequence)
                self.assertEqual(store.read("water", policy, limit=1), [third])
            finally:
                store.close()
