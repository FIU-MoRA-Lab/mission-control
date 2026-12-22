"""Mission Control: a native Rerun application with a Python vehicle backend."""
from backend.paths import ROOT, FRONTEND
import argparse
import ast
from pathlib import Path
import os
import subprocess
import sys


def launch_viewer(args=(), *, attach=None, ros=None):
    env = os.environ.copy()
    env['MISSION_CONTROL_PYTHON'] = sys.executable
    env['MISSION_CONTROL_ROOT'] = str(ROOT)
    if ros is not None:
        env.update(ros)
        env['MISSION_CONTROL_TRANSPORT'] = 'ros'
    else:
        env.pop('MISSION_CONTROL_TRANSPORT', None)
    if attach is not None:
        env['MISSION_CONTROL_ATTACH'] = str(attach)
    else:
        env.pop('MISSION_CONTROL_ATTACH', None)
    binary = FRONTEND / 'target/release/mission-control-viewer'
    sources = [*FRONTEND.rglob('*.rs'), *(ROOT / 'boats').rglob('*.rs'), FRONTEND / 'Cargo.toml']
    fresh = binary.exists() and all(path.stat().st_mtime <= binary.stat().st_mtime for path in sources if 'target' not in path.parts)
    command = [str(binary)] if fresh and env.get("MISSION_CONTROL_CUSTOM_MAP") != "1" else [
        'cargo', 'run', '--release', '--manifest-path', str(FRONTEND / 'Cargo.toml'), '--']
    return subprocess.Popen([*command, *args], env=env, cwd=ROOT, start_new_session=os.name != "nt")


def wait_for_viewer(process):
    try:
        raise SystemExit(process.wait())
    except KeyboardInterrupt:
        print('Use the Mission Control window to quit.', file=sys.stderr)
        raise SystemExit(process.wait())


def main():
    selector = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    selector.add_argument('--transport', choices=('direct', 'ros'), default='direct')
    mode, args = selector.parse_known_args()
    if (args[:1] == ["deploy"] or (args[:1] == ["--boat"] and args[2:3] == ["deploy"])
            or (args[1:2] == ["deploy"] and args[0].startswith("--boat="))):
        from backend.ros.deploy import main as deploy

        return deploy(args)
    if mode.transport == 'ros':
        from backend.ros.client import main as launch_ros

        return launch_ros(args)
    return launch_direct(args)


def run_script(boat, args, ros=None):
    """Run a normal Python file with the selected connection in its environment."""
    env = os.environ.copy()
    for key in ("MISSION_CONTROL_ZENOH_ENDPOINT", "MISSION_CONTROL_ROS_NAMESPACE",
                "MISSION_CONTROL_ENDPOINT_FILE", "SURVEYOR_ENDPOINT_FILE"):
        env.pop(key, None)
    env["MISSION_CONTROL_BOAT"] = boat
    env["MISSION_CONTROL_TRANSPORT"] = "ros" if ros else "direct"
    if ros:
        env.update(ros)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(ROOT), env.get("PYTHONPATH"))))
    return subprocess.call([sys.executable, *args], env=env)


def standalone_script(args):
    """Keep the existing run(mc) and EXPERIMENTS batch entry points."""
    if len(args) < 2 or args[0] != "run" or not Path(args[1]).is_file():
        return False
    module = ast.parse(Path(args[1]).read_bytes(), filename=args[1])
    for statement in module.body:
        if isinstance(statement, ast.FunctionDef) and statement.name == "run" and statement.args.args:
            return False
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "EXPERIMENTS" for target in statement.targets
        ):
            return False
    return True


def launch_direct(args):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--boat', choices=('heron', 'blueboat', 'surveyor'), default='heron')
    parser.add_argument('--fleet-config', help='DTN7 node config; defaults to the installed boats fleet')
    parser.add_argument('--no-fleet', action='store_true', help='Disable the SQLite/DTN7 recorder for this launch')
    parser.add_argument('--agent', help='Unique recorder/agent name; defaults to the selected boat')
    if "run" in args:
        index = args.index("run")
        selection, rest = parser.parse_known_args(args[:index])
        script_args = args[index:]
        if not rest and standalone_script(script_args):
            return run_script(selection.boat, script_args[1:])
    selection, args = parser.parse_known_args(args)
    keys = ('MISSION_CONTROL_VEHICLE_PROFILE', 'MISSION_CONTROL_FLEET_CONFIG',
            'MISSION_CONTROL_AGENT_ID', 'MISSION_CONTROL_FLEET_DISABLED')
    previous = {key: os.environ.get(key) for key in keys}
    try:
        os.environ['MISSION_CONTROL_VEHICLE_PROFILE'] = ('blueboat' if selection.boat == 'blueboat' else 'heron')
        from backend.fleet.recording import configure_app
        os.environ['MISSION_CONTROL_AGENT_ID'] = selection.agent or selection.boat
        configure_app(selection.agent or selection.boat, config=selection.fleet_config, disabled=selection.no_fleet)
        return launch_selected(parser, selection, args)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value



def launch_selected(parser, selection, args):
    offline_demo = selection.boat in ('heron', 'blueboat') and '--demo' in args and args[:1] != ['run']
    if not offline_demo and not any(flag in args for flag in ('--help', '-h', '--list')):
        if selection.boat == 'surveyor':
            from boats.surveyor.backend.searobotics.network import ensure_gcs_ip
        else:
            from boats.bluerobotics.backend.mavlink.network import ensure_gcs_ip
        if not ensure_gcs_ip():
            print(f'{selection.boat.title()} network setup failed; Mission Control was not started.', file=sys.stderr)
            raise SystemExit(1)
    if args[:1] == ['run']:
        if selection.boat == 'surveyor':
            parser.error('Use run with a standalone Surveyor Python script.')
        from boats.bluerobotics.backend.batch import main as run_batch
        raise SystemExit(run_batch(args[1:]))
    if selection.boat != 'heron':
        args = ['--boat', selection.boat, *args]
    return wait_for_viewer(launch_viewer(args))
