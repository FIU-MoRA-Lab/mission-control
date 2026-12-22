"""Onboard portion of mission-control deploy. Executed over SSH with Python 3."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

action, boat, payload = sys.argv[1:]
config = json.loads(payload)
bench = boat == "bench" and Path("/opt/mission-control-zenoh-bench/docker/docker").exists()
root = Path("/var/lib/mission-control-zenoh-bench" if bench else f"/var/lib/mission-control/{boat}")
docker = ["docker"]
if bench:
    docker = ["/opt/mission-control-zenoh-bench/docker/docker", "-H",
              "unix:///run/mission-control-zenoh-bench/docker.sock"]
elif not shutil.which("docker"):
    sys.exit("Install Docker Engine on the onboard computer first.")
names = {key: f"mission-control-{boat}-{key}-1" for key in ("router", "onboard-router", "motion", "recorder")}
if boat == "blueboat":
    names["blueboat"] = "mission-control-blueboat"
if bench:
    names = dict(router="zenoh-bench-router", motion="zenoh-bench-motion", recorder="zenoh-bench-recorder",
                 **{"onboard-router": "zenoh-bench-onboard"})


def run(*args, **kwargs):
    return subprocess.check_output([*docker, *args], text=True, **kwargs).strip()


def existing():
    found = set(run("ps", "-a", "--format", "{{.Names}}").splitlines())
    return {key: json.loads(run("inspect", name))[0] for key, name in names.items() if name in found}


def revision(current):
    return {key: value["Id"] for key, value in current.items()}


def inspect(current):
    arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    if not arch:
        sys.exit("Use 64-bit ARM or x86 Linux on the onboard computer.")
    settings = {}
    keys = {"MISSION_CONTROL_ENABLE_MOTION": "ENABLE_MOTION",
            "MISSION_CONTROL_BAG_SEGMENT_SECONDS": "BAG_SEGMENT_SECONDS"}
    for key in ("HOST", "PORT", "GPS_PORT", "THRUST", "RECOVERY"):
        keys["MISSION_CONTROL_SURVEYOR_" + key] = "SURVEYOR_" + key
    for service in ("recorder", "motion", "blueboat"):
        if service in current:
            for entry in current[service]["Config"]["Env"]:
                key, _, value = entry.partition("=")
                if key in keys:
                    settings[keys[key]] = value
    port = 17447 if bench or boat == "blueboat" else 7447
    router = "blueboat" if "blueboat" in current else "router"
    if not bench and router in current:
        for entry in current[router]["Config"]["Env"]:
            if entry.startswith("ZENOH_CONFIG_OVERRIDE=connect/endpoints="):
                settings["ZENOH_PEERS"] = entry.split("=", 2)[2].split(";")[0]
        ports = current[router]["HostConfig"]["PortBindings"] or {}
        if ports.get("7447/tcp"):
            port = int(ports["7447/tcp"][0]["HostPort"])
        if ports.get("14550/udp"):
            binding = ports["14550/udp"][0]
            settings.update(MAVLINK_PORT=binding["HostPort"], MAVLINK_BIND_IP=binding["HostIp"])
    print(json.dumps(dict(platform="linux/" + arch, port=port, settings=settings,
                          revision=revision(current), docker=docker,
                          images=run("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").splitlines())))


def check_stack():
    active = existing()
    single = "blueboat" in active
    expected = {"blueboat"} if single else {"router", "onboard-router", "motion", "recorder"}
    if set(active) != expected:
        raise RuntimeError("Incomplete or mixed deployment")
    for key in expected:
        name = names[key]
        if run("inspect", "--format", "{{.State.Status}}", name) != "running":
            raise RuntimeError(f"{name} is not running")
    query = json.dumps({"path": "/viewer/state"}) + "\n"
    # The supervisor gives the external router its own Zenoh configuration.
    # SDK clients inside this container must use normal local discovery.
    client = ["env", "-u", "ZENOH_CONFIG_OVERRIDE"] if single else []
    result = run("exec", "-i", names["blueboat" if single else "motion"], *client, "bash", "/app/entrypoint.sh", "/usr/bin/python3",
                 "-m", "backend.ros.node", "sdk", "--namespace", "/" + boat, input=query, timeout=15)
    reply = json.loads(result.splitlines()[-1])
    state = reply.get("result", {})
    if state.get("boat") != ("heron" if boat == "bench" else boat) or not state.get("recording_available"):
        raise RuntimeError(reply.get("error", "Waiting for the ROS controller and recorder"))
    return state


def launch(key, service, data, topics, digest):
    args = ["run", "-d", "--name", names[key], "--restart", "unless-stopped", "--init", "--pull", "never",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--label", "mission.release=" + digest]
    profile = root / "arm.json"
    if key == "blueboat" and profile.is_file():
        args += ["--platform", "linux/arm64", "--security-opt", f"seccomp={profile}"]
    env = service.get("environment", {}).copy()
    if bench:
        args += ["--network", "host"]
        if key == "router":
            endpoints = ["tcp/127.0.0.1:17447", f"tcp/{config['address']}:17447"]
            env["ZENOH_CONFIG_OVERRIDE"] = "listen/endpoints=" + json.dumps(endpoints) + ";listen/timeout_ms=250;listen/exit_on_failure=false"
        elif key == "onboard-router":
            env["ZENOH_CONFIG_OVERRIDE"] = 'listen/endpoints=["tcp/127.0.0.1:17446"]'
        else:
            env["ZENOH_CONFIG_OVERRIDE"] = 'connect/endpoints=["tcp/127.0.0.1:17447"]'
            env["MISSION_CONTROL_ONBOARD_ZENOH"] = "tcp/127.0.0.1:17446"
    elif key in ("router", "blueboat"):
        for port in service["ports"]:
            args += ["-p", "{host_ip}:{published}:{target}/{protocol}".format(**port)]
    else:
        args += ["--network", "container:" + names["router"]]
    if key in ("motion", "recorder", "blueboat"):
        args += ["-v", f"{data}:/data", "-v", f"{topics}:/config/topics.json:ro", "--stop-timeout", "30"]
    for variable, value in env.items():
        args += ["-e", f"{variable}={value}"]
    run(*args, service["image"], *(service.get("command") or []))


def apply(current):
    if revision(current) != config["revision"]:
        sys.exit("Another deployment changed the containers. Run deploy again.")
    services = config["services"]
    digest = hashlib.sha256(json.dumps([services, config["topics"]], sort_keys=True).encode()).hexdigest()
    if current and set(current) == set(services) and all((item["Config"]["Labels"] or {}).get("mission.release") == digest
                                 and item["State"]["Running"] for item in current.values()):
        check_stack()
        print("Already up to date.")
        return
    if any(current.get(key, {}).get("State", {}).get("Running") for key in ("motion", "recorder", "blueboat")):
        state = check_stack()
        control = (state.get("sdk") or {}).get("control") or {}
        mission = state.get("mission") or {}
        if (state.get("recording_status") == "recording" or state.get("armed") or state.get("control")
                or control.get("status") == "active" or mission.get("status") in {"uploading", "starting", "running"}):
            sys.exit("Save the recording, release control and disarm before updating.")
    data = root / "data" if bench else root
    for mount in current.get("blueboat", current.get("motion", {})).get("Mounts", []):
        if mount["Destination"] == "/data":
            data = Path(mount["Source"])
    data.mkdir(parents=True, exist_ok=True)
    topics = root / f"topics-{digest}.json"
    topics.write_text(config["topics"])
    order = tuple(names)
    old = {}
    started = []
    try:
        for key in reversed(order):
            if key in current:
                name = names[key]
                backup = name + "-old-" + current[key]["Id"][:12]
                run("rename", name, backup)
                old[key] = backup
                run("stop", backup)
        for key in order:
            if key not in services:
                continue
            started.append(key)
            launch(key, services[key], data, topics, digest)
        for attempt in range(4):
            time.sleep(2)
            try:
                check_stack()
                break
            except (RuntimeError, subprocess.SubprocessError, ValueError, IndexError):
                if attempt == 3:
                    raise
    except BaseException:
        print("Update failed. Restoring previous containers.", file=sys.stderr)
        for key in reversed(started):
            subprocess.run([*docker, "rm", "-f", names[key]], stdout=subprocess.DEVNULL)
        for key in order:
            if key in old:
                run("rename", old[key], names[key])
                if current[key]["State"]["Running"]:
                    run("start", names[key])
        raise
    for backup in old.values():
        run("rm", backup)
    previous = {item["Config"]["Image"] for item in current.values()
                if (item["Config"]["Labels"] or {}).get("mission.release")}
    for image in previous - {service["image"] for service in services.values()}:
        if image.startswith("mission-control-ros") and ":deploy-" in image:
            subprocess.run([*docker, "image", "rm", image], stdout=subprocess.DEVNULL)
    print(f"Updated {len(services)} container(s). Data directory: {data}")


if __name__ == "__main__":
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "inspect":
            inspect(existing())
        else:
            apply(existing())
