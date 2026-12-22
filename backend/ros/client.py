"""Run native ROS tools or the portable ROS client image against a Zenoh router."""

import argparse
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import tomllib
from urllib.parse import urlsplit

from .stdio import ProcessTransport

ENDPOINT_ENV = "MISSION_CONTROL_ZENOH_ENDPOINT"
NAMESPACE_ENV = "MISSION_CONTROL_ROS_NAMESPACE"
PYTHON_ENV = "MISSION_CONTROL_ROS_PYTHON"
IMAGE = "mission-control-ros:bench"
VM_HOST = "host.docker.internal"


def _endpoint_parts(endpoint):
    if not isinstance(endpoint, str) or not endpoint.startswith("tcp/"):
        raise ValueError(f"Set {ENDPOINT_ENV} or pass a Zenoh endpoint in tcp/HOST:PORT form")
    try:
        parsed = urlsplit("tcp://" + endpoint[4:])
        host, port = parsed.hostname, parsed.port
    except ValueError as exc:
        raise ValueError("Invalid Zenoh TCP endpoint") from exc
    if (not host or not port or parsed.path or parsed.query or parsed.fragment
            or parsed.username is not None or any(ch.isspace() for ch in endpoint)):
        raise ValueError("Invalid Zenoh TCP endpoint")
    return host, port


@contextmanager
def _relay(target):
    stop = threading.Event()

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                with socket.create_connection(target, timeout=5) as peer:
                    self.request.settimeout(5)
                    pairs = {self.request: peer, peer: self.request}
                    while not stop.is_set():
                        ready, _, _ = select.select(list(pairs), [], [], 0.25)
                        for source in ready:
                            chunk = source.recv(65536)
                            if not chunk:
                                return
                            pairs[source].sendall(chunk)
            except OSError:
                # A disconnected peer closes this link. Future connections get a new link.
                return

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Relay) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},
                                  name="mission-control-zenoh-relay", daemon=True)
        thread.start()
        try:
            yield f"tcp/{VM_HOST}:{server.server_address[1]}"
        finally:
            stop.set()
            server.shutdown()
            thread.join()


def _docker():
    binary = shutil.which("docker")
    if binary is None:
        raise RuntimeError("Install Docker for the ROS client image or configure a native ROS Python")
    return binary


def deployment_path(boat):
    from backend.paths import data_directory

    return data_directory() / "state" / "ros" / f"{boat}.json"


class ZenohClient:
    def __init__(self, endpoint=None, namespace=None, ros_python=None):
        self.endpoint = endpoint if endpoint is not None else os.environ.get(ENDPOINT_ENV)
        self.target = _endpoint_parts(self.endpoint)
        name = namespace if namespace is not None else os.environ.get(NAMESPACE_ENV, "/bench")
        if (not isinstance(name, str) or not name or
                not re.fullmatch(r"/?([a-zA-Z_][a-zA-Z_0-9]*(/[a-zA-Z_][a-zA-Z_0-9]*)*)?", name)):
            raise ValueError("Choose a ROS namespace such as /bench or /boat_a")
        self.namespace = "/" + name.lstrip("/")
        self.ros_python = ros_python or os.environ.get(PYTHON_ENV)

    @classmethod
    def for_boat(cls, boat, ros_python=None):
        if boat not in ("bench", "heron", "blueboat", "surveyor"):
            raise ValueError("Unknown ROS boat")
        path = deployment_path(boat)
        if path.exists():
            settings = json.loads(path.read_text())
            return cls(settings["endpoint"], f"/{boat}", ros_python)
        if boat == "bench":
            with Path(__file__).with_name("bench.toml").open("rb") as source:
                settings = tomllib.load(source)
            return cls(settings["endpoint"], settings["namespace"], ros_python)

        override = os.environ.get(f"{boat.upper()}_ZENOH_ENDPOINT")
        if override:
            return cls(override, f"/{boat}", ros_python)
        if boat == "surveyor":
            endpoint = os.environ.get(ENDPOINT_ENV)
            if not endpoint:
                raise ValueError(f"Set {ENDPOINT_ENV} to the Surveyor companion's Zenoh endpoint")
            return cls(endpoint, os.environ.get(NAMESPACE_ENV, "/surveyor"), ros_python)

        from boats.bluerobotics.profile import load_profile

        profile = load_profile(boat)
        if not profile.zenoh_endpoint:
            raise ValueError(f"Set zenoh_endpoint in {profile.config_directory / 'vehicle.toml'} for {boat}")
        return cls(profile.zenoh_endpoint, profile.ros_namespace or f"/{boat}", ros_python)

    @contextmanager
    def command(self, argv, *, stdin=False):
        env = os.environ.copy()
        env["RMW_IMPLEMENTATION"] = "rmw_zenoh_cpp"
        with ExitStack() as stack:
            endpoint = self.endpoint
            if self.ros_python:
                project_root = str(Path(__file__).resolve().parents[2])
                env["PYTHONPATH"] = os.pathsep.join(
                    [project_root, *filter(None, [env.get("PYTHONPATH")])]
                )
                command = list(argv)
            else:
                docker = _docker()
                inspected = subprocess.run([docker, "image", "inspect", IMAGE],
                                           capture_output=True, text=True, timeout=15)
                if inspected.returncode:
                    raise RuntimeError(
                        f"ROS client image unavailable. Start Docker and run mission-control-ros build. "
                        f"{inspected.stderr.strip()}"
                    )
                command = [docker, "run", "--rm", "--pull", "never"]
                if stdin:
                    command.append("-i")
                if sys.platform.startswith("linux"):
                    command.extend(["--network", "host"])
                else:
                    probe = subprocess.run(
                        [*command, IMAGE, "/usr/bin/python3", "-c",
                         "import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 2).close()",
                         self.target[0], str(self.target[1])],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                    )
                    if probe.returncode:
                        try:
                            with socket.create_connection(self.target, timeout=3):
                                pass
                        except OSError as exc:
                            raise RuntimeError(f"Cannot reach Zenoh at {self.endpoint} from this computer") from exc
                        endpoint = stack.enter_context(_relay(self.target))
                command.extend(["-e", "RMW_IMPLEMENTATION", "-e", "ZENOH_CONFIG_OVERRIDE",
                                "-e", "ROS_DOMAIN_ID", IMAGE, *argv])
            env["ZENOH_CONFIG_OVERRIDE"] = 'mode="client";connect/endpoints=' + json.dumps([endpoint])
            yield command, env

    def sdk_transport(self):
        resources = ExitStack()
        try:
            interpreter = self.ros_python or "/usr/bin/python3"
            argv, env = resources.enter_context(self.command(
                [interpreter, "-m", "backend.ros.node", "sdk", "--namespace", self.namespace],
                stdin=True,
            ))
            return ProcessTransport(argv, env=env, timeout=20, on_close=resources.close)
        except BaseException:
            resources.close()
            raise

    def environment(self):
        env = {ENDPOINT_ENV: self.endpoint, NAMESPACE_ENV: self.namespace}
        if self.ros_python:
            env[PYTHON_ENV] = self.ros_python
        return env


def _build_image():
    relative = Path("deploy/ros/Dockerfile")
    for candidate in (Path.cwd(), Path(__file__).resolve().parents[2]):
        if (candidate / relative).is_file():
            return subprocess.call([_docker(), "build", "--target", "ros", "-t", IMAGE,
                                    "-f", str(candidate / relative), str(candidate)])
    raise RuntimeError("Run mission-control-ros build from the Mission Control checkout")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Open Mission Control over ROS 2 and Zenoh")
    parser.add_argument("--boat", choices=("bench", "heron", "blueboat", "surveyor"), default="bench",
                        help="Boat profile for the Zenoh connection (default: bench)")
    parser.add_argument("--ros-python", help="Python from a configured native ROS installation")
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser("run", help="Run a Python SDK script with this Zenoh connection")
    run.add_argument("script")
    run.add_argument("arguments", nargs=argparse.REMAINDER)
    ros2 = commands.add_parser("ros2", help="Run a ROS CLI command over Zenoh")
    ros2.add_argument("arguments", nargs=argparse.REMAINDER)
    commands.add_parser("build", help="Build the ROS client image for this computer")
    args = parser.parse_args(argv)

    try:
        if args.command == "build":
            return _build_image()
        client = ZenohClient.for_boat(args.boat, args.ros_python)
        if args.command == "run":
            from backend.launch import run_script

            boat = "heron" if args.boat == "bench" else args.boat
            return run_script(boat, [args.script, *args.arguments], ros=client.environment())
        if args.command is None:
            from backend.launch import launch_viewer, wait_for_viewer

            boat = "heron" if args.boat == "bench" else args.boat
            return wait_for_viewer(launch_viewer(["--boat", boat], ros=client.environment()))
        with client.command(["ros2", *args.arguments]) as (command, env):
            return subprocess.call(command, env=env)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
