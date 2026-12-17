"""Standalone Surveyor API backend; read-only unless --allow-commands is set."""
import argparse
from contextlib import redirect_stdout
import json
import secrets
import signal
import sys
import threading
import os
from pathlib import Path

from backend.bridge.http_server import make_server
from ..controller import SurveyorController
from ..recording import SurveyorRecorder
from ..sdk.discovery import publish_endpoint
from ..searobotics.network import SurveyorEndpoints, ensure_gcs_ip
from ..sensor_service import SensorService
from .runtime import SurveyorBackend


def main(argv=None):
    parser = argparse.ArgumentParser(description="Surveyor authenticated local API backend")
    parser.add_argument("--host", default=SurveyorEndpoints.host)
    parser.add_argument("--no-ip-setup", action="store_true", help="Use the existing host network configuration")
    parser.add_argument("--port", type=int, default=SurveyorEndpoints.port)
    parser.add_argument("--allow-commands", action="store_true", help="Explicitly enable vehicle control through the API")
    parser.add_argument("--log", help="New JSONL session output path")
    parser.add_argument("--managed", action="store_true", help="Exit when the parent closes stdin")
    parser.add_argument("--workspace", action="store_true", help="Serve the native map/control/recording workspace")
    parser.add_argument("--rerun-url", help="Native loopback Rerun receiver")
    parser.add_argument("--fiu-root", type=Path, help="Bundled FIU basemap directory")
    parser.add_argument("--no-inputs", action="store_true", help="Disable local joystick input")
    parser.add_argument("--sensors", nargs="*", choices=("camera", "lidar", "exo2"), default=["camera", "lidar", "exo2"],
                        help="Optional sensor workers; pass --sensors alone to disable all")
    parser.add_argument("--camera-url", default=SurveyorEndpoints.camera_url)
    parser.add_argument("--lidar-url", default=SurveyorEndpoints.lidar_url)
    parser.add_argument("--exo2-url", default=SurveyorEndpoints.exo2_url)
    parser.add_argument('--fleet-config', type=Path)
    parser.add_argument('--no-fleet', action='store_true')
    parser.add_argument('--agent')
    args = parser.parse_args(argv)
    from backend.fleet.recording import configure_app
    configure_app(args.agent or 'surveyor', config=args.fleet_config, disabled=args.no_fleet)
    if args.agent:
        os.environ['MISSION_CONTROL_AGENT_ID'] = args.agent
    try:
        endpoints = SurveyorEndpoints(host=args.host, port=args.port, camera_url=args.camera_url,
                                     lidar_url=args.lidar_url, exo2_url=args.exo2_url)
    except ValueError as exc:
        parser.error(str(exc))
    # Keep stdout reserved for the API discovery packet.
    with redirect_stdout(sys.stderr):
        if not args.no_ip_setup and args.host == SurveyorEndpoints.host and not ensure_gcs_ip():
            return 1
    recorder = SurveyorRecorder(args.log)
    sensors = SensorService(endpoints, enabled=args.sensors, recorder=recorder)
    controller = SurveyorController(endpoints, allow_commands=args.allow_commands, recorder=recorder)
    if args.workspace:
        from urllib.parse import urlparse
        parsed=urlparse(args.rerun_url or "")
        if parsed.scheme!="rerun+http" or parsed.hostname!="127.0.0.1" or not parsed.port:
            parser.error("--workspace requires a loopback --rerun-url")
        from backend.paths import ASSETS
        from backend.mapping.tiles import RasterTiles
        from platformdirs import user_cache_path
        from .workspace import SurveyorWorkspace
        tiles=RasterTiles(args.fiu_root or ASSETS/"fiu-basemap",Path(os.environ.get("MISSION_CONTROL_CACHE_DIR",user_cache_path("mission-control"))))
        backend=SurveyorWorkspace(controller,sensors,tiles,args.rerun_url,inputs=not args.no_inputs)
    else:
        backend = SurveyorBackend(controller, sensors=sensors)
    token = secrets.token_urlsafe(32)
    server = make_server(backend, token)
    serving = threading.Event()
    stopping = threading.Event()
    display_stop = threading.Event()

    def shutdown(*_):
        if stopping.is_set():
            return
        stopping.set()
        # shutdown() must run outside serve_forever's thread, including when
        # stdin was already closed before the server entered its loop.
        def stop_server():
            serving.wait()
            server.shutdown()
        threading.Thread(target=stop_server, name="surveyor-shutdown", daemon=True).start()

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, shutdown)
    try:
        backend.start()
        with publish_endpoint(server.server_port, token):
            print(json.dumps(dict(boat="surveyor", api_version=1, port=server.server_port,
                                  url=f"http://127.0.0.1:{server.server_port}", token=token,
                                  commands_enabled=args.allow_commands, log=str(recorder.output_path),
                                  mcap=str(backend.recording.mcap_path) if backend.recording else None,
                                  rrd=str(backend.recording.stream.path) if backend.recording else None,
                                  basemap=backend.basemap if args.workspace else None, demo=False)), flush=True)
            if args.workspace:
                # Same independent, lossy latest-value display feed as Heron.
                # A busy HTTP command or replay cannot queue stale stick positions.
                os.set_blocking(sys.stdout.fileno(), False)
                def joystick_display():
                    while not display_stop.wait(1/120):
                        try:
                            packet=(json.dumps(dict(event="joystick",data=backend.joystick_state()))+"\n").encode()
                            os.write(sys.stdout.fileno(),packet)
                        except BlockingIOError: continue
                        except (BrokenPipeError,OSError): return
                threading.Thread(target=joystick_display,name="surveyor-joystick-display",daemon=True).start()
            if args.managed:
                def watch_parent():
                    sys.stdin.buffer.read()
                    shutdown()
                threading.Thread(target=watch_parent, name="surveyor-parent", daemon=True).start()
            serving.set()
            server.serve_forever(poll_interval=0.1)
    finally:
        display_stop.set()
        server.server_close()
        backend.close()
    if recorder.error:
        print(recorder.error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
