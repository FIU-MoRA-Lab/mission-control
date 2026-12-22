"""Bounded local ROS message history and the sharing policy for each topic."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import threading
import time

MAX_PAGE = 100
MAX_PAGE_BYTES = 512 * 1024
TOPIC = re.compile(r"[a-zA-Z_]\w*(/[a-zA-Z_]\w*)*", re.ASCII)
GPS_TOPIC = "telemetry/fix"
GPS_TYPE = "sensor_msgs/msg/NavSatFix"
DEFAULT_TOPICS = {
    GPS_TOPIC: {
        "type": GPS_TYPE,
        "record": True, "live": True, "latest": True, "history": True,
        "retain_samples": 7200, "max_sample_bytes": 1024,
    }
}


@dataclass(frozen=True)
class TopicPolicy:
    message_type: str
    record: bool
    live: bool
    latest: bool
    history: bool
    retain_samples: int
    max_sample_bytes: int
    bag: bool = False


def load_policies(path=None):
    if path is None:
        topics = DEFAULT_TOPICS
    else:
        config = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(config, dict) or set(config) != {"topics"} or not isinstance(config["topics"], dict):
            raise ValueError("Topic settings must contain a topics object")
        topics = {GPS_TOPIC: {"type": GPS_TYPE}, **config["topics"]}
    result = {}
    flags = ("record", "live", "latest", "history")
    allowed = {"type", *flags, "bag", "retain_samples", "max_sample_bytes"}
    for topic, options in topics.items():
        if not TOPIC.fullmatch(topic) or not isinstance(options, dict) or set(options) - allowed:
            raise ValueError(f"Invalid topic settings for {topic}")
        message_type = options.get("type")
        if not isinstance(message_type, str) or not re.fullmatch(r"\w+/msg/\w+", message_type, re.ASCII):
            raise ValueError(f"Set the ROS message type for {topic}")
        settings = {key: options.get(key, False) for key in flags}
        settings["bag"] = options.get("bag", settings["record"])
        if any(type(value) is not bool for value in settings.values()):
            raise ValueError(f"Recording and sharing flags must be booleans for {topic}")
        if settings["history"] and not settings["record"]:
            raise ValueError(f"History sharing requires local recording for {topic}")
        if topic == GPS_TOPIC:
            if message_type != GPS_TYPE:
                raise ValueError(f"{GPS_TOPIC} must use {GPS_TYPE}")
            settings["live"] = True
        retain = options.get("retain_samples", 3600)
        size = options.get("max_sample_bytes", 65536)
        if type(retain) is not int or not 1 <= retain <= 100_000:
            raise ValueError(f"retain_samples must be between 1 and 100000 for {topic}")
        if type(size) is not int or not 1 <= size <= 256 * 1024:
            raise ValueError(f"max_sample_bytes must be between 1 and 262144 for {topic}")
        result[topic] = TopicPolicy(message_type, **settings, retain_samples=retain, max_sample_bytes=size)
    return result


@dataclass(frozen=True)
class Sample:
    sequence: int
    recorded_ns: int
    cdr: bytes


class TopicStore:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.db:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS samples (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic TEXT NOT NULL,
                    message_type TEXT NOT NULL,
                    recorded_ns INTEGER NOT NULL,
                    cdr BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS stream ON samples (topic, message_type, sequence);
            """)

    def record(self, topic, policy, cdr):
        if len(cdr) > policy.max_sample_bytes:
            raise ValueError(f"{topic} sample exceeds its configured size limit")
        stamp = time.time_ns()
        with self.lock, self.db:
            sequence = self.db.execute(
                "INSERT INTO samples(topic,message_type,recorded_ns,cdr) VALUES (?,?,?,?)",
                (topic, policy.message_type, stamp, cdr),
            ).lastrowid
            self.db.execute("""
                DELETE FROM samples
                WHERE topic=? AND message_type=? AND sequence <= (
                    SELECT sequence FROM samples WHERE topic=? AND message_type=?
                    ORDER BY sequence DESC LIMIT 1 OFFSET ?
                )
            """, (topic, policy.message_type, topic, policy.message_type, policy.retain_samples))
        return Sample(sequence, stamp, cdr)

    def read(self, topic, policy, *, after=0, limit=MAX_PAGE, latest=False):
        if not 1 <= limit <= MAX_PAGE or not 0 <= after <= 2**63 - 1:
            raise ValueError(f"Choose a valid sequence cursor and page size of 1–{MAX_PAGE}")
        order = "DESC" if latest else "ASC"
        rows = []
        size = 0
        with self.lock:
            for sequence, stamp, cdr in self.db.execute(f"""
                SELECT sequence, recorded_ns, cdr FROM samples
                WHERE topic=? AND message_type=? AND sequence>?
                ORDER BY sequence {order} LIMIT ?
            """, (topic, policy.message_type, after, 1 if latest else limit)):
                size += len(cdr)
                if size > MAX_PAGE_BYTES:
                    break
                rows.append(Sample(sequence, stamp, cdr))
        return rows

    def close(self):
        self.db.close()
