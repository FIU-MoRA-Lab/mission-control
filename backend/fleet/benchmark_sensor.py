"""Finite JSONL sensor adapter for end-to-end rate tests; all data is synthetic."""
import argparse
import json
import math
from pathlib import Path
import resource
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rate", type=float, required=True)
    parser.add_argument("--duration", type=float, default=15)
    parser.add_argument("--max-samples", type=int, default=100000)
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()
    if not math.isfinite(args.rate) or args.rate < 0 or not 0 < args.duration <= 60 or args.max_samples < 1:
        parser.error("Choose a finite rate >= 0 and duration up to 60 seconds")
    started, count = time.monotonic(), 0
    while time.monotonic() - started < args.duration and count < args.max_samples:
        data = dict(synthetic=True, index=count, channels=[(count % 1000) / (n + 1) for n in range(8)])
        print(json.dumps(dict(data=data, timestamp_ns=time.monotonic_ns(), clock="sensor_boot")), flush=True)
        count += 1
        if args.rate:
            time.sleep(max(0, started + count / args.rate - time.monotonic()))
    elapsed = time.monotonic() - started
    path = Path(args.summary)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(samples=count, elapsed_seconds=elapsed, emitted_hz=count / elapsed,
                                   requested_hz=args.rate or "unpaced", producer_cpu_seconds=resource.getrusage(resource.RUSAGE_SELF).ru_utime)))


if __name__ == "__main__":
    main()
