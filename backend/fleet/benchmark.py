"""Bounded durable-ingestion benchmark; synthetic values are explicitly tagged.

Run on a node with --config <node.json> --rate 100 --duration 15. A rate of 0
means unpaced. This writes a distinct benchmark stream and never controls a boat.
"""
import argparse
import json
import math
from pathlib import Path
import resource
import time
import uuid

from .__main__ import load_config, open_store


def main():
    parser = argparse.ArgumentParser(description="Measure durable sample ingestion, independent of sensor hardware refresh")
    parser.add_argument("--config", required=True)
    parser.add_argument("--rate", type=float, required=True, help="Requested samples/sec; 0 is unpaced")
    parser.add_argument("--duration", type=float, default=15)
    parser.add_argument("--stream", default=None)
    parser.add_argument("--sensor", choices=["synthetic", "health"], default="synthetic")
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--max-samples", type=int, default=100000)
    args = parser.parse_args()
    if not math.isfinite(args.rate) or args.rate < 0 or not 0 < args.duration <= 60 or not 1 <= args.batch_size <= 128 or args.max_samples <= 0:
        parser.error("rate must be finite and nonnegative; duration must be 0–60 seconds")
    config = load_config(args.config)
    store = open_store(config)
    stream = args.stream or "/bench/" + uuid.uuid4().hex
    started = time.monotonic()
    cpu = resource.getrusage(resource.RUSAGE_SELF)
    count, max_commit = 0, 0.0
    pending, last_flush = [], started
    def flush():
        nonlocal count, max_commit, last_flush
        if pending:
            before = time.monotonic()
            store.append_many(stream, pending, destination=config.get("destination", "gcs"))
            max_commit = max(max_commit, time.monotonic() - before)
            count += len(pending)
            pending.clear()
            last_flush = time.monotonic()
    try:
        while time.monotonic() - started < args.duration and count + len(pending) < args.max_samples:
            index = count + len(pending)
            if args.sensor == "health":
                data = dict(cpu_temperature_c=float(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000,
                            uptime_s=float(Path("/proc/uptime").read_text().split()[0]), index=index)
            else:
                data = dict(synthetic=True, index=index, channels=[(index % 1000) / (i + 1) for i in range(8)])
            sample = dict(data=data, timestamp_ns=time.monotonic_ns(), clock="sensor_boot",
                          receive_timestamp_ns=time.time_ns(), metadata=dict(benchmark=True, sensor=args.sensor))
            pending.append(sample)
            if len(pending) >= args.batch_size or time.monotonic() - last_flush >= .01:
                flush()
            if args.rate:
                remaining = started + (count + len(pending)) / args.rate - time.monotonic()
                if remaining > 0:
                    time.sleep(remaining)
        flush()
        elapsed = time.monotonic() - started
        after = resource.getrusage(resource.RUSAGE_SELF)
        print(json.dumps(dict(stream=stream, sensor=args.sensor, batch_size=args.batch_size,
                              requested_hz=args.rate or "unpaced", samples=count,
                              elapsed_seconds=elapsed, acquired_hz=count / elapsed, max_commit_ms=max_commit * 1000,
                              producer_cpu_seconds=after.ru_utime + after.ru_stime - cpu.ru_utime - cpu.ru_stime,
                              max_rss_kib=after.ru_maxrss)), flush=True)
    finally:
        store.close()


if __name__ == "__main__":
    main()
