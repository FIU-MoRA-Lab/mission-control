"""Platform selection and relay ownership for the host ROS client."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from backend.ros.client import NAMESPACE_ENV, PYTHON_ENV, ZenohClient, main


class RosClientTests(unittest.TestCase):
    endpoint = "tcp/192.168.2.2:17447"

    def setUp(self):
        environment = patch.dict("os.environ", {PYTHON_ENV: "", NAMESPACE_ENV: "/bench"})
        environment.start()
        self.addCleanup(environment.stop)

    def test_bench_profile_resolves_endpoint_and_namespace(self):
        with patch.dict("os.environ", {"MISSION_CONTROL_ZENOH_ENDPOINT": "tcp/127.0.0.1:7447",
                                      NAMESPACE_ENV: "/something_else"}):
            client = ZenohClient.for_boat("bench")
            self.assertEqual(client.endpoint, self.endpoint)
            self.assertEqual(client.namespace, "/bench")

    def test_plain_launch_opens_the_native_viewer(self):
        with patch("backend.launch.launch_viewer") as launch, \
             patch("backend.launch.wait_for_viewer", return_value=0):
            self.assertEqual(main(["--boat", "bench", "--ros-python", "/opt/ros/bin/python"]), 0)
        launch.assert_called_once_with(["--boat", "heron"], ros={
            "MISSION_CONTROL_ZENOH_ENDPOINT": self.endpoint,
            "MISSION_CONTROL_ROS_NAMESPACE": "/bench",
            "MISSION_CONTROL_ROS_PYTHON": "/opt/ros/bin/python",
        })

    def test_physical_profile_requires_its_own_ros_endpoint(self):
        profile = Mock(zenoh_endpoint=None, config_directory=Path("settings/heron"))
        with patch("boats.bluerobotics.profile.load_profile", return_value=profile):
            with self.assertRaisesRegex(ValueError, "Set zenoh_endpoint"):
                ZenohClient.for_boat("heron")

    def test_linux_uses_host_network(self):
        client = ZenohClient(self.endpoint)
        with patch("backend.ros.client.sys.platform", "linux"), \
             patch("backend.ros.client._docker", return_value="docker"), \
             patch("backend.ros.client.subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run:
            with client.command(["ros2", "topic", "list"]) as (argv, env):
                self.assertIn("--network", argv)
                self.assertIn("host", argv)
                self.assertIn(self.endpoint, env["ZENOH_CONFIG_OVERRIDE"])
            self.assertEqual(run.call_count, 1)

    def test_windows_uses_direct_connection_when_reachable(self):
        client = ZenohClient(self.endpoint)
        with patch("backend.ros.client.sys.platform", "win32"), \
             patch("backend.ros.client._docker", return_value="docker.exe"), \
             patch("backend.ros.client.subprocess.run", return_value=subprocess.CompletedProcess([], 0)), \
             patch("backend.ros.client._relay") as relay:
            with client.command(["ros2", "topic", "list"]) as (argv, env):
                self.assertEqual(argv[0], "docker.exe")
                self.assertNotIn("--network", argv)
                self.assertIn(self.endpoint, env["ZENOH_CONFIG_OVERRIDE"])
            relay.assert_not_called()

    def test_sdk_owns_relay_after_container_probe_fails(self):
        client = ZenohClient(self.endpoint, "/boat_a")
        lifecycle = []

        @contextmanager
        def relay(target):
            self.assertEqual(target, ("192.168.2.2", 17447))
            lifecycle.append("open")
            try:
                yield "tcp/host.docker.internal:17448"
            finally:
                lifecycle.append("close")

        def make_transport(argv, *, env, timeout, on_close):
            self.assertIn("-i", argv)
            self.assertEqual(argv[-2:], ["--namespace", "/boat_a"])
            self.assertEqual(env["ZENOH_CONFIG_OVERRIDE"], 'mode="client";connect/endpoints='
                             + json.dumps(["tcp/host.docker.internal:17448"]))
            return Mock(close=on_close)

        with patch("backend.ros.client.sys.platform", "darwin"), \
             patch("backend.ros.client._docker", return_value="docker"), \
             patch("backend.ros.client.subprocess.run",
                   side_effect=[subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], 1)]), \
             patch("backend.ros.client.socket.create_connection"), \
             patch("backend.ros.client._relay", side_effect=relay), \
             patch("backend.ros.client.ProcessTransport", side_effect=make_transport):
            transport = client.sdk_transport()
            self.assertEqual(lifecycle, ["open"])
            transport.close()
            self.assertEqual(lifecycle, ["open", "close"])

    def test_native_client_sets_zenoh_without_docker(self):
        client = ZenohClient(self.endpoint, ros_python="/opt/ros/bin/python")
        with patch("backend.ros.client._docker") as docker:
            with client.command(["ros2", "topic", "list"]) as (argv, env):
                self.assertEqual(argv, ["ros2", "topic", "list"])
                self.assertEqual(env["RMW_IMPLEMENTATION"], "rmw_zenoh_cpp")
                self.assertIn(self.endpoint, env["ZENOH_CONFIG_OVERRIDE"])
            docker.assert_not_called()


class SharedSdkTests(unittest.TestCase):
    def test_each_profile_records_onboard_and_finalizes_on_script_failure(self):
        from backend.sdk import MissionControl

        for boat in ("heron", "blueboat", "surveyor"):
            with self.subTest(boat=boat):
                transport = Mock()
                transport.request.side_effect = [
                    {"boat": boat, "api_version": 1, "demo": False},
                    {"directory": "/data/bags/session"},
                    {"status": "saved"},
                ]
                with patch.object(ZenohClient, "sdk_transport", return_value=transport):
                    with MissionControl.connect(boat=boat, mode="live", ros_endpoint="tcp/127.0.0.1:7447") as mc:
                        with self.assertRaisesRegex(RuntimeError, "script failure"):
                            with mc.record("observation") as run:
                                self.assertEqual(run.directory, Path("/data/bags/session"))
                                raise RuntimeError("script failure")
                calls = transport.request.call_args_list
                self.assertEqual(calls[1].args[1], dict(action="recording_session", id=run.id,
                                                       name="observation", operation="begin"))
                self.assertEqual(calls[2].args[1], dict(action="recording_session", id=run.id,
                                                       operation="finish"))
                transport.close.assert_called_once()

    def test_wrong_profile_rejected_before_any_commands(self):
        from backend.sdk import MissionControl

        transport = Mock()
        transport.request.return_value = {"boat": "blueboat", "demo": False}
        with patch.object(ZenohClient, "sdk_transport", return_value=transport):
            with self.assertRaisesRegex(ValueError, "Expected heron"):
                MissionControl.connect(boat="heron", mode="live", ros_endpoint="tcp/127.0.0.1:7447")
        transport.request.assert_called_once_with("/sdk/state")
        transport.close.assert_called_once()
