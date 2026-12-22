"""Build the boat stack on the GCS and install it through SSH."""

import argparse
import gzip
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import platform as host_platform
import time

from backend.paths import ROOT
from .client import ZenohClient, deployment_path
from .topic_store import load_policies

DEPLOY = ROOT / "deploy" / "ros"


def ssh_command(boat, target):
    if not re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w][\w.-]*", target):
        raise ValueError("Use an SSH alias or user@host")
    command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
               "-o", "StrictHostKeyChecking=yes"]
    if boat == "bench" and target == "diana@192.168.2.2":
        keys = ROOT / "state" / "fleet"
        command += ["-F", os.devnull, "-o", "IdentitiesOnly=yes",
                    "-o", f"UserKnownHostsFile={keys / 'known_hosts'}",
                    "-i", str(keys / "pi_deploy_ed25519")]
    return [*command, target]


def compose(boat, address, port, settings, platform):
    args = ["docker", "compose", "--env-file", os.devnull, "-f", str(DEPLOY / "compose.yaml")]
    if boat == "blueboat":
        args[-1] = str(DEPLOY / "compose.blueboat.yaml")
    elif boat != "bench":
        variant = "surveyor" if boat == "surveyor" else "bluerobotics"
        args += ["-f", str(DEPLOY / f"compose.{variant}.yaml")]
    env = dict(os.environ, BOAT_ID=boat, BOAT_PROFILE="heron" if boat == "bench" else boat,
               ZENOH_BIND_IP=address, ZENOH_PORT=str(port), DOCKER_DEFAULT_PLATFORM=platform,
               MAVLINK_BIND_IP=address, ENABLE_MOTION="0")
    env.update(settings)
    services = json.loads(subprocess.check_output([*args, "config", "--format", "json"], env=env))["services"]
    print(f"Building {platform} images for {boat}…", flush=True)
    build = subprocess.run([*args, "build", *[k for k in services if "build" in services[k]]], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if build.returncode:
        raise RuntimeError("Docker build failed:\n" + build.stdout[-3500:])
    images = {}
    for service in services.values():
        image = service["image"]
        if image not in images:
            # BuildKit attestations change even when all runtime layers are cached.
            details = json.loads(subprocess.check_output(["docker", "image", "inspect", image]))[0]
            if details["Architecture"] != platform.split("/")[1]:
                raise ValueError(f"Expected {platform} for {image}. Check Docker cross-platform builds.")
            runtime = [details["RootFS"]["Layers"], details["Config"]]
            image_id = hashlib.sha256(json.dumps(runtime, sort_keys=True).encode()).hexdigest()
            tag = image.split(":")[0] + ":deploy-" + image_id[:20]
            subprocess.run(["docker", "image", "tag", image, tag], check=True)
            images[image] = tag
        service["image"] = images[image]
    return {key: {k: v for k, v in service.items() if k in {"image", "environment", "ports", "command"}}
            for key, service in services.items()}


def upload(ssh, docker, images, platform):
    print("Transferring new images over SSH…", flush=True)
    save = ["docker", "image", "save", f"--platform={platform}", *images]
    with subprocess.Popen(save, stdout=subprocess.PIPE) as source:
        with subprocess.Popen([*ssh, shlex.join(["sudo", "-n", *docker, "image", "load"])], stdin=subprocess.PIPE) as target:
            try:
                with gzip.GzipFile(fileobj=target.stdin, mode="wb", compresslevel=1) as stream:
                    while chunk := source.stdout.read(1024 * 1024):
                        stream.write(chunk)
            finally:
                source.stdout.close()
                target.stdin.close()
        if source.wait() or target.returncode:
            raise RuntimeError("Image transfer failed. Run deploy again to resume.")


def deploy(args):
    boat = args.boat
    path = deployment_path(boat)
    saved = json.loads(path.read_text()) if path.exists() else {}
    target = args.ssh or saved.get("ssh") or ("diana@192.168.2.2" if boat == "bench" else boat)
    ssh = ssh_command(boat, target)
    script = (DEPLOY / "install.py").read_text()
    def remote(action, **data):
        command = shlex.join(["sudo", "-n", "python3", "-", action, boat, json.dumps(data)])
        return subprocess.check_output([*ssh, command], input=script.encode()).decode().strip()

    print(f"Checking {boat} at {target}…", flush=True)
    peer = subprocess.check_output([*ssh, 'echo "$SSH_CONNECTION"'], text=True).split()
    if len(peer) != 4:
        raise RuntimeError("Could not determine the onboard address from SSH")
    address = peer[2]
    address = str(ipaddress.IPv4Address(address))
    info = json.loads(remote("inspect"))
    platform = info["platform"]
    port = info["port"]
    settings = info["settings"]
    if args.motion is not None:
        settings["ENABLE_MOTION"] = str(int(args.motion))
    if args.recovery:
        lat, lon = args.recovery
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Enter recovery latitude and longitude in decimal degrees")
        settings["SURVEYOR_RECOVERY"] = f"{lat},{lon}"
    topics = args.topics or saved.get("topics") or DEPLOY / "topics.json"
    topics = Path(topics).resolve()
    load_policies(topics)
    services = compose(boat, address, port, settings, platform)
    images = sorted({s["image"] for s in services.values()} - set(info["images"]))
    if images:
        upload(ssh, info["docker"], images, platform)
    print("Checking and applying the onboard configuration…", flush=True)
    print(remote("apply", services=services, topics=topics.read_text(), address=address,
                 revision=info["revision"]))
    endpoint = f"tcp/{address}:{port}"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    profile = dict(ssh=target, endpoint=endpoint)
    if topics != DEPLOY / "topics.json":
        profile["topics"] = str(topics)
    temporary.write_text(json.dumps(profile))
    temporary.replace(path)
    local_arch = "arm64" if host_platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    if boat == "blueboat" or platform != f"linux/{local_arch}":
        from .client import _build_image

        if _build_image():
            raise RuntimeError("Could not build the local ROS client")
    print(f"Checking ROS over Zenoh at {endpoint}…", flush=True)
    client = ZenohClient(endpoint, f"/{boat}")
    connection = client.sdk_transport()
    try:
        for _ in range(4):
            state = connection.request("/viewer/state")
            if state.get("recording_available"):
                break
            time.sleep(1)
        if state.get("boat") != ("heron" if boat == "bench" else boat):
            raise RuntimeError("The remote SDK returned the wrong boat")
        if not state.get("recording_available"):
            raise RuntimeError("The recorder did not respond")
        motion = "simulation" if state.get("demo") else ("enabled" if state.get("commands_enabled") else "disabled")
        print(f"{boat} ready. Motion {motion}. Recorder {state['recording_status']}.")
    finally:
        connection.close()


def main(argv):
    parser = argparse.ArgumentParser(prog="mission-control", description="Install or update the boat's ROS containers")
    parser.add_argument("--boat", required=True, choices=("bench", "heron", "blueboat", "surveyor"))
    parser.add_argument("command", choices=["deploy"])
    parser.add_argument("--ssh", help="SSH alias or user@host, remembered after deployment")
    parser.add_argument("--topics", type=Path, help="Topic policy JSON to install on the boat")
    parser.add_argument("--recovery", type=float, nargs=2, metavar=("LAT", "LON"))
    motion = parser.add_mutually_exclusive_group()
    motion.add_argument("--enable-motion", dest="motion", action="store_true", default=None)
    motion.add_argument("--disable-motion", dest="motion", action="store_false")
    args = parser.parse_args(argv)
    if args.boat == "bench" and args.motion is not None:
        parser.error("The bench always uses simulation")
    if args.recovery and args.boat != "surveyor":
        parser.error("--recovery applies to Surveyor")
    try:
        deploy(args)
    except subprocess.CalledProcessError as exc:
        parser.exit(1, f"{exc.cmd[0]} failed (exit {exc.returncode}). See the message above.\n")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"{exc}\n")
