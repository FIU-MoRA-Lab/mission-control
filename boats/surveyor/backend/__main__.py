"""Bounded, receive-only Surveyor telemetry check: python -m boats.surveyor.backend."""
import argparse
from contextlib import redirect_stdout
from dataclasses import asdict
import json
import math
import socket
import sys
import time

from .searobotics.network import SurveyorEndpoints, ensure_gcs_ip
from .searobotics.telemetry import decode_sentence
from .searobotics.transport import SurveyorTransport


def monitor_state(endpoints, duration, log_path=None):
    from .controller import ControllerRuntime, SurveyorController
    from .recording import SurveyorRecorder
    from .visualization import SurveyorVisualization

    recorder = SurveyorRecorder(log_path)
    recording = SurveyorVisualization(recorder)
    controller = SurveyorController(endpoints, recorder=recorder)
    received = False
    try:
        with ControllerRuntime(controller) as runtime:
            print(f"Surveyor event log: {recorder.output_path}", file=sys.stderr)
            print(f"Surveyor MCAP: {recording.mcap_path}", file=sys.stderr)
            print(f"Surveyor RRD: {recording.stream.path}", file=sys.stderr)
            deadline = time.monotonic() + duration
            while time.monotonic() < deadline:
                state = runtime.snapshot()
                received = received or bool(state["messages"])
                print(json.dumps(state, allow_nan=False), flush=True)
                time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    finally:
        recording.close()
    if recorder.error:
        print(recorder.error, file=sys.stderr)
        return 1
    if not received:
        print("No valid Surveyor telemetry received", file=sys.stderr)
    return 0 if received else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Receive Surveyor telemetry without sending control commands")
    parser.add_argument("--host", default=SurveyorEndpoints.host)
    parser.add_argument("--no-ip-setup", action="store_true", help="Use the existing host network configuration")
    parser.add_argument("--port", type=int, default=SurveyorEndpoints.port)
    parser.add_argument("--duration", type=float, default=10.0, help="Receive for this many seconds (default: 10)")
    parser.add_argument("--state", action="store_true", help="Monitor background controller state with reconnection and event logging")
    parser.add_argument("--log", help="Surveyor session JSONL path for --state; matching MCAP and RRD files are saved beside it")
    args = parser.parse_args(argv)
    if not math.isfinite(args.duration) or args.duration <= 0:
        parser.error("--duration must be finite and positive")
    try:
        endpoints = SurveyorEndpoints(host=args.host, port=args.port)
    except ValueError as exc:
        parser.error(str(exc))
    if args.log and not args.state:
        parser.error("--log requires --state")
    with redirect_stdout(sys.stderr):
        if not args.no_ip_setup and args.host == SurveyorEndpoints.host and not ensure_gcs_ip():
            return 1
    if args.state:
        try:
            return monitor_state(endpoints, args.duration, args.log)
        except (OSError, RuntimeError) as exc:
            print(f"Surveyor runtime failed: {exc}", file=sys.stderr)
            return 1
    count = 0
    try:
        with SurveyorTransport(endpoints, timeout=min(1.0, args.duration)) as transport:
            deadline = time.monotonic() + args.duration
            while time.monotonic() < deadline:
                try:
                    sentence = transport.receive()
                except socket.timeout:
                    continue
                try:
                    message = decode_sentence(sentence)
                except ValueError as exc:
                    print(f"Skipped invalid telemetry: {exc}", file=sys.stderr)
                    continue
                print(json.dumps(asdict(message), allow_nan=False), flush=True)
                count += 1
    except (OSError, EOFError, ValueError) as exc:
        print(f"Surveyor connection failed: {exc}", file=sys.stderr)
        return 1
    if not count:
        print("No valid Surveyor telemetry received", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
