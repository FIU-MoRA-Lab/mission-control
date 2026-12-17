"""Read the Pi's actual CPU thermal sensor and uptime; no simulated measurements."""
import argparse
import json
import math
from pathlib import Path
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rate", type=float, default=.2)
    args = parser.parse_args()
    if not math.isfinite(args.rate) or args.rate <= 0:
        parser.error("rate must be finite and positive")
    temperature = Path("/sys/class/thermal/thermal_zone0/temp")
    uptime = Path("/proc/uptime")
    deadline = time.monotonic()
    while True:
        reading = dict(cpu_temperature_c=float(temperature.read_text()) / 1000,
                       uptime_s=float(uptime.read_text().split()[0]))
        print(json.dumps(dict(data=reading, timestamp_ns=time.monotonic_ns(), clock="sensor_boot")), flush=True)
        deadline += 1 / args.rate
        time.sleep(max(0, deadline - time.monotonic()))


if __name__ == "__main__":
    main()
