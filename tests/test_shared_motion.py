"""Run one mission against the real SDK clients with simulated transport replies."""

from contextlib import redirect_stdout
from io import StringIO
import json
import runpy
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from backend import launch
from backend.sdk import Control, MissionControl, Waypoint


def mission():
    with MissionControl.connect(mode="live") as mc:
        with mc.record("survey") as run:
            points = mc.routes.get()
            with mc.control() as drive:
                drive.set(throttle=0.05, steering=0)
                results = [
                    drive.hold(0.01, throttle=0.1, steering=0),
                    drive.move(speed_mps=0.5, heading_deg=90, duration_s=0.05),
                    drive.go_to(points[0]),
                    drive.follow_waypoints(points),
                ]
                drive.stop()
            with mc.control(kind="thrusters") as drive:
                drive.set(left=0.1, right=0.1)
        return points, run.directory, [r["motion_status"] for r in results]


class SharedMotionTests(unittest.TestCase):
    def test_same_mission_for_every_boat_and_transport(self):
        for boat in ("heron", "blueboat", "surveyor"):
            for transport in ("direct", "ros"):
                with self.subTest(boat=boat, transport=transport):
                    self.check_mission(boat, transport)

    def check_mission(self, boat, transport):
        actions = []
        route = {"id": "route"}
        point = {"lat": 25.7, "lon": -80.3}

        def request(path, data=None):
            if path == "/sdk/state":
                return dict(boat=boat, api_version=1, recovery_point=point, mission=route,
                            sdk=dict(control=dict(id="owner", status="active", motion_id="m",
                                                  motion_status="completed")))
            action = data["operation"] if data["action"] == "sdk" else data["action"]
            actions.append(action)
            if action == "route_get":
                return {"waypoints": [point]}
            if action in ("route_upload", "mission_start"):
                route["status"] = "uploaded" if action == "route_upload" else "completed"
                return {"mission": route}
            return dict(id="owner", kind=data.get("kind"), lease_s=1, motion_id="m", status="completed",
                        batch_id="batch", directory="/data/run")

        def http(method, url, **kwargs):
            response = MagicMock()
            response.__enter__.return_value = response
            response.json.return_value = request(urlsplit(url).path, kwargs.get("json"))
            return response

        with tempfile.TemporaryDirectory() as folder:
            endpoint = Path(folder) / "state" / boat / ".mission-control" / "connection.json"
            endpoint.parent.mkdir(parents=True)
            endpoint.write_text(json.dumps(dict(boat=boat, api_version=1, token="test",
                                                url="http://127.0.0.1:1234")))
            profile = Path(folder) / "state" / "ros" / f"{boat}.json"
            profile.parent.mkdir()
            profile.write_text(json.dumps({"endpoint": "tcp/127.0.0.1:7447"}))
            example = Path(__file__).resolve().parents[1] / "docs" / "public" / "move.py"
            argv = ["mission-control", "--boat", boat, "--transport", transport, "run", str(example)]

            def run_in_process(command, *, env):
                self.assertEqual(command[1:], [str(example)])
                self.assertEqual(env["MISSION_CONTROL_BOAT"], boat)
                self.assertEqual(env["MISSION_CONTROL_TRANSPORT"], transport)
                with patch.dict(os.environ, env, clear=True):
                    with redirect_stdout(StringIO()) as output:
                        runpy.run_path(str(example), run_name="__main__")
                    self.assertEqual(output.getvalue().splitlines(), ["completed", f"Recording folder {Path('/data/run')}"])
                    self.assertIn("release", actions)
                    actions.clear()
                    self.assertEqual(mission(), ((Waypoint(**point),), Path("/data/run"), ["completed"] * 4))
                return 0

            with patch.object(sys, "argv", argv), \
                    patch("subprocess.call", side_effect=run_in_process) as execute, \
                    patch("backend.paths.data_directory", return_value=Path(folder)), \
                    patch("boats.surveyor.backend.sdk.discovery.endpoint_path", return_value=endpoint), \
                    patch("requests.Session.request", side_effect=http) as direct, \
                    patch("backend.ros.client.ZenohClient.sdk_transport") as ros:
                ros.return_value.request.side_effect = request
                self.assertEqual(launch.main(), 0)
                execute.assert_called_once()
                self.assertEqual(direct.called, transport == "direct")
                self.assertEqual(ros.called, transport == "ros")
                self.assertEqual(actions.count("release"), 2)
                self.assertEqual(actions.count("recording_session"), 2 if transport == "ros" else 0)
                if boat == "surveyor":
                    self.assertEqual(actions.count("route_upload"), 2)
                    self.assertIn("speed", actions)
                else:
                    self.assertEqual(actions.count("go_to"), 2)
                    self.assertIn("move", actions)

    def test_invalid_input_never_reaches_controller(self):
        native = MagicMock()
        control = Control(native, "axes")
        for args in (dict(left=0, right=0), dict(throttle=1), dict(throttle=2, steering=0)):
            with self.assertRaises(ValueError):
                control.set(**args)
        native.set.assert_not_called()
