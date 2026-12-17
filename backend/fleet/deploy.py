"""Fleet inventory, deterministic bundles, and deployment over ordinary SSH.

Usage: python -m backend.fleet.deploy init
       python -m backend.fleet.deploy plan
       python -m backend.fleet.deploy install
No password fields are accepted; SSH handles authentication interactively.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import tarfile

from .store import canonical, identifier

ROOT = Path(__file__).resolve().parents[2]
ZENOH_VERSION = "1.10.2"
EXAMPLE = {
    "fleet": "boats", "network": "vpn", "destination": "gcs", "transport": "dtn7",
    "dtn7": {"cla_bind": "0.0.0.0"},
    "nodes": [
        {"id": "gcs", "local": True, "address": "100.64.0.10", "dtn7": {"binary_source": "state/dtn7-bin/dtnd-darwin-arm64"}},
        {"id": "boat_a", "host": "boat-a.local", "user": "diana", "address": "100.64.0.11", "dtn7": {"binary_source": "state/dtn7-bin/dtnd-linux-arm64"}},
        {"id": "boat_b", "host": "boat-b.local", "user": "diana", "address": "100.64.0.12", "dtn7": {"binary_source": "state/dtn7-bin/dtnd-linux-arm64"}},
    ],
}


def load_inventory(path):
    inventory = json.loads(Path(path).read_text())
    allowed = {"fleet", "network", "destination", "nodes", "bytes_per_second", "page_bytes", "interval", "quota_bytes",
               "ingest_batch_samples", "ingest_batch_ms", "page_items", "transport", "dtn7", "record_destinations"}
    if not isinstance(inventory, dict) or set(inventory) - allowed:
        raise ValueError("Unknown inventory fields; see fleet.example.json")
    identifier(inventory.get("fleet"))
    if inventory.get("network") not in {"vpn", "trusted-lan"}:
        raise ValueError("Set network to vpn or trusted-lan; raw TCP does not encrypt sensor data")
    nodes = inventory.get("nodes")
    if not isinstance(nodes, list) or not 2 <= len(nodes) <= 64:
        raise ValueError("A fleet needs 2–64 nodes")
    ids, endpoints = set(), set()
    fields = {"id", "local", "host", "user", "ssh_port", "identity_file", "known_hosts_file", "address", "port", "python", "directory",
              "sensors", "listen", "connect", "bytes_per_second", "page_bytes", "interval", "quota_bytes",
              "ingest_batch_samples", "ingest_batch_ms", "page_items", "transport", "dtn7", "record_destinations"}
    for node in nodes:
        if not isinstance(node, dict) or set(node) - fields:
            raise ValueError("Unknown node fields; credentials belong in SSH, not the inventory")
        name = identifier(node.get("id"))
        if name in ids:
            raise ValueError(f"Duplicate node ID: {name}")
        ids.add(name)
        if "local" in node and type(node["local"]) is not bool:
            raise ValueError("local must be a boolean")
        for field in ("host", "user", "address", "python", "directory", "identity_file", "known_hosts_file"):
            if field in node and (not isinstance(node[field], str) or not node[field] or any(c.isspace() or ord(c) < 32 for c in node[field])):
                raise ValueError(f"Invalid {field} for {name}")
        if not node.get("local") and (not node.get("host") or node["host"].startswith("-")):
            raise ValueError(f"Remote node {name} needs an SSH host")
        if node.get("user", "").startswith("-"):
            raise ValueError("Invalid SSH user")
        if node.get("python", "python3").startswith("-"):
            raise ValueError("Invalid Python executable")
        for field in ("port", "ssh_port"):
            if field in node and (type(node[field]) is not int or not 1 <= node[field] <= 65535):
                raise ValueError(f"Invalid {field}")
        address = node.get("address")
        if not address or any(c in address for c in "/#?;[]") or address.startswith("-"):
            raise ValueError(f"Node {name} needs a fleet-reachable IP or DNS address")
        endpoint = (address, node.get("port", 7447))
        if endpoint in endpoints:
            raise ValueError("Nodes must have unique address/port pairs")
        endpoints.add(endpoint)
        for field in ("connect", "listen"):
            if field in node and (not isinstance(node[field], list) or any(not isinstance(v, str) or not v for v in node[field])):
                raise ValueError(f"{field} must be an endpoint list")
        if not isinstance(node.get("sensors", []), list):
            raise ValueError("sensors must be a list")
    if inventory.get("destination", "gcs") not in ids:
        raise ValueError("destination must name a fleet node")
    if sum(bool(node.get("local")) for node in nodes) > 1:
        raise ValueError("At most one node can be local; use SSH for other machines")
    return inventory


def endpoint(node):
    address = node["address"]
    if ":" in address:
        address = f"[{address}]"
    return f"tcp/{address}:{node.get('port', 7447)}"


def node_config(inventory, node):
    nodes = inventory["nodes"]
    index = nodes.index(node)
    # Each pair needs one dialer, not two. Connections retry when peers are absent.
    config = dict(node=node["id"], database="data/journal.sqlite", key_file="fleet.key",
                  destination=inventory.get("destination", "gcs"),
                  prefix="mission/fleet/" + inventory["fleet"] + "/v1",
                  peers=[other["id"] for other in nodes if other != node],
                  listen=node.get("listen", [f"tcp/[::]:{node.get('port', 7447)}"]),
                  connect=node.get("connect", [endpoint(other) for other in nodes[:index]]),
                  sensors=node.get("sensors", []))
    for field, default in (("bytes_per_second", 16384), ("page_bytes", 32768), ("interval", 2), ("quota_bytes", 1024**3),
                           ("ingest_batch_samples", 1), ("ingest_batch_ms", 10), ("page_items", 128)):
        config[field] = node.get(field, inventory.get(field, default))
    if "record_destinations" in node or "record_destinations" in inventory:
        config["record_destinations"] = node.get("record_destinations", inventory.get("record_destinations"))
        if not isinstance(config["record_destinations"], list) or not config["record_destinations"] or set(config["record_destinations"]) - {other["id"] for other in nodes}:
            raise ValueError("record_destinations must name fleet nodes")
    config["transport"] = node.get("transport", inventory.get("transport", "zenoh"))
    if config["transport"] not in {"zenoh", "dtn7"}:
        raise ValueError("Unknown transport")
    if config["transport"] == "dtn7":
        settings = dict(inventory.get("dtn7", {}), **node.get("dtn7", {}))
        settings.pop("binary_source", None)
        config["dtn7"] = dict(dict(api_port=3000, cla_port=4556, lifetime_seconds=86400, peers=[
            f"tcp://{other['address']}:{other.get('dtn7', {}).get('cla_port', inventory.get('dtn7', {}).get('cla_port', 4556))}/{other['id']}"
            for other in nodes if other != node]), **settings)
        config["dtn7"]["binary"] = "app/bin/dtnd"
        config["dtn7"]["workdir"] = "dtn7-store"
        from .dtn import daemon_args
        daemon_args(config)
    # Fail locally before connecting to a machine or creating a deployment key.
    from boats.bluerobotics.backend.sensors.runtime import SensorManager
    if config["transport"] == "zenoh":
        from .node import Node
        class PreviewStore:
            pass
        preview = PreviewStore()
        preview.node = node["id"]
        Node(preview, b"0" * 32, peers=config["peers"], listen=config["listen"], connect=config["connect"],
             prefix=config["prefix"], interval=config["interval"], bytes_per_second=config["bytes_per_second"],
             page_bytes=config["page_bytes"], page_items=config["page_items"])
    elif type(config["bytes_per_second"]) is not int or not 1024 <= config["bytes_per_second"] <= 100 * 1024**2:
        raise ValueError("bytes_per_second must be an integer between 1 KiB/s and 100 MiB/s")
    if type(config["quota_bytes"]) is not int or config["quota_bytes"] < 1024**2:
        raise ValueError("quota_bytes must be an integer of at least 1 MiB")
    SensorManager({"sensors": config["sensors"]}, lambda: None, batch_size=config["ingest_batch_samples"],
                  batch_interval=config["ingest_batch_ms"] / 1000)
    return config


def source_files():
    paths = [ROOT / "backend/__init__.py", *sorted((ROOT / "backend/fleet").glob("*.py")),
             ROOT / "backend/fleet/RECORDER_TESTS.md", ROOT / "backend/fleet/RECORDER.md", ROOT / "backend/fleet/dtn7-sled.patch", ROOT / "backend/fleet/DTN7_TESTS.md", ROOT / "backend/fleet/DTN7-LICENSE.txt", ROOT / "backend/fleet/README.md", ROOT / "backend/fleet/REFERENCE.md", ROOT / "backend/fleet/fleet.example.json",
             ROOT / "boats/__init__.py", ROOT / "boats/bluerobotics/__init__.py",
             ROOT / "boats/bluerobotics/backend/__init__.py", ROOT / "boats/bluerobotics/backend/logger/__init__.py",
             ROOT / "boats/bluerobotics/backend/logger/session_recorder.py", ROOT / "boats/bluerobotics/backend/logger/records.py", ROOT / "boats/bluerobotics/backend/sensors/__init__.py",
             ROOT / "boats/bluerobotics/backend/sensors/runtime.py"]
    return {"app/" + str(path.relative_to(ROOT)): path.read_bytes() for path in paths}


def fleet_key(output):
    output.mkdir(parents=True, exist_ok=True)
    output.chmod(0o700)
    path = output / "fleet.key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(secrets.token_bytes(32))
    if path.stat().st_mode & 0o077 or len(path.read_bytes()) != 32:
        raise ValueError("Existing fleet.key must be 32 bytes and mode 600; keep this key for future updates")
    return path.read_bytes()


def bundle(inventory, node, key, *, wheelhouse=None):
    if len(key) != 32:
        raise ValueError("Fleet key must contain exactly 32 bytes")
    files = source_files()
    files["node.json"] = canonical(node_config(inventory, node))
    files["fleet.key"] = key
    if json.loads(files["node.json"]).get("transport") == "dtn7":
        source = node.get("dtn7", {}).get("binary_source", inventory.get("dtn7", {}).get("binary_source"))
        if not source:
            raise ValueError("dtn7.binary_source must name the DTN7 binary for this target platform")
        files["app/bin/dtnd"] = Path(source).expanduser().read_bytes()
    if wheelhouse:
        wheels = list(Path(wheelhouse).glob("*.whl"))
        if not wheels:
            raise ValueError("Offline wheelhouse has no .whl files")
        for path in wheels:
            files["wheels/" + path.name] = path.read_bytes()
    release = hashlib.sha256(b"".join(name.encode() + b"\0" + hashlib.sha256(data).digest() for name, data in sorted(files.items()))).hexdigest()[:20]
    files["manifest.json"] = canonical(dict(release=release, node=node["id"], zenoh=ZENOH_VERSION, transport=node.get("transport", inventory.get("transport", "zenoh")), offline=bool(wheelhouse)))
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w:gz") as archive:
        for name, data in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode, entry.mtime = len(data), 0o600, 0
            archive.addfile(entry, io.BytesIO(data))
    return release, result.getvalue()


def command(node, action, root):
    # The bootstrap is stdlib-only; no installed Mission Control is needed remotely.
    script = (Path(__file__).with_name("remote_install.py")).read_text()
    argv = [node.get("python", "python3"), "-c", script, action, root]
    if node.get("local"):
        return argv
    ssh = ["ssh", "-o", "ConnectTimeout=10", "-o", "StrictHostKeyChecking=accept-new"]
    if node.get("ssh_port"):
        ssh += ["-p", str(node["ssh_port"])]
    if node.get("identity_file"):
        ssh += ["-i", str(Path(node["identity_file"]).expanduser()), "-o", "IdentitiesOnly=yes"]
    if node.get("known_hosts_file"):
        ssh += ["-o", "UserKnownHostsFile=" + str(Path(node["known_hosts_file"]).expanduser())]
    target = (node["user"] + "@" if node.get("user") else "") + node["host"]
    return ssh + [target, shlex.join(argv)]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Install and manage a fleet from one inventory, using existing SSH access")
    parser.add_argument("--inventory", default="fleet.json")
    parser.add_argument("--output", default=None, help="Private build directory; defaults to state/fleet-deploy/<fleet>")
    parser.add_argument("--only", help="Comma-separated node IDs")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init", help="Write an example inventory without overwriting an existing file")
    sub.add_parser("plan", help="Validate and show configs; no keys, files or host changes")
    for name in ("prepare", "install"):
        child = sub.add_parser(name, help="Build private node bundles" if name == "prepare" else "Install/update nodes and start services")
        child.add_argument("--wheelhouse", help="Offline wheels directory containing builds for each target platform")
    for name in ("status", "restart", "stop", "rollback", "logs"):
        sub.add_parser(name)
    args = parser.parse_args(argv)
    if args.action == "init":
        with Path(args.inventory).open("x") as handle:
            json.dump(EXAMPLE, handle, indent=2)
            handle.write("\n")
        print(f"Created {args.inventory}; replace the example hosts and fleet addresses before installing.")
        return 0
    inventory = load_inventory(args.inventory)
    configs = {node["id"]: node_config(inventory, node) for node in inventory["nodes"]}
    selected = set(args.only.split(",")) if args.only else set(configs)
    if not selected or selected - set(configs):
        parser.error("--only must name nodes present in the inventory")
    nodes = [node for node in inventory["nodes"] if node["id"] in selected]
    if args.action == "plan":
        print(json.dumps(dict(fleet=inventory["fleet"], network=inventory["network"], nodes=[
            dict(id=node["id"], target="local" if node.get("local") else node["host"],
                 directory=node.get("directory", f".local/share/mission-fleet/{inventory['fleet']}"),
                 config=configs[node["id"]]) for node in nodes]), indent=2))
        return 0
    output = Path(args.output or ROOT / "state/fleet-deploy" / inventory["fleet"]).resolve()
    key = fleet_key(output) if args.action in {"prepare", "install"} else None
    failed = False
    for node in nodes:
        try:
            payload = None
            if key is not None:
                release, payload = bundle(inventory, node, key, wheelhouse=args.wheelhouse)
                path = output / (node["id"] + ".tar.gz")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    os.fchmod(handle.fileno(), 0o600)
                    handle.write(payload)
                print(f"{node['id']}: prepared release {release}", flush=True)
            if args.action == "prepare":
                continue
            root = node.get("directory", f".local/share/mission-fleet/{inventory['fleet']}")
            # SSH prompts on /dev/tty; stdin is reserved for the bundle, never a password.
            result = subprocess.run(command(node, args.action, root), input=payload, check=False)
            if result.returncode:
                failed = True
                print(f"{node['id']}: {args.action} failed (exit {result.returncode}); continuing fleet", file=sys.stderr)
        except (OSError, ValueError) as exc:
            failed = True
            print(f"{node['id']}: {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
