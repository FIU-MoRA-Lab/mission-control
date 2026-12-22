"""Run both Zenoh networks and ROS workers in a single BlueBoat container."""
import os
import signal
import subprocess
import sys
import time

router = ["ros2", "run", "rmw_zenoh_cpp", "rmw_zenohd"]
services = {
    "router": (router, os.environ.get("ZENOH_CONFIG_OVERRIDE", "connect/endpoints=[]")),
    "onboard-router": (router, 'listen/endpoints=["tcp/127.0.0.1:7448"]'),
    "motion": ([sys.executable, "-m", "backend.ros.node", "motion"], None),
    "recorder": ([sys.executable, "-m", "backend.ros.bag"], None),
}


def main():
    stopping = False
    children = {}
    retry = {}

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while not stopping:
            for name, (cmd, override) in services.items():
                child = children.get(name)
                if child:
                    if child.poll() is None:
                        continue
                    print(name, "exited", child.returncode, flush=True)
                    # Clean up descendants, including any ROS CLI subprocess.
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    del children[name]
                    retry[name] = time.monotonic() + 2
                if stopping or time.monotonic() < retry.get(name, 0):
                    continue
                env = os.environ.copy()
                env.pop("ZENOH_CONFIG_OVERRIDE", None)
                if override:
                    env["ZENOH_CONFIG_OVERRIDE"] = override
                children[name] = subprocess.Popen(cmd, env=env, start_new_session=True)
                print(name, "started", children[name].pid, flush=True)
            time.sleep(0.25)
    finally:
        for group in (("recorder", "motion"), ("onboard-router", "router")):
            active = [children[k] for k in group if k in children]
            for child in active:
                try:
                    if child is children.get("motion"):
                        # The node closes its worker pipe, flushing the current MCAP.
                        child.terminate()
                    else:
                        os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            deadline = time.monotonic() + (20 if "recorder" in group else 5)
            for child in active:
                try:
                    child.wait(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()


if __name__ == "__main__":
    main()
