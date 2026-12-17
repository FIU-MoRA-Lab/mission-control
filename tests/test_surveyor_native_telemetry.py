"""Lossless native streams, source isolation, lifecycle, and durable formats."""
import base64
import collections
import json
from pathlib import Path
import queue
import socket
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from mcap.reader import make_reader
from rerun.chunk import RrdReader

from boats.surveyor.backend.controller import ControllerRuntime, SurveyorController
from boats.surveyor.backend.recording import SurveyorRecorder
from boats.surveyor.backend.searobotics.commands import encode_sentence
from boats.surveyor.backend.searobotics.native_telemetry import NativeTelemetryStreams
from boats.surveyor.backend.searobotics.network import SurveyorEndpoints, NATIVE_TELEMETRY_PORTS
from boats.surveyor.backend.visualization import SurveyorVisualization
from test_surveyor_controller import ScriptedTransport


GGA = encode_sentence("GPGGA,120000,2545.000,N,08022.500,W,1,08,1,0,M,0,M,,")
RC = encode_sentence("PSEAJ,,,,,,,,")


def wire(*chunks):
    inputs = queue.Queue()
    for chunk in chunks:
        inputs.put(chunk)
    sock = Mock()
    sock.inputs = inputs

    def receive(_):
        try:
            value = inputs.get(timeout=0.01)
        except queue.Empty:
            raise socket.timeout() from None
        if isinstance(value, Exception):
            raise value
        return value

    sock.recv.side_effect = receive
    sock.shutdown.side_effect = lambda *_: inputs.put(b"")
    return sock


class NativeTelemetryTests(unittest.TestCase):
    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.005)
        self.fail("Native telemetry condition did not become true")

    def test_endpoint_defaults_follow_the_boat_host_and_are_validated(self):
        self.assertEqual(SurveyorEndpoints().native_telemetry_ports, NATIVE_TELEMETRY_PORTS)
        self.assertEqual(SurveyorEndpoints(host="surveyor.local").native_telemetry_ports, NATIVE_TELEMETRY_PORTS)
        self.assertEqual(SurveyorEndpoints(host="127.0.0.1").native_telemetry_ports, NATIVE_TELEMETRY_PORTS)
        self.assertEqual(SurveyorEndpoints(telemetry_ports=()).native_telemetry_ports, ())
        self.assertNotIn(("gps", 8200), SurveyorEndpoints(port=8200).native_telemetry_ports)
        for ports in ((("gps", 8001),), (("gps", 8200), ("gps", 8201)),
                      (("gps", 8200), ("rc", 8200)), (("gps", 65536),), (("../gps", 8200),)):
            with self.subTest(ports=ports), self.assertRaises(ValueError):
                SurveyorEndpoints(telemetry_ports=ports)

    def test_autoconnect_records_direct_gps_on_the_configured_boat_host(self):
        endpoints = SurveyorEndpoints(host="surveyor.local")
        # Idle readers stay connected; only the GPS reader has test data.
        sockets = {port: wire(GGA * 10) if source == "gps" else wire()
                   for source, port in NATIVE_TELEMETRY_PORTS}
        sockets[endpoints.port] = wire()

        def connect(address, **_):
            self.assertEqual(address[0], endpoints.host)
            return sockets[address[1]]

        with tempfile.TemporaryDirectory() as tmp:
            manual = SurveyorRecorder(Path(tmp) / "manual.jsonl")
            batch = SurveyorRecorder(Path(tmp) / "batch.jsonl")
            batch.open()
            batch.set_recording(True)
            manual.set_batch(batch)
            controller = SurveyorController(endpoints, recorder=manual)
            try:
                with patch("socket.create_connection", side_effect=connect) as create:
                    with ControllerRuntime(controller) as runtime:
                        self.wait_for(lambda: runtime.snapshot()["telemetry_sources"]["gps"]["sentences_received"] == 10)
                    self.assertEqual({c.args[0] for c in create.call_args_list},
                                     {(endpoints.host, port) for port in sockets})
            finally:
                manual.set_batch(None)
                manual.close()
                batch.close()
            events = [json.loads(line) for line in batch.output_path.read_text().splitlines()]
            fixes = [e for e in events if e["event"] == "native_telemetry"
                     and e["data"]["source"] == "gps" and e["data"]["sentence_type"] == "GPGGA"]
            self.assertEqual(len(fixes), 10)
            for sock in sockets.values():
                sock.sendall.assert_not_called()

    def test_all_bytes_and_repeated_sentences_survive_jsonl_mcap_and_rrd(self):
        endpoints = SurveyorEndpoints(host="127.0.0.1", telemetry_ports=NATIVE_TELEMETRY_PORTS)
        chunks = {
            "controller": [encode_sentence("PSEAA,1,2,235,0,35,0,0,-1,0") * 20],
            "gps": [GGA[:9], GGA[9:] + GGA * 19 + b"bad-checksum\r\n"],
            "rc": [RC * 20],
            "imu": [b"\xfa\x25\x0c\x00\xff\n\r", b"\x00\xff\x80"],
            "battery": [b"Z\x00\x03\x2a\x02\x2b"],
            "thrusters": [b"!G 2 0\r!G 2 0\r"],
        }
        sockets = {port: wire(*chunks[name]) for name, port in NATIVE_TELEMETRY_PORTS}
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SurveyorRecorder(Path(tmp) / "events.jsonl")
            recorder.open()
            visualization = SurveyorVisualization(recorder)
            recorder.set_recording(True)
            streams = NativeTelemetryStreams(endpoints, recorder.record)
            try:
                with patch("socket.create_connection", side_effect=lambda addr, **_: sockets[addr[1]]):
                    streams.start()
                    self.wait_for(lambda: streams.snapshot()["gps"]["invalid_sentences"] == 1
                                  and streams.snapshot()["rc"]["sentences_received"] == 20
                                  and streams.snapshot()["imu"]["chunks_received"] == 2
                                  and streams.snapshot()["thrusters"]["chunks_received"] == 1
                                  and streams.snapshot()["battery"]["chunks_received"] == 1)
                    self.wait_for(lambda: streams.snapshot()["controller"]["sentences_received"] == 20)
                    streams.close()
                recorder.close()  # Must drain MCAP/RRD even after admission closes.
                visualization.close()
                self.assertIsNone(recorder.error)
                events = [json.loads(line) for line in recorder.output_path.read_text().splitlines()]
                byte_events = collections.defaultdict(list)
                for event in events:
                    if event["event"] == "native_stream_bytes":
                        byte_events[event["data"]["source"]].append(event["data"])
                for source, expected in chunks.items():
                    rows = byte_events[source]
                    self.assertEqual(b"".join(base64.b64decode(row["payload"]) for row in rows), b"".join(expected))
                    self.assertEqual([row["sequence"] for row in rows], list(range(len(expected))))
                    self.assertEqual([row["byte_offset"] for row in rows],
                                     [sum(map(len, expected[:i])) for i in range(len(expected))])
                    self.assertTrue(all(row["received_ns"] > 0 and row["received_monotonic_ns"] > 0 for row in rows))
                self.assertEqual(sum(event["event"] == "native_telemetry" for event in events), 60)
                with recorder.output_path.with_suffix(".mcap").open("rb") as source:
                    messages = list(make_reader(source).iter_messages())
                self.assertEqual(len(messages), len(events))
                self.assertTrue(any(channel.topic == "/surveyor/native/imu/native_stream_bytes"
                                    for _, channel, _ in messages))
                for _, _, message in messages:
                    event = json.loads(message.data)
                    self.assertEqual(message.publish_time, event["data"].get("received_ns", event["timestamp_ns"]))
                reader = RrdReader(recorder.output_path.with_suffix(".rrd"))
                rrd = list(reader.stream(store=reader.recordings()[0]))
                self.assertEqual(sum(chunk.num_rows for chunk in rrd
                                     if chunk.entity_path == "/surveyor/native/gps/GPGGA/latitude_deg"), 20)
                self.assertEqual(sum(chunk.num_rows for chunk in rrd
                                     if chunk.entity_path == "/surveyor/native/rc/PSEAJ/raw"), 20)
                self.assertEqual(sum(chunk.num_rows for chunk in rrd
                                     if chunk.entity_path == "/surveyor/native/imu/bytes"), 2)
                self.assertEqual(sum(chunk.num_rows for chunk in rrd
                                     if chunk.entity_path == "/surveyor/native/controller/PSEAA/heading_magnetic_deg"), 20)
                for sock in sockets.values():
                    sock.sendall.assert_not_called()
            finally:
                streams.close()
                recorder.close()
                visualization.close()

    def test_reconnect_preserves_partial_bytes_and_resets_connection_offsets(self):
        endpoints = SurveyorEndpoints(host="127.0.0.1", telemetry_ports=(("gps", 8200),))
        first, second = wire(GGA[:10], b""), wire(GGA)
        events = queue.Queue()
        streams = NativeTelemetryStreams(endpoints, lambda event, **data: events.put((event, data)),
                                         reconnect_delay=0.01, max_reconnect_delay=0.02)
        try:
            with patch("socket.create_connection", side_effect=[first, second]):
                streams.start()
                self.wait_for(lambda: streams.snapshot()["gps"]["sentences_received"] == 1)
                streams.close()
            rows = [data for event, data in list(events.queue) if event == "native_stream_bytes"]
            self.assertEqual([base64.b64decode(row["payload"]) for row in rows], [GGA[:10], GGA])
            self.assertNotEqual(rows[0]["connection_id"], rows[1]["connection_id"])
            self.assertEqual([row["byte_offset"] for row in rows], [0, 0])
            first.sendall.assert_not_called()
            second.sendall.assert_not_called()
        finally:
            streams.close()

    def test_native_data_cannot_refresh_or_grant_control_and_outages_are_visible(self):
        endpoints = SurveyorEndpoints(host="127.0.0.1", port=9000,
                                     telemetry_ports=(("gps", 8200), ("controller", 8002), ("imu", 8204)))
        control = wire()
        gps = wire(GGA * 20)
        # Even a control-looking message on a device stream must not grant authority.
        rc = wire(encode_sentence("PSEAD,L,0,0,0,,,1,1"))

        def connect(addr, **_):
            if addr[1] == 8204:
                raise ConnectionRefusedError("IMU unavailable")
            return {9000: control, 8200: gps, 8002: rc}[addr[1]]

        with tempfile.TemporaryDirectory() as tmp:
            recorder = SurveyorRecorder(Path(tmp) / "events.jsonl")
            controller = SurveyorController(endpoints, allow_commands=True, recorder=recorder)
            with patch("socket.create_connection", side_effect=connect):
                with ControllerRuntime(controller) as runtime:
                    self.wait_for(lambda: runtime.snapshot()["telemetry_sources"]["gps"]["sentences_received"] == 20)
                    self.wait_for(lambda: runtime.snapshot()["telemetry_sources"]["controller"]["sentences_received"] == 1)
                    state = runtime.snapshot()
                    self.assertFalse(state["status_fresh"])
                    self.assertFalse(state["gps_ready"])
                    self.assertIsNone(state["telemetry_age_s"])
                    self.assertEqual(state["values"], {})
                    with self.assertRaisesRegex(RuntimeError, "Fresh Surveyor control status"):
                        controller.set_thruster_mode(10, 0)
                    self.wait_for(lambda: "IMU unavailable" in (runtime.snapshot()["telemetry_sources"]["imu"]["error"] or ""))
                for sock in (control, gps, rc):
                    sock.sendall.assert_not_called()
                self.assertTrue(all(not thread.is_alive() for thread in runtime.native_telemetry._threads))

    def test_pause_and_experiment_batch_admission_apply_to_native_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            manual = SurveyorRecorder(Path(tmp) / "manual.jsonl")
            batch = SurveyorRecorder(Path(tmp) / "batch.jsonl")
            manual.open()
            manual.set_recording(False)
            batch.open()
            batch.set_recording(True)
            manual.set_batch(batch)
            source = wire(GGA)
            streams = NativeTelemetryStreams(
                SurveyorEndpoints(host="127.0.0.1", telemetry_ports=(("gps", 8200),)), manual.record)
            try:
                with patch("socket.create_connection", return_value=source):
                    streams.start()
                    self.wait_for(lambda: streams.snapshot()["gps"]["sentences_received"] == 1)
                    streams.close()
            finally:
                streams.close()
                manual.set_batch(None)
                manual.close()
                batch.close()
            self.assertEqual(manual.output_path.read_text(), "")
            events = [json.loads(line) for line in batch.output_path.read_text().splitlines()]
            self.assertEqual(sum(event["event"] == "native_telemetry" for event in events), 1)
            self.assertEqual(sum(event["event"] == "native_stream_bytes" for event in events), 1)

    def test_operator_and_direct_gps_keep_separate_rates_in_all_batch_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            manual = SurveyorRecorder(Path(tmp) / 'manual.jsonl')
            batch = SurveyorRecorder(Path(tmp) / 'batch.jsonl')
            manual.open()
            manual.set_recording(False)
            batch.open()
            visualization = SurveyorVisualization(batch)
            batch.set_recording(True)
            manual.set_batch(batch)
            controller = SurveyorController(transport=ScriptedTransport(), recorder=manual)
            streams = NativeTelemetryStreams(SurveyorEndpoints(), controller._record)
            base = time.time_ns()
            try:
                controller.connect()
                for i in range(20):
                    stamp = base + i * 100_000_000
                    if i % 10 == 0:
                        with patch('boats.surveyor.backend.controller.vehicle_control.time.time_ns', return_value=stamp):
                            controller.accept_sentence(GGA.decode().strip())
                    streams._decode('gps', 'test-connection', GGA, bytearray(), stamp)
                manual.set_batch(None)
                manual.close()
                batch.close()
                visualization.close()
                self.assertEqual(manual.output_path.read_text(), '')
                events = [json.loads(line) for line in batch.output_path.read_text().splitlines()]
                operator = [e for e in events if e['event'] == 'telemetry']
                direct = [e for e in events if e['event'] == 'native_telemetry']
                self.assertEqual(len(operator), 2)
                self.assertEqual(len(direct), 20)  # Even identical fixes remain in the recording.
                for feed, interval in ((operator, 1_000_000_000), (direct, 100_000_000)):
                    self.assertEqual({b['data']['received_ns']-a['data']['received_ns']
                                      for a,b in zip(feed, feed[1:])}, {interval})
                with batch.output_path.with_suffix('.mcap').open('rb') as f:
                    counts = collections.Counter(channel.topic for _,channel,message in make_reader(f).iter_messages()
                                                 if json.loads(message.data)['data'].get('sentence_type') == 'GPGGA')
                self.assertEqual(counts['/surveyor/telemetry'], 2)
                self.assertEqual(counts['/surveyor/native/gps/native_telemetry'], 20)
                reader = RrdReader(batch.output_path.with_suffix('.rrd'))
                rows = collections.Counter()
                for chunk in reader.stream(store=reader.recordings()[0]):
                    rows[chunk.entity_path] += chunk.num_rows
                self.assertEqual(rows['/surveyor/GPGGA/latitude_deg'], 2)
                self.assertEqual(rows['/surveyor/native/gps/GPGGA/latitude_deg'], 20)
            finally:
                manual.set_batch(None)
                manual.close()
                batch.close()
                visualization.close()


if __name__ == "__main__":
    unittest.main()
