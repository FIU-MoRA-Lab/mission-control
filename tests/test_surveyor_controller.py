"""Command policy, freshness, recovery, and logs without a live vehicle."""
import json
from pathlib import Path
import queue
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from boats.surveyor.backend.controller import ControllerRuntime, SurveyorController
from boats.surveyor.backend.recording import SurveyorRecorder
from boats.surveyor.backend.searobotics.commands import encode_sentence, heading_body, power_body, speed_body, thruster_body
from boats.surveyor.backend.searobotics.network import SurveyorEndpoints
from boats.surveyor.backend.searobotics.telemetry import decode_sentence
from boats.surveyor.backend.searobotics.transport import SurveyorTransport


STATUS = "$PSEAD,L,0.0,0.0,0.0,,,1,1*21"
NO_FIX = "$GPGGA,,,,,,0,,,,M,,M,,*66"


def frame(body):
    return encode_sentence(body).decode("ascii").strip()


class ScriptedTransport:
    def __init__(self):
        self.inputs = queue.Queue()
        self.sent = []
        self.connections = 0
        self.connected = False

    def connect(self):
        self.connections += 1
        self.connected = True

    def receive(self, **kwargs):
        try:
            item = self.inputs.get(timeout=0.01)
        except queue.Empty:
            raise socket.timeout() from None
        if isinstance(item, Exception):
            raise item
        return item

    def send_body(self, body):
        if not self.connected:
            raise OSError("disconnected")
        self.sent.append(body)
        return encode_sentence(body).decode("ascii")

    def close(self):
        self.connected = False


class SurveyorControllerTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.transport = ScriptedTransport()
        self.controller = SurveyorController(transport=self.transport, allow_commands=True, clock=lambda: self.now)
        self.controller.connect()
        self.controller.accept_sentence(STATUS)
        self.addCleanup(self.controller.close)

    def test_commands_match_legacy_bodies_without_changing_reported_mode(self):
        result = self.controller.set_thruster_mode(30, -10)
        self.assertEqual(self.transport.sent[-1], "PSEAC,T,0,30,-10,")
        self.assertEqual(result["outcome"], "transmitted")
        self.assertEqual(self.controller.snapshot()["values"]["control_mode"], "Standby")
        self.controller.set_heading_mode(20, 90)
        self.assertEqual(self.transport.sent[-1], "PSEAC,C,90,20,,")

    def test_no_command_side_effects_until_opted_in(self):
        controller = SurveyorController(transport=ScriptedTransport())
        controller.connect()
        controller.accept_sentence(STATUS)
        with self.assertRaises(PermissionError):
            controller.set_thruster_mode(0, 0)
        controller.close()
        self.assertEqual(controller.transport.sent, [])

    def test_sensor_power_preserves_motion_watchdog_and_gps_requirement(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        self.controller.set_station_keep_mode()
        before = self.controller.snapshot()["control_lease_remaining_s"]
        self.controller.set_power("camera", False)
        self.assertEqual(self.transport.sent[-1], "PSEAC,,,,,CAMERA_OFF")
        self.assertEqual(self.controller.snapshot()["control_lease_remaining_s"], before)
        with self.assertRaisesRegex(RuntimeError, "Stop navigation"):
            self.controller.set_power("gps", False)
        self.controller.accept_sentence(NO_FIX)
        self.controller.expire_controls()
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")
        self.assertTrue(self.controller.snapshot()["stop_latched"])

    def test_thruster_enable_enters_standby_and_zeroes_targets(self):
        self.controller.set_thruster_mode(30, 10)
        self.controller.set_power("thrusters", True)
        self.assertEqual(self.transport.sent[-2], "PSEAC,L,0,0,0,")
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,THR_ON")
        self.assertIsNone(self.controller.snapshot()["control_lease_remaining_s"])

    def test_thruster_disable_survives_stale_status_without_latching_stop(self):
        self.now += 4
        self.controller.set_power("thrusters", False)
        self.assertEqual(self.transport.sent, ["PSEAC,L,0,0,0,THR_OFF"])
        self.assertFalse(self.controller.snapshot()["stop_latched"])
        self.controller.accept_sentence(STATUS)
        self.controller.set_power("thrusters", True)
        self.controller.stop()
        with self.assertRaisesRegex(RuntimeError, "latched"):
            self.controller.set_power("thrusters", True)

    def test_power_requests_never_claim_confirmed_state_or_survive_reconnect(self):
        self.controller.set_power("adcp", True)
        power = next(p for p in self.controller.snapshot()["power_controls"] if p["device"] == "adcp")
        self.assertIsNone(power["confirmed_enabled"])
        self.assertTrue(power["last_request"]["enabled"])
        self.assertEqual(power["last_request"]["outcome"], "transmitted")
        self.controller.disconnect("test")
        self.controller.connect()
        self.assertTrue(all(p["last_request"] is None for p in self.controller.snapshot()["power_controls"]))
        self.assertEqual(self.transport.sent, ["PSEAC,,,,,ADCP_ON"])

    def test_speed_and_compass_modes_use_documented_units_and_watchdog(self):
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        self.controller.set_speed_mode(1.25, 90)
        self.assertEqual(self.transport.sent[-1], "PSEAC,G,90,1.25,,")
        self.controller.accept_sentence(frame("PSEAD,G,90,1.25,0,,,1,1"))
        values = self.controller.snapshot()["values"]
        self.assertEqual(values["command_speed_knots"], 1.25)
        self.assertIsNone(values["thrust_pct"])
        self.controller.set_compass_cal_mode()
        self.assertEqual(self.transport.sent[-1], "PSEAC,3,,,,")
        self.now += 1
        self.controller.expire_controls()
        self.assertTrue(self.controller.snapshot()["stop_latched"])

    def test_rc_operator_prevents_power_enable_and_motion(self):
        self.controller.accept_sentence(frame("PSEAD,L,0,0,0,,,1,5"))
        self.assertFalse(self.controller.snapshot()["link_has_control"])
        with self.assertRaisesRegex(RuntimeError, "authority"):
            self.controller.set_power("thrusters", True)
        self.controller.set_power("thrusters", False)
        self.assertEqual(self.transport.sent, ["PSEAC,L,0,0,0,THR_OFF"])

    def test_hypack_requires_gps_and_expires_to_standby(self):
        with self.assertRaisesRegex(RuntimeError, "GPS"):
            self.controller.set_hypack_mode()
        self.assertEqual(self.transport.sent, [])
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        self.controller.set_hypack_mode()
        self.assertEqual(self.transport.sent, ["PSEAC,I,,,,"])
        self.assertEqual(self.controller.snapshot()["values"]["control_mode"], "Standby")
        self.now += 1
        self.controller.expire_controls()
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")
        self.assertTrue(self.controller.snapshot()["stop_latched"])

    def test_secondary_link_cannot_send_motion_while_primary_controls_boat(self):
        self.controller.accept_sentence("$PSEAD,L,0.0,0.0,0.0,,,2,1*22")
        self.assertFalse(self.controller.snapshot()["link_has_control"])
        with self.assertRaisesRegex(RuntimeError,"control authority"):
            self.controller.set_thruster_mode(30,0)
        self.assertEqual(self.transport.sent,[])
        self.controller.set_standby_mode()
        self.assertEqual(self.transport.sent,["PSEAC,L,0,0,0,"])

    def test_losing_operator_authority_expires_motion_and_latches_stop(self):
        self.controller.set_thruster_mode(10,0)
        self.controller.accept_sentence("$PSEAD,L,0.0,0.0,0.0,,,2,1*22")
        self.controller.expire_controls()
        self.assertTrue(self.controller.snapshot()["stop_latched"])
        self.assertIsNone(self.controller.snapshot()["control_lease_remaining_s"])
        self.assertEqual(self.transport.sent[-1],"PSEAC,L,0,0,0,")

    def test_status_freshness_is_not_extended_by_other_messages(self):
        self.now += 4
        self.controller.accept_sentence(frame("DEBUG,alive"))
        state = self.controller.snapshot()
        self.assertFalse(state["stale"])
        self.assertFalse(state["status_fresh"])
        with self.assertRaises(RuntimeError):
            self.controller.set_heading_mode(10, 90)
        self.assertEqual(self.transport.sent, [])

    def test_gps_required_for_navigation_and_no_fix_clears_it(self):
        with self.assertRaises(RuntimeError):
            self.controller.set_station_keep_mode()
        self.controller.accept_sentence(frame("GPGGA,120000,2545.0,N,08022.5,W,1"))
        self.controller.set_station_keep_mode()
        self.assertEqual(self.transport.sent[-1], "PSEAC,R,,,,")
        self.controller.accept_sentence(NO_FIX)
        self.controller.expire_controls()
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")
        self.assertTrue(self.controller.snapshot()["stop_latched"])

    def test_lease_expiry_sends_one_standby_and_requires_reset(self):
        self.controller.set_thruster_mode(10, 0)
        self.now += 0.8
        self.controller.expire_controls()
        self.controller.expire_controls()
        self.assertEqual(self.transport.sent, ["PSEAC,T,0,10,0,", "PSEAC,L,0,0,0,"])
        with self.assertRaises(RuntimeError):
            self.controller.set_thruster_mode(10, 0)
        self.controller.accept_sentence(STATUS)
        self.controller.reset_stop()
        self.assertEqual(len(self.transport.sent), 2)
        self.controller.set_thruster_mode(5, 0)

    def test_new_command_cannot_bypass_expired_lease(self):
        self.controller.set_thruster_mode(10, 0)
        self.now += 0.8
        with self.assertRaises(RuntimeError):
            self.controller.set_thruster_mode(20, 0)
        self.assertEqual(self.transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_renewal_does_not_resend_and_cannot_revive_expired_lease(self):
        self.controller.set_heading_mode(10, 180)
        self.now += 0.5
        self.controller.renew_control()
        self.now += 0.5
        self.controller.expire_controls()
        self.assertEqual(len(self.transport.sent), 1)
        self.now += 0.3
        with self.assertRaises(RuntimeError):
            self.controller.renew_control()
        self.assertTrue(self.controller.snapshot()["stop_latched"])

    def test_disconnect_clears_state_and_replays_only_standby(self):
        self.controller.set_thruster_mode(10, 0)
        self.controller.disconnect("lost link")
        self.assertEqual(self.controller.snapshot()["values"], {})
        self.controller.connect()
        self.controller.accept_sentence(STATUS)
        self.assertEqual(self.transport.sent, ["PSEAC,T,0,10,0,", "PSEAC,L,0,0,0,"])
        self.assertTrue(self.controller.snapshot()["stop_latched"])

    def test_failed_write_is_uncertain_and_never_retried(self):
        self.transport.send_body = Mock(side_effect=OSError("partial write"))
        with self.assertRaises(OSError):
            self.controller.set_thruster_mode(10, 0)
        state = self.controller.snapshot()
        self.assertFalse(state["connected"])
        self.assertEqual(state["last_command"]["outcome"], "uncertain")
        self.assertTrue(state["stop_latched"])
        self.transport.send_body.assert_called_once()

    def test_invalid_telemetry_does_not_refresh_link_or_mutate_state(self):
        before = self.controller.snapshot()["values"]
        self.now += 4
        self.assertFalse(self.controller.accept_sentence("$PSEAD,T,99,99,99*00"))
        state = self.controller.snapshot()
        self.assertEqual(state["values"], before)
        self.assertTrue(state["stale"])
        self.assertTrue(self.controller.link_expired())
        state["values"].clear()
        self.assertEqual(self.controller.snapshot()["values"], before)

    def test_shutdown_stops_only_if_this_controller_issued_motion(self):
        self.controller.close()
        self.assertEqual(self.transport.sent, [])
        transport = ScriptedTransport()
        controller = SurveyorController(transport=transport, allow_commands=True)
        controller.connect()
        controller.accept_sentence(STATUS)
        controller.set_thruster_mode(10, 0)
        controller.close()
        controller.close()
        self.assertEqual(transport.sent, ["PSEAC,T,0,10,0,"] + ["PSEAC,T,0,0,0,"] * 5 + ["PSEAC,L,0,0,0,"])

    def test_recording_failure_does_not_block_motion_or_renewal(self):
        self.controller.recorder = Mock(error="disk full")
        self.controller.set_thruster_mode(10, 0)
        self.controller.renew_control()
        self.controller.expire_controls()
        self.assertFalse(self.controller.snapshot()["stop_latched"])
        self.assertEqual(self.controller.snapshot()["recording_error"], "disk full")
        self.controller.set_standby_mode()
        self.assertEqual(self.transport.sent, ["PSEAC,T,0,10,0,", "PSEAC,L,0,0,0,"])


class SurveyorWireCommandTests(unittest.TestCase):
    def test_power_command_allowlist_and_checksum_vectors(self):
        self.assertEqual(encode_sentence(power_body("thrusters", False)), b"$PSEAC,,,,,THR_OFF*36\r\n")
        self.assertEqual(encode_sentence(power_body("thrusters", True)), b"$PSEAC,,,,,THR_ON*78\r\n")
        for device, prefix in [("adcp", "ADCP"), ("gps", "GPS"), ("camera", "CAMERA"),
                               ("lidar", "LIDAR"), ("depth", "DEPTH"), ("sonar", "SONAR"), ("dac", "DAC")]:
            self.assertEqual(power_body(device, False), f"PSEAC,,,,,{prefix}_OFF")
        for device, enabled in [("exo2", True), ("camera;THR_ON", True), ("camera", 1), (None, False)]:
            with self.subTest(device=device, enabled=enabled), self.assertRaises(ValueError):
                power_body(device, enabled)
        for speed in [True, -1, 7.6, float("nan"), float("inf"), "1;THR_ON"]:
            with self.subTest(speed=speed), self.assertRaises(ValueError):
                speed_body(speed, 90)

    def test_sendall_frames_once_and_rejects_injection(self):
        sock = Mock()
        with patch("socket.create_connection", return_value=sock):
            with SurveyorTransport() as transport:
                raw = transport.send_body("PSEAC,L,0,0,0,")
                sock.sendall.assert_called_once_with(encode_sentence("PSEAC,L,0,0,0,"))
                self.assertEqual(decode_sentence(raw).sentence_type, "PSEAC")
                for body in (raw, "PSEAC,L\r\nPSEAC,T", "PSEAC,*00", "é"):
                    with self.subTest(body=body), self.assertRaises(ValueError):
                        transport.send_body(body)
                self.assertEqual(sock.sendall.call_count, 1)

    def test_low_latency_socket_configuration_is_applied_after_reconnect(self):
        sockets = [Mock(), Mock()]
        with patch("socket.create_connection", side_effect=sockets):
            transport = SurveyorTransport()
            for sock in sockets:
                transport.connect()
                sock.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                transport.send_body("PSEAC,T,0,10,0,")
                sock.sendall.assert_called_once_with(encode_sentence("PSEAC,T,0,10,0,"))
                transport.close()

    def test_socket_configuration_failure_closes_connection_without_sending(self):
        sock = Mock()
        sock.setsockopt.side_effect = OSError("socket option failed")
        with patch("socket.create_connection", return_value=sock):
            transport = SurveyorTransport()
            with self.assertRaises(OSError):
                transport.connect()
            sock.close.assert_called_once()
            sock.sendall.assert_not_called()
            self.assertIsNone(transport._socket)

    def test_values_are_rejected_rather_than_clipped_or_truncated(self):
        for thrust, difference in ((101, 0), (0, -101), (True, 0), (2.5, 0), (float("nan"), 0)):
            with self.subTest(thrust=thrust), self.assertRaises(ValueError):
                thruster_body(thrust, difference)
        for thrust, degrees in ((-1, 90), (20, 361), (20, float("inf"))):
            with self.subTest(degrees=degrees), self.assertRaises(ValueError):
                heading_body(thrust, degrees)


class SurveyorRuntimeTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("Runtime condition did not become true")

    def test_reconnect_and_shutdown_without_writes(self):
        transport = ScriptedTransport()
        controller = SurveyorController(transport=transport)
        with ControllerRuntime(controller, reconnect_delay=0.01, max_reconnect_delay=0.02) as runtime:
            transport.inputs.put(STATUS)
            self.wait_for(lambda: runtime.snapshot()["status_fresh"])
            transport.inputs.put(EOFError("lost connection"))
            self.wait_for(lambda: transport.connections >= 2)
            self.assertEqual(runtime.snapshot()["values"], {})
            transport.inputs.put(STATUS)
            self.wait_for(lambda: runtime.snapshot()["status_fresh"])
            runtime.start()  # Idempotent; only one receiver.
        self.assertFalse(runtime._thread.is_alive())
        self.assertEqual(transport.sent, [])
        runtime.close()
        with self.assertRaises(RuntimeError):
            runtime.start()

    def test_recorder_open_failure_does_not_prevent_connection_or_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SurveyorRecorder(Path(tmp) / "events.jsonl")
            transport = ScriptedTransport()
            controller = SurveyorController(transport=transport, recorder=recorder, allow_commands=True)
            with patch.object(recorder, "open", side_effect=OSError("disk full")):
                with ControllerRuntime(controller) as runtime:
                    transport.inputs.put(STATUS)
                    self.wait_for(lambda: runtime.snapshot()["status_fresh"])
                    controller.set_thruster_mode(10, 0)
                    controller.renew_control()
                    self.assertIn("disk full", runtime.snapshot()["recording_error"])
                    self.assertFalse(runtime.snapshot()["stop_latched"])
                    self.assertEqual(transport.sent, ["PSEAC,T,0,10,0,"])

    def test_silent_connection_is_replaced(self):
        transport = ScriptedTransport()
        controller = SurveyorController(transport=transport, stale_after=0.05)
        with ControllerRuntime(controller, reconnect_delay=0.01, max_reconnect_delay=0.02):
            self.wait_for(lambda: transport.connections >= 2)
        self.assertEqual(transport.sent, [])

    def test_runtime_expires_motion_even_if_receive_times_out(self):
        transport = ScriptedTransport()
        controller = SurveyorController(transport=transport, allow_commands=True, control_lease=0.05)
        with ControllerRuntime(controller) as runtime:
            transport.inputs.put(STATUS)
            self.wait_for(lambda: runtime.snapshot()["status_fresh"])
            controller.set_thruster_mode(10, 0)
            self.wait_for(lambda: runtime.snapshot()["stop_latched"])
        self.assertEqual(transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_real_tcp_endpoint_receives_commands_and_shutdown_standby(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(2)
        captured = []
        failures = []

        def serve():
            try:
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(2)
                    packet = (STATUS + "\r\n").encode("ascii")
                    peer.sendall(packet[:9])
                    peer.sendall(packet[9:])
                    buffer = b""
                    while len(captured) < 7:
                        chunk = peer.recv(1024)
                        if not chunk:
                            break
                        buffer += chunk
                        while b"\r\n" in buffer:
                            line, buffer = buffer.split(b"\r\n", 1)
                            captured.append(line.decode("ascii"))
            except Exception as exc:
                failures.append(exc)

        server = threading.Thread(target=serve, daemon=True)
        server.start()
        with tempfile.TemporaryDirectory() as tmp:
            endpoint = SurveyorEndpoints(host="127.0.0.1", port=listener.getsockname()[1])
            transport = SurveyorTransport(endpoint, timeout=0.1)
            controller = SurveyorController(transport=transport, allow_commands=True,
                                            recorder=SurveyorRecorder(Path(tmp) / "session.jsonl"))
            with ControllerRuntime(controller) as runtime:
                self.wait_for(lambda: runtime.snapshot()["status_fresh"])
                controller.set_thruster_mode(10, -5)
            server.join(timeout=3)
            self.assertFalse(server.is_alive())
            self.assertEqual(failures, [])
            self.assertEqual(captured, [frame("PSEAC,T,0,10,-5,")] + [frame("PSEAC,T,0,0,0,")] * 5 + [frame("PSEAC,L,0,0,0,")])
            self.assertIsNone(controller.recorder.error)


class SurveyorRecordingTests(unittest.TestCase):
    def test_paused_recording_and_queue_failure_do_not_block_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SurveyorRecorder(Path(tmp) / "events.jsonl")
            recorder.open(defer_files=True)
            transport = ScriptedTransport()
            controller = SurveyorController(transport=transport, recorder=recorder, allow_commands=True)
            self.addCleanup(recorder.close)
            self.addCleanup(controller.close)
            controller.connect()
            controller.accept_sentence(STATUS)
            self.assertFalse(recorder.recording)
            controller.set_thruster_mode(10, 0)
            self.assertEqual(transport.sent, ["PSEAC,T,0,10,0,"])
            recorder.set_recording(True)
            with patch.object(recorder._queue, "put_nowait", side_effect=queue.Full):
                controller.set_thruster_mode(20, 0)
            self.assertIn("Full", recorder.error)
            self.assertEqual(transport.sent, ["PSEAC,T,0,10,0,", "PSEAC,T,0,20,0,"])
            recorder.set_recording(False)
            controller.set_thruster_mode(30, 0)
            controller.renew_control()
            controller.expire_controls()
            self.assertFalse(controller.snapshot()["stop_latched"])
            controller.set_standby_mode()
            self.assertEqual(transport.sent[-1], "PSEAC,L,0,0,0,")

    def test_queue_failure_keeps_partial_recording_and_reports_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SurveyorRecorder(Path(tmp) / "events.jsonl")
            recorder.open()
            with patch.object(recorder._queue, "put_nowait", side_effect=queue.Full):
                self.assertFalse(recorder.record("test"))
            recorder.close()
            self.assertIn("Full", recorder.error)
            self.assertTrue(recorder.active_path.exists())
            self.assertFalse(recorder.output_path.exists())

    def test_runtime_log_drains_and_preserves_raw_data_and_attempt_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            recorder = SurveyorRecorder(path)
            controller = SurveyorController(transport=ScriptedTransport(), recorder=recorder, allow_commands=True)
            with ControllerRuntime(controller):
                # Keep this test deterministic by doing the state update directly.
                deadline = time.monotonic() + 1
                while not controller.snapshot()["connected"] and time.monotonic() < deadline:
                    time.sleep(0.01)
                controller.accept_sentence(STATUS)
                controller.set_thruster_mode(10, 0)
            self.assertIsNone(recorder.error)
            self.assertFalse(recorder.active_path.exists())
            events = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(events[0]["event"], "connected")
            self.assertEqual(events[-1]["event"], "closed")
            telemetry = next(row for row in events if row["event"] == "telemetry")
            self.assertEqual(telemetry["data"]["raw"], STATUS)
            self.assertIsNone(telemetry["onboard_timestamp_ns"])
            requests = [row for row in events if row["event"] == "command_requested"]
            sent = [row for row in events if row["event"] == "command_transmitted"]
            self.assertEqual(len(sent), 7)  # Motion, repeated neutral, and shutdown standby.
            self.assertEqual([row["data"]["id"] for row in requests], [row["data"]["id"] for row in sent])
            self.assertEqual(requests[0]["data"]["outcome"], "requested")
            self.assertEqual(sent[0]["data"]["outcome"], "transmitted")

    def test_closed_recorder_rejects_new_events_and_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            recorder = SurveyorRecorder(path)
            recorder.open()
            recorder.record("test")
            recorder.close()
            self.assertFalse(recorder.record("late"))
            with self.assertRaises(FileExistsError):
                SurveyorRecorder(path).open()


if __name__ == "__main__":
    unittest.main()
