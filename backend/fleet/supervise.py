"""Keep a local node and optional SSH tunnel together under launchd/systemd.

No passwords are accepted here. Provision a dedicated SSH key and known-hosts
file separately. A failed tunnel restarts both children through the OS manager.
"""
import argparse
import json
from pathlib import Path
import signal
import subprocess
import sys
import threading


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--deployment", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.deployment).read_text())
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    children = []
    try:
        tunnel = config.get("ssh_argv")
        if tunnel:
            if not isinstance(tunnel, list) or not tunnel or any(not isinstance(arg, str) for arg in tunnel):
                raise ValueError("ssh_argv must be an argv list")
            children.append(subprocess.Popen(tunnel, stdin=subprocess.DEVNULL))
            if stop.wait(1) or children[0].poll() is not None:
                raise RuntimeError("SSH tunnel did not start")
        children.append(subprocess.Popen([sys.executable, "-m", "backend.fleet", "--config", config["node_config"], "run"],
                                         stdin=subprocess.DEVNULL))
        while not stop.wait(.5):
            if any(child.poll() is not None for child in children):
                raise RuntimeError("Fleet child stopped; supervisor exiting for restart")
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    main()
