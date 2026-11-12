"""Sensor formats, independent collection, authenticated media, and recording."""
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image
import requests

from backend.bridge.http_server import make_server
from boats.surveyor.backend.bridge.runtime import SurveyorBackend
from boats.surveyor.backend.controller import SurveyorController
from boats.surveyor.backend.recording import SurveyorRecorder
from boats.surveyor.backend.sdk import MissionControl, SurveyorAPIError
from boats.surveyor.backend.sensor_service import SensorService, mjpeg_frames, jpeg_metadata
from boats.surveyor.backend.sensors import SurveyorSensors, decode_exo2, decode_lidar
from boats.surveyor.backend.searobotics.network import SurveyorEndpoints
from test_surveyor_controller import ScriptedTransport, STATUS


def jpeg_bytes():
    stream = io.BytesIO()
    Image.new("RGB", (16, 12), "blue").save(stream, "JPEG")
    return stream.getvalue()


class SensorDecodeTests(unittest.TestCase):
    def test_exo2_codes_units_dates_and_unknown_codes_preserve_order(self):
        sample = decode_exo2("1 18 211 52 9999 1", "25.5 7.1 95 110526 42 26")
        self.assertEqual(sample["parameter_codes"], [1, 18, 211, 52, 9999, 1])
        readings = sample["readings"]
        self.assertEqual(readings[0]["name"], "Temperature")
        self.assertEqual(readings[0]["unit"], "C")
        self.assertIsNone(readings[1]["unit"])
        self.assertEqual(readings[2]["unit"], "%Sat")
        self.assertEqual(readings[3]["format"], "MMDDYY")
        self.assertEqual(readings[3]["raw_value"], "110526")
        self.assertIsNone(readings[3]["unit"])
        self.assertFalse(readings[4]["known"])
        self.assertIsNone(readings[4]["unit"])
        self.assertEqual(readings[-1]["value"], 26)
        self.assertIsNone(sample["onboard_timestamp_ns"])

    def test_exo2_bad_schema_and_data_fail_instead_of_mislabeling(self):
        for parameters, data in (("", ""), ("para", "1"), ("1 18", "25"),
                                 ("1", "nan"), ("1", "inf"), ("1", "Sensor error")):
            with self.subTest(parameters=parameters, data=data), self.assertRaises(ValueError):
                decode_exo2(parameters, data)

    def test_lidar_zero_means_no_return_and_raw_values_are_preserved(self):
        raw = [0] + [1.25] * 359
        sample = decode_lidar(raw)
        self.assertIsNone(sample["distances_m"][0])
        self.assertEqual(sample["raw_distances_m"][0], 0)
        self.assertEqual(sample["angles_deg"][-1], 359)
        self.assertEqual(sample["valid_returns"], 359)
        self.assertFalse(sample["mounting_verified"])
        for raw in ([1], [True] * 360, [-1] * 360, [float("nan")] * 360):
            with self.subTest(raw=raw[:2]), self.assertRaises(ValueError):
                decode_lidar(raw)

    def test_camera_split_coalesced_frames_and_size_limit(self):
        jpeg = jpeg_bytes()
        wire = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n--frame\r\n\r\n" + jpeg
        chunks = [wire[:40], wire[40:80], wire[80:-1], wire[-1:]]
        self.assertEqual(list(mjpeg_frames(chunks)), [jpeg, jpeg])
        self.assertEqual(jpeg_metadata(jpeg)["width"], 16)
        with self.assertRaises(ValueError):
            list(mjpeg_frames([jpeg], max_frame_bytes=len(jpeg) - 1))
        with self.assertRaises(ValueError):
            list(mjpeg_frames([b"unframed" * 100], max_frame_bytes=10))

    def test_stale_error_and_disabled_are_distinct_and_snapshots_are_independent(self):
        now = [100.0]
        service = SensorService(enabled=("lidar",), clock=lambda: now[0])
        self.assertEqual(service.snapshot()["camera"]["status"], "disabled")
        service._publish("lidar", decode_lidar([0] * 360))
        self.assertEqual(service.snapshot()["lidar"]["status"], "no_returns")
        now[0] += 4
        state = service.snapshot()["lidar"]
        self.assertTrue(state["stale"])
        self.assertEqual(state["status"], "stale")
        service._failure("lidar", OSError("disconnected"))
        state = service.snapshot()["lidar"]
        self.assertEqual(state["status"], "unavailable")
        self.assertIsNotNone(state["data"])
        state["data"].clear()
        self.assertTrue(service.snapshot()["lidar"]["data"])
        service.close()


class SensorServerTests(unittest.TestCase):
    def setUp(self):
        self.jpeg = jpeg_bytes()
        self.posted = []
        self.bad_lidar = False
        self.json_exo = False
        self.codes = "1 18 211"
        self.values = "25.5 7.1 95"
        self.stop = threading.Event()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def send_body(self, data, kind="text/plain", status=200):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/lidar":
                    if fixture.bad_lidar:
                        self.send_body(b"unavailable", status=503)
                    else:
                        self.send_body(json.dumps([0] + [2] * 359).encode(), "application/json")
                elif self.path == "/exo":
                    data = json.dumps({"data": fixture.values}).encode() if fixture.json_exo else fixture.values.encode()
                    self.send_body(data, "application/json" if fixture.json_exo else "text/plain")
                elif self.path == "/camera":
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.end_headers()
                    try:
                        while not fixture.stop.wait(0.01):
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + fixture.jpeg + b"\r\n")
                            self.wfile.flush()
                    except OSError:
                        pass
                elif self.path == "/drip":
                    self.send_response(200)
                    self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                    self.end_headers()
                    try:
                        while not fixture.stop.wait(0.03):
                            self.wfile.write(b"x")
                            self.wfile.flush()
                    except OSError:
                        pass
                else:
                    self.send_body(b"missing", status=404)

            def do_POST(self):
                command = self.rfile.read(int(self.headers["Content-Length"]))
                fixture.posted.append(command)
                if self.path != "/exo" or command != b"para":
                    self.send_body(b"unsupported command", status=400)
                    return
                data = json.dumps({"response": fixture.codes}).encode() if fixture.json_exo else fixture.codes.encode()
                self.send_body(data, "application/json" if fixture.json_exo else "text/plain")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        root = f"http://127.0.0.1:{self.server.server_port}"
        self.endpoints = SurveyorEndpoints(camera_url=root + "/camera", lidar_url=root + "/lidar", exo2_url=root + "/exo")
        self.services = []

    def tearDown(self):
        for service in self.services:
            service.close()
        self.stop.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("Sensor condition did not become true")

    def service(self, **kwargs):
        service = SensorService(self.endpoints, poll_interval=0.05, timeout=0.2, **kwargs)
        self.services.append(service)
        service.start()
        return service

    def test_plain_and_flask_exo_servers_and_live_schema_changes(self):
        with SurveyorSensors(self.endpoints, timeout=0.5) as sensors:
            self.assertEqual(sensors.read_exo2()["readings"][0]["value"], 25.5)
            self.json_exo = True
            self.codes = "18 1"
            self.values = "7.2 26"
            sample = sensors.read_exo2()
            self.assertEqual(sample["readings"][0]["name"], "pH")
            self.assertEqual(sample["readings"][1]["value"], 26)
            self.assertEqual(self.posted, [b"para", b"para"])

    def test_one_sensor_failure_does_not_block_others_and_recovers(self):
        self.bad_lidar = True
        service = self.service()
        self.wait_for(lambda: service.snapshot()["camera"]["fresh"] and service.snapshot()["exo2"]["fresh"])
        self.wait_for(lambda: service.snapshot()["lidar"]["status"] == "unavailable")
        self.bad_lidar = False
        self.wait_for(lambda: service.snapshot()["lidar"]["fresh"])
        self.assertGreaterEqual(service.snapshot()["lidar"]["failures"], 1)
        self.assertEqual(service.snapshot()["lidar"]["data"]["valid_returns"], 359)
        service.close()
        self.assertFalse(any(thread.is_alive() for thread in service._threads))

    def test_trickling_camera_does_not_prevent_shutdown(self):
        endpoints = SurveyorEndpoints(camera_url=self.endpoints.camera_url.replace("/camera", "/drip"))
        service = SensorService(endpoints, enabled=("camera",), timeout=0.2)
        self.services.append(service)
        service.start()
        time.sleep(0.1)
        started = time.monotonic()
        service.close()
        self.assertLess(time.monotonic() - started, 1)
        self.assertFalse(any(thread.is_alive() for thread in service._threads))

    def test_trickling_data_response_obeys_total_time_budget(self):
        endpoints = SurveyorEndpoints(lidar_url=self.endpoints.camera_url.replace("/camera", "/drip"))
        with SurveyorSensors(endpoints, timeout=0.1) as sensors:
            started = time.monotonic()
            with self.assertRaisesRegex(ValueError, "time budget"):
                sensors.read_lidar()
            self.assertLess(time.monotonic() - started, 1)

    def test_media_write_failure_is_visible_and_keeps_partial_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SurveyorRecorder(Path(tmp) / "events.jsonl")
            recorder.open()
            with patch("boats.surveyor.backend.recording.publish_file", side_effect=OSError("disk full")):
                self.assertFalse(recorder.record_camera_frame(self.jpeg, acquired_ns=time.time_ns(), sequence=1))
            recorder.close()
            self.assertIn("disk full", recorder.error)
            self.assertTrue(recorder.active_path.exists())
            self.assertFalse(recorder.output_path.exists())

    def test_sensor_api_camera_auth_health_and_media_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SurveyorRecorder(Path(tmp) / "events.jsonl")
            transport = ScriptedTransport()
            controller = SurveyorController(transport=transport, recorder=recorder)
            service = SensorService(self.endpoints, timeout=0.2, poll_interval=0.05, camera_record_interval=0.2)
            self.services.append(service)
            backend = SurveyorBackend(controller, sensors=service)
            backend.start()
            transport.inputs.put(STATUS)
            server = make_server(backend, "test-token")
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            root = f"http://127.0.0.1:{server.server_port}"
            try:
                self.wait_for(lambda: all(state["fresh"] for state in service.snapshot().values()))
                with requests.Session() as http:
                    http.trust_env = False
                    with http.get(root + "/sensors/camera.jpg", timeout=1) as response:
                        self.assertEqual(response.status_code, 401)
                    with http.get(root + "/sensors/camera.jpg", headers={"Authorization": "Bearer test-token"}, timeout=1) as response:
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                with MissionControl(root, "test-token") as mc:
                    state = mc.sensors()
                    self.assertEqual(state["exo2"]["data"]["parameter_codes"], [1, 18, 211])
                    camera = mc.camera_frame()
                    self.assertEqual(camera.jpeg, self.jpeg)
                    self.assertGreater(camera.acquired_ns, 0)
                    self.assertGreater(camera.sequence, 0)
                    self.assertIsNone(mc.state()["control"])
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=1)
                backend.close()
            self.assertEqual(transport.sent, [])
            self.assertIsNone(recorder.error)
            events = [json.loads(line) for line in recorder.output_path.read_text().splitlines()]
            sample = next(event for event in events if event["event"] == "sensor_sample")
            self.assertGreater(sample["data"]["acquired_ns"], 0)
            media = next(event for event in events if event["event"] == "sensor_camera_frame")
            self.assertEqual((recorder.output_path.parent / media["data"]["path"]).read_bytes(), self.jpeg)
            self.assertEqual(events[-1]["event"], "closed")

    def test_missing_camera_returns_503_and_state_remains_available(self):
        service = self.service(enabled=())
        backend = SurveyorBackend(SurveyorController(transport=ScriptedTransport()), record=False, sensors=service)
        server = make_server(backend, "test-token")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            with MissionControl(f"http://127.0.0.1:{server.server_port}", "test-token") as mc:
                with self.assertRaises(SurveyorAPIError) as error:
                    mc.camera_frame()
                self.assertEqual(error.exception.status, 503)
                self.assertEqual(mc.sensors()["camera"]["status"], "disabled")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=1)
            backend.close()


if __name__ == "__main__":
    unittest.main()
