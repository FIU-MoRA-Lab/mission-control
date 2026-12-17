"""Surveyor ownership and real loopback HTTP/SDK boundary checks."""
import json
import os
from pathlib import Path
import queue
import selectors
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import requests

from backend.bridge.discovery import publish_connection
from backend.bridge.http_server import make_server
from boats.surveyor.backend.bridge.runtime import SurveyorBackend
from boats.surveyor.backend.controller import SurveyorController
from boats.surveyor.backend.sdk import MissionControl, SurveyorAPIError
from boats.surveyor.backend.sdk.discovery import endpoint_path, publish_endpoint
from test_surveyor_controller import ScriptedTransport, STATUS


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.transport = ScriptedTransport()
        self.controller = SurveyorController(transport=self.transport, allow_commands=True, clock=lambda: self.now)
        self.backend = SurveyorBackend(self.controller, record=False, clock=lambda: self.now)
        self.controller.connect()
        self.controller.accept_sentence(STATUS)
        self.addCleanup(self.backend.close)

    def acquire(self):
        return self.backend.command("acquire", {"label": "test"})["id"]

    def test_exclusive_ownership_and_private_capability(self):
        identifier = self.acquire()
        self.assertNotIn(identifier, json.dumps(self.backend.state()))
        with self.assertRaises(RuntimeError):
            self.acquire()
        for action in ("thruster", "renew", "release"):
            with self.subTest(action=action), self.assertRaises(RuntimeError):
                self.backend.command(action, {"id": "another-client", "thrust": 10, "thrust_diff": 0})
        self.assertEqual(self.transport.sent, [])

    def test_power_requires_ownership_except_global_thruster_disable(self):
        identifier = self.acquire()
        with self.assertRaises(RuntimeError):
            self.backend.command("power", dict(id="wrong", device="camera", enabled=False))
        self.backend.command("power", dict(id=identifier, device="camera", enabled=True))
        self.assertEqual(self.transport.sent, ["PSEAC,,,,,CAMERA_ON"])
        self.backend.command("thruster", dict(id=identifier, thrust=10, thrust_diff=0))
        self.backend.command("power", dict(device="thrusters", enabled=False))
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,THR_OFF")
        self.assertIsNone(self.backend.state()["control"])
        self.assertFalse(self.backend.state()["stop_latched"])
        with self.assertRaises(RuntimeError):
            self.backend.command("power", dict(id=identifier, device="thrusters", enabled=True))

    def test_malformed_power_request_cannot_revoke_owner(self):
        identifier = self.acquire()
        for enabled in [0, "false", None]:
            with self.subTest(enabled=enabled), self.assertRaises(ValueError):
                self.backend.command("power", dict(device="thrusters", enabled=enabled))
        self.assertEqual(self.backend._owner["id"], identifier)
        self.assertEqual(self.transport.sent, [])

    def test_disable_is_not_blocked_by_expired_owner_cleanup(self):
        self.acquire()
        self.now += 4
        with patch.object(self.backend, "_expire_owner", side_effect=RuntimeError("cleanup failed")):
            self.backend.command("power", dict(device="thrusters", enabled=False))
        self.assertEqual(self.transport.sent, ["PSEAC,L,0,0,0,THR_OFF"])
        self.assertIsNone(self.backend.state()["control"])

    def test_observation_does_not_renew_and_watchdog_revokes_motion(self):
        identifier = self.acquire()
        self.backend.command("thruster", dict(id=identifier, thrust=10, thrust_diff=0))
        self.now += 0.5
        self.backend.state()
        self.backend.state(refresh_ui=True)
        self.now += 0.3
        self.backend._expire_owner()
        self.assertIsNone(self.backend.state()["control"])
        self.assertTrue(self.backend.state()["stop_latched"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")
        with self.assertRaises(RuntimeError):
            self.backend.command("renew", {"id": identifier})

    def test_recorder_failure_does_not_block_acquisition_or_revoke_active_control(self):
        self.controller.recorder = Mock(error="disk full")
        self.controller.recorder.record.side_effect = OSError("disk full")
        identifier = self.acquire()
        self.backend.command("thruster", dict(id=identifier, thrust=10, thrust_diff=0))
        self.now += .2
        self.backend.command("renew", {"id": identifier})
        self.backend._tick()
        self.assertEqual(self.backend._owner["id"], identifier)
        self.assertFalse(self.backend.state()["stop_latched"])
        self.assertIn("disk full", self.backend.state()["recording_error"])
        self.backend.command("thruster", dict(id=identifier, thrust=20, thrust_diff=5))
        self.assertEqual(self.transport.sent, ["PSEAC,T,0,10,0,", "PSEAC,T,0,20,5,"])
        self.now += .8
        self.backend._tick()
        self.assertIsNone(self.backend._owner)
        self.assertTrue(self.backend.state()["stop_latched"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_release_is_idempotent_and_old_scope_cannot_stop_new_owner(self):
        old = self.acquire()
        self.backend.command("thruster", dict(id=old, thrust=10, thrust_diff=0))
        self.backend.command("release", {"id": old})
        new = self.acquire()
        self.backend.command("thruster", dict(id=new, thrust=20, thrust_diff=0))
        sent = list(self.transport.sent)
        self.assertTrue(self.backend.command("release", {"id": old})["already_released"])
        self.assertEqual(self.transport.sent, sent)
        with self.assertRaises(RuntimeError):
            self.backend.command("thruster", dict(id=old, thrust=30, thrust_diff=0))

    def test_global_stop_revokes_and_reset_does_not_restore_owner(self):
        identifier = self.acquire()
        self.backend.command("thruster", dict(id=identifier, thrust=10, thrust_diff=0))
        self.backend.command("stop", {})
        self.assertIsNone(self.backend.state()["control"])
        with self.assertRaises(RuntimeError):
            self.acquire()
        with self.assertRaises(RuntimeError):
            self.backend.command("reset_stop", {})
        self.controller.accept_sentence(STATUS)
        self.backend.command("reset_stop", {})
        self.assertIsNone(self.backend.state()["control"])
        self.assertNotEqual(identifier, self.acquire())

    def test_idle_scope_expires_without_vehicle_side_effects(self):
        self.acquire()
        self.now += 0.8
        self.backend._expire_owner()
        self.assertIsNone(self.backend.state()["control"])
        self.assertEqual(self.transport.sent, [])
        self.assertFalse(self.backend.state()["stop_latched"])
        self.acquire()

    def test_heartbeat_renews_owner_and_motion_without_sending(self):
        identifier = self.acquire()
        self.backend.command("thruster", dict(id=identifier, thrust=10, thrust_diff=0))
        self.now += 0.5
        self.backend.command("renew", {"id": identifier})
        self.now += 0.5
        self.backend._expire_owner()
        self.controller.expire_controls()
        self.assertIsNotNone(self.backend.state()["control"])
        self.assertEqual(len(self.transport.sent), 1)

    def test_read_only_backend_rejects_acquisition(self):
        self.controller.allow_commands = False
        with self.assertRaises(RuntimeError):
            self.acquire()
        self.assertEqual(self.transport.sent, [])

    def test_shutdown_revokes_stops_and_rejects_new_commands(self):
        identifier = self.acquire()
        self.backend.command("thruster", dict(id=identifier, thrust=10, thrust_diff=0))
        self.assertTrue(self.backend.request_shutdown())
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")
        with self.assertRaises(RuntimeError):
            self.acquire()

    def test_acquisition_race_has_only_one_winner(self):
        barrier = threading.Barrier(2)
        results = queue.Queue()
        def acquire():
            barrier.wait()
            try:
                results.put(self.acquire())
            except RuntimeError:
                results.put(None)
        threads = [threading.Thread(target=acquire) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=1)
            self.assertFalse(thread.is_alive())
        self.assertEqual(sum(results.get() is not None for _ in threads), 1)

    def test_capability_is_not_written_into_event_log(self):
        self.controller.recorder = Mock(error=None)
        identifier = self.acquire()
        self.backend.command("thruster", dict(id=identifier, thrust=10, thrust_diff=0))
        self.backend.command("release", {"id": identifier})
        self.assertNotIn(identifier, repr(self.controller.recorder.record.call_args_list))


class SurveyorHttpTests(unittest.TestCase):
    def setUp(self):
        self.transport = ScriptedTransport()
        self.controller = SurveyorController(transport=self.transport, allow_commands=True)
        self.backend = SurveyorBackend(self.controller, record=False)
        self.backend.start()
        self.transport.inputs.put(STATUS)
        deadline = time.monotonic() + 1
        while not self.backend.state()["status_fresh"] and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.backend.state()["status_fresh"])
        self.server = make_server(self.backend, "test-token")
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.http = requests.Session()
        self.http.trust_env = False

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)
        self.backend.close()
        self.http.close()

    def test_authentication_and_invalid_input_send_nothing(self):
        with self.http.get(self.url + "/state", timeout=1) as response:
            self.assertEqual(response.status_code, 401)
        with self.http.post(self.url + "/command", headers={"Authorization": "Bearer test-token"},
                            json={"action": "thruster", "thrust": 99}, timeout=1) as response:
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.transport.sent, [])

    def test_sdk_control_release_and_backend_validation(self):
        with MissionControl(self.url, "test-token") as client:
            self.assertEqual(client.state()["boat"], "surveyor")
            with client.control() as control:
                with self.assertRaises(SurveyorAPIError) as error:
                    control.set_thruster_mode(101, 0)
                self.assertEqual(error.exception.status, 400)
                self.assertEqual(self.transport.sent, [])
                result = control.set_thruster_mode(10, -5)
                self.assertEqual(result["command"]["outcome"], "transmitted")
                control.renew()
            self.assertIsNone(client.state()["control"])
        self.assertEqual(self.transport.sent, ["PSEAC,T,0,10,-5,", "PSEAC,L,0,0,0,"])

    def test_sdk_stop_from_observer_and_stale_scope_cleanup(self):
        with MissionControl(self.url, "test-token") as first, MissionControl(self.url, "test-token") as observer:
            with first.control() as control:
                control.set_heading_mode(10, 90)
                observer.stop()
                self.assertIsNone(first.state()["control"])
                with self.assertRaises(SurveyorAPIError):
                    control.renew()
            previous = self.controller.snapshot()["messages"]["PSEAD"]["received_ns"]
            self.transport.inputs.put(STATUS)
            deadline = time.monotonic() + 1
            while self.controller.snapshot()["messages"]["PSEAD"]["received_ns"] == previous and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertNotEqual(self.controller.snapshot()["messages"]["PSEAD"]["received_ns"], previous)
            observer.reset_stop()
            with observer.control() as new:
                new.set_thruster_mode(5, 0)
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_sdk_power_controls_use_authenticated_api_and_global_disable(self):
        with MissionControl(self.url, "test-token") as client:
            with client.control() as control:
                control.set_power("adcp", True)
                control.set_power("sonar", False)
                with self.assertRaises(SurveyorAPIError):
                    control.set_power("exo2", True)
                control.set_power("thrusters", True)
                control.set_thruster_mode(10, 0)
                client.disable_thrusters()
                state = client.state()
                self.assertIsNone(state["control"])
                self.assertFalse(state["stop_latched"])
        self.assertEqual(self.transport.sent, ["PSEAC,,,,,ADCP_ON", "PSEAC,,,,,SONAR_OFF",
                                             "PSEAC,L,0,0,0,THR_ON", "PSEAC,T,0,10,0,",
                                             "PSEAC,L,0,0,0,THR_OFF"])

    def test_runtime_revokes_owner_without_state_polling_or_http_traffic(self):
        self.controller.control_lease = 0.05
        with MissionControl(self.url, "test-token") as client:
            with client.control() as control:
                control.set_thruster_mode(10, 0)
                time.sleep(0.15)
                self.assertIsNone(self.backend.state()["control"])
                self.assertTrue(self.backend.state()["stop_latched"])
                self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_authenticated_shutdown_releases_motion(self):
        with MissionControl(self.url, "test-token") as client:
            control = client.control()
            control.set_thruster_mode(10, 0)
            with self.http.post(self.url + "/shutdown", headers={"Authorization": "Bearer test-token"},
                                json={"confirmed_armed": False}, timeout=1) as response:
                self.assertEqual(response.status_code, 200)
            # Server is closing; cleanup is already owned by the backend.
            control.released = True
            client._controls.discard(control)
        self.assertIsNone(self.backend.state()["control"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_sdk_discovery_and_identity_handshake(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "connection.json"
            with patch.dict(os.environ, {"SURVEYOR_ENDPOINT_FILE": str(path)}):
                with publish_endpoint(self.server.server_port, "test-token"):
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    with MissionControl() as client:
                        self.assertEqual(client.state()["boat"], "surveyor")
                self.assertFalse(path.exists())
            path.write_text(json.dumps(dict(boat="heron", api_version=1, url=self.url, token="test-token")))
            with self.assertRaises(ValueError):
                MissionControl(endpoint_file=path)

    def test_sdk_context_preserves_original_exception(self):
        with MissionControl(self.url, "test-token") as client:
            with self.assertRaisesRegex(ValueError, "experiment failure"):
                with client.control() as control:
                    control.set_thruster_mode(10, 0)
                    raise ValueError("experiment failure")
            self.assertIsNone(client.state()["control"])
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")


class SurveyorDiscoveryTests(unittest.TestCase):
    def test_discovery_is_boat_scoped_and_old_publisher_does_not_remove_replacement(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"MISSION_CONTROL_DATA_DIR": tmp}, clear=True):
            self.assertEqual(endpoint_path(), Path(tmp) / "boats/surveyor/.mission-control/connection.json")
            path = Path(tmp) / "connection.json"
            with publish_connection(path, {"token": "old"}):
                path.write_text(json.dumps({"token": "replacement"}))
            self.assertTrue(path.exists())

    def test_read_only_backend_parent_eof_cleans_up_connection_and_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            endpoint = root / "connection.json"
            log = root / "events.jsonl"
            env = dict(os.environ, SURVEYOR_ENDPOINT_FILE=str(endpoint))
            process = subprocess.Popen(
                [sys.executable, "-m", "boats.surveyor.backend.bridge", "--host", "127.0.0.1",
                 "--port", "1", "--managed", "--log", str(log), "--sensors"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                cwd=Path(__file__).resolve().parents[1],
            )
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=5), "Backend did not announce readiness")
                ready = json.loads(process.stdout.readline())
                self.assertEqual(ready["boat"], "surveyor")
                self.assertFalse(ready["commands_enabled"])
                self.assertTrue(endpoint.exists())
                process.stdin.close()
                process.wait(timeout=5)
                self.assertEqual(process.returncode, 0, process.stderr.read())
                self.assertFalse(endpoint.exists())
                self.assertTrue(log.exists())
                events = [json.loads(line) for line in log.read_text().splitlines()]
                self.assertEqual(events[-1]["event"], "closed")
                self.assertFalse(any(event["event"].startswith("command_") for event in events))
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
                for stream in (process.stdin, process.stdout, process.stderr):
                    stream.close()


if __name__ == "__main__":
    unittest.main()
