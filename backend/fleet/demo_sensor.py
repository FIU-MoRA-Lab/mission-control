"""Explicitly synthetic, configurable-rate smoke-test producer. No hardware IO."""
import argparse
import json
import math
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rate", type=float, default=2)
    parser.add_argument("--count", type=int, default=0, help="0 runs until stopped")
    args = parser.parse_args()
    if not math.isfinite(args.rate) or args.rate <= 0 or args.count < 0:
        parser.error("rate must be finite and positive; count must be nonnegative")
    index, deadline = 0, time.monotonic()
    while args.count == 0 or index < args.count:
        print(json.dumps(dict(data=dict(synthetic=True, index=index, value=math.sin(index / 10)),
                              timestamp_ns=time.time_ns(), clock="sensor_unix")), flush=True)
        index += 1
        deadline += 1 / args.rate
        time.sleep(max(0, deadline - time.monotonic()))


if __name__ == "__main__":
    main()
