"""Run with python -m backend.fleet --help; no vehicle-control dependencies."""
import argparse
import json
import logging
from pathlib import Path
import signal
import sys
import time

from .store import Store


class SensorSink:
    """Existing SensorManager-compatible durable sink; no in-memory drop queue."""
    def __init__(self, store, destination, *, archive=None):
        self.store, self.destination = store, destination
        self.archive = archive

    def write(self, record):
        self.write_many([record])

    def write_many(self, records):
        if not records or any(record.topic != records[0].topic for record in records):
            raise ValueError("Sensor batch must contain one stream")
        if self.archive:
            self.archive.write_many(records, journal_prefix="")
            return
        samples = []
        for record in records:
            payload = record.payload
            samples.append(dict(data=payload["data"],
                          timestamp_ns=payload["timestamp_ns"], clock=payload["clock"],
                          receive_timestamp_ns=record.receive_timestamp_ns,
                          metadata=json.loads(payload["sensor_metadata"])))
        self.store.append_many(records[0].topic, samples, destination=self.destination)


def load_config(path):
    path = Path(path).resolve()
    config = json.loads(path.read_text())
    allowed = {"node", "database", "key_file", "peers", "listen", "connect", "prefix",
               "interval", "bytes_per_second", "page_bytes", "quota_bytes", "sensors", "destination",
               "ingest_batch_samples", "ingest_batch_ms", "page_items", "transport", "dtn7", "record_destinations"}
    if not isinstance(config, dict) or set(config) - allowed:
        raise ValueError("Unknown fleet configuration fields")
    for field in ("database", "key_file"):
        value = Path(config[field]).expanduser()
        config[field] = str(value if value.is_absolute() else path.parent / value)
    if config.get("transport", "zenoh") not in {"zenoh", "dtn7"}:
        raise ValueError("Unknown transport")
    if config.get("transport") == "dtn7":
        config["dtn7"] = dict(config["dtn7"])
        for field in ("binary", "workdir"):
            value = Path(config["dtn7"][field]).expanduser()
            config["dtn7"][field] = str(value if value.is_absolute() else path.parent / value)
    return config


def open_store(config):
    return Store(config["database"], config["node"], quota_bytes=config.get("quota_bytes", 1024**3))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Durable sensor collection and opportunistic fleet replication")
    parser.add_argument("--config", required=True, help="Node JSON config; relative paths resolve beside this file")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run", help="Start configured transport and configured sensor producers")
    sub.add_parser("status", help="Read durable journal counts and final-delivery backlog")
    publish = sub.add_parser("publish", help="Durably append one generic message; does not execute missions")
    publish.add_argument("--stream", required=True)
    publish.add_argument("--destination")
    publish.add_argument("--kind", choices=["sample", "position", "mission"], default="sample")
    publish.add_argument("--ttl", type=float, help="Expiry in seconds, required for mission messages")
    publish.add_argument("--json", required=True, help="Sample object, or @path to a JSON file")
    ingest = sub.add_parser("ingest", help="Durably ingest generic sensor JSONL from stdin")
    ingest.add_argument("--stream", required=True)
    ingest.add_argument("--destination")
    export = sub.add_parser("export", help="Export stored samples as JSONL, optionally follow for Mission Control")
    export.add_argument("--origin")
    export.add_argument("--stream")
    export.add_argument("--after", type=int, default=0)
    export.add_argument("--follow", action="store_true")
    export.add_argument("--sensor-jsonl", action="store_true", help="Emit SensorManager data/timestamp/clock format")
    view = sub.add_parser("rerun", help="Project committed SQLite history to a Rerun recording")
    view.add_argument("--output", type=Path, required=True)
    view.add_argument("--origin")
    view.add_argument("--agent")
    view.add_argument("--stream")
    view.add_argument("--after", type=int, default=0)
    view.add_argument("--follow", action="store_true")
    view.add_argument("--connect", help="Optional Rerun gRPC receiver URL")
    send = sub.add_parser("send", help="Commit an agent message; DTN7 handles forwarding")
    send.add_argument("--to", required=True)
    send.add_argument("--agent")
    send.add_argument("--recipient")
    send.add_argument("--ttl", type=float)
    send.add_argument("--json", required=True)
    mailbox = sub.add_parser("messages", help="Read committed messages addressed to this agent")
    mailbox.add_argument("--agent")
    mailbox.add_argument("--after", type=int, default=0)
    mailbox.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    store = open_store(config)
    try:
        if args.command == "run":
            run(config, store)
        elif args.command == "rerun":
            from .rerun import export
            export(args.config, args)
        elif args.command in {"send", "messages"}:
            from .recording import RecorderArchive
            archive = RecorderArchive(args.config, agent=args.agent)
            try:
                if args.command == "send":
                    item = archive.send_message(args.to, json.loads(args.json), recipient=args.recipient, ttl=args.ttl)
                    print(json.dumps(dict(id=item['id'], accepted=True)))
                else:
                    for row in archive.messages(after=args.after, limit=args.limit):
                        print(json.dumps(row, allow_nan=False))
            finally:
                archive.close()
        elif args.command == "status":
            status = store.status()
            if config.get("transport") == "dtn7":
                from .dtn import Api
                status["transport"] = "dtn7-bpv7"
                try:
                    api = Api(config["dtn7"]["api_port"])
                    status["local_handoff_pending"] = store.db.execute("SELECT count(*) FROM dtn_outbox WHERE handed_off=0").fetchone()[0]
                    status["local_handoff_confirmed"] = store.db.execute("SELECT count(*) FROM dtn_outbox WHERE handed_off=1").fetchone()[0]
                    status["dtn7"] = api.json("/status/info")
                    status["dtn7_retained_bundles"] = len(api.json("/status/bundles"))
                except Exception as exc:
                    status["dtn7_api_error"] = str(exc)
            print(json.dumps(status, sort_keys=True))
        elif args.command == "publish":
            sample = json.loads(Path(args.json[1:]).read_text() if args.json.startswith("@") else args.json)
            if args.ttl is not None and not 0 < args.ttl <= 365 * 86400:
                raise ValueError("TTL must be positive and at most one year")
            expiry = time.time_ns() + int(args.ttl * 1e9) if args.ttl is not None else None
            item = store.append(args.stream, sample, kind=args.kind, expires_ns=expiry,
                                destination=args.destination or config.get("destination", "gcs"))
            print(json.dumps(dict(id=item["id"], accepted=True)))
        elif args.command == "ingest":
            for line in sys.stdin:
                if line.strip():
                    item = store.append(args.stream, json.loads(line),
                                        destination=args.destination or config.get("destination", "gcs"))
                    print(json.dumps(dict(id=item["id"], accepted=True)), flush=True)
        elif args.command == "export":
            if args.sensor_jsonl and (not args.origin or not args.stream):
                raise ValueError("Sensor JSONL export requires --origin and --stream to preserve stream identity")
            after = args.after
            while True:
                rows = store.records(after=after, origin=args.origin, stream=args.stream)
                for row in rows:
                    after = row["index"]
                    output = row
                    if args.sensor_jsonl:
                        sample = row["sample"]
                        if sample.get("schema") == "mission.record.v1":
                            sample = sample["payload"]
                        output = dict(data=sample.get("data", sample))
                        if sample.get("timestamp_ns") is not None and sample.get("clock") in {"sensor_boot", "sensor_unix"}:
                            output.update(timestamp_ns=sample["timestamp_ns"], clock=sample["clock"])
                    print(json.dumps(output, allow_nan=False), flush=True)
                if len(rows) == 1000:
                    continue
                if not args.follow:
                    break
                time.sleep(.2)
    finally:
        store.close()


def run(config, store):
    key_path = Path(config["key_file"])
    if key_path.stat().st_mode & 0o077:
        raise ValueError("Fleet key file must only be accessible by its owner (chmod 600)")
    options = {name: config[name] for name in ("peers", "listen", "connect", "prefix", "interval", "bytes_per_second", "page_bytes", "page_items") if name in config}
    if config.get("transport") == "dtn7":
        from .dtn import DtnNode
        node = DtnNode(store, key_path.read_bytes(), config)
    else:
        from .node import Node
        node = Node(store, key_path.read_bytes(), **options)
    manager = None
    if config.get("sensors"):
        from boats.bluerobotics.backend.sensors.runtime import SensorManager
        archive = None
        if config.get('transport') == 'dtn7':
            from .recording import RecorderArchive
            archive = RecorderArchive(config, store=store, agent=store.node)
        sink = SensorSink(store, config.get("destination", "gcs"), archive=archive)
        manager = SensorManager({"sensors": config["sensors"]}, lambda: sink,
                                batch_size=config.get("ingest_batch_samples", 1),
                                batch_interval=config.get("ingest_batch_ms", 10) / 1000)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    def stopping(*_):
        node.stop.set()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stopping)
    try:
        node.start()
        if manager:
            manager.start()
        logging.info("Fleet node %s started", store.node)
        last_status = 0
        while not node.stop.wait(.5):
            if manager:
                errors = {name: state for name, state in manager.state().items() if state["status"] == "error"}
                if errors:
                    raise RuntimeError(f"Sensor ingestion failed; samples were not silently dropped: {errors}")
            if time.monotonic() - last_status >= 10:
                logging.info("status %s", json.dumps(node.status(), sort_keys=True))
                last_status = time.monotonic()
    finally:
        if manager:
            manager.close()
        node.close()


if __name__ == "__main__":
    main()
