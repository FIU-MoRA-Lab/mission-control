"""Surveyor wire framing and decoding, independent of hardware and Heron."""
import socket
import unittest
from unittest.mock import Mock, patch

import requests

from boats.surveyor.backend.searobotics.network import SurveyorEndpoints
from boats.surveyor.backend.searobotics.telemetry import decode_sentence
from boats.surveyor.backend.searobotics.transport import SurveyorTransport
from boats.surveyor.backend.sensors import SurveyorSensors


def sentence(body):
    checksum = 0
    for byte in body.encode("ascii"):
        checksum ^= byte
    return f"${body}*{checksum:02X}"


class SurveyorTelemetryTests(unittest.TestCase):
    def test_live_sample_and_missing_attitude_value(self):
        message = decode_sentence("$PSEAA,-3.1,0.4,235.1,,35.1,-0.05,-0.01,-1.00,0.01*5A")
        self.assertEqual(message.values["heading_magnetic_deg"], 235.1)
        self.assertIsNone(message.values["heave"])
        self.assertEqual(message.values["acceleration_down_g"], -1)

    def test_live_standby_sample(self):
        message = decode_sentence("$PSEAD,L,0.0,0.0,0.0,,,2,1*22")
        self.assertEqual(message.values["control_mode"], "Standby")
        self.assertEqual(message.values["thrust_pct"], 0)
        self.assertEqual(message.values["link_operator_id"], 2)
        self.assertEqual(message.values["controlling_operator_id"], 1)
        self.assertFalse(message.values["link_has_control"])

    def test_primary_and_secondary_status_report_control_authority(self):
        for recipient, owner, expected in ((1,1,True),(2,2,True),(2,1,False),(1,2,False),(3,1,True),(3,2,False)):
            with self.subTest(recipient=recipient,owner=owner):
                message=decode_sentence(sentence(f"PSEAD,L,0,0,0,,,{recipient},{owner}"))
                self.assertEqual(message.values["link_has_control"],expected)
        self.assertIsNone(decode_sentence(sentence("PSEAD,L,0,0,0,")).values["link_has_control"])

    def test_default_endpoint_is_verified_primary_command_port(self):
        self.assertEqual(SurveyorEndpoints().port,8001)

    def test_fault_packets_preserve_codes_without_guessing_their_meaning(self):
        low=decode_sentence("$PSEAF,T,2*27")
        high=decode_sentence("$PSEAG,N*22")
        self.assertEqual(low.values["low_level_fault_codes"],"T")
        self.assertEqual(low.values["low_level_fault_version"],"2")
        self.assertEqual(high.values["supervisory_fault_codes"],"N")

    def test_fix_and_no_fix(self):
        valid = decode_sentence(sentence("GPGGA,120000,2545.000,N,08022.500,W,1,08,1,0,M,0,M,,"))
        self.assertAlmostEqual(valid.values["latitude_deg"], 25.75)
        self.assertAlmostEqual(valid.values["longitude_deg"], -80.375)
        state = dict(valid.values)
        state.update(decode_sentence("$GPGGA,,,,,,0,,,,M,,M,,*66").values)
        self.assertIsNone(state["latitude_deg"])
        self.assertIsNone(state["longitude_deg"])
        self.assertEqual(state["gps_fix_quality"], 0)

    def test_invalid_frames_and_payloads(self):
        for raw in ("$PSEAD,L,0,0,0*00", "PSEAD,L", "$PSEAD,L*GG",
                    sentence("PSEAA,1,2"), sentence("PSEAA,nan,0,0,0,0,0,0,0,0"),
                    sentence("GPGGA,,2560.00,N,08000.0,W,1"),
                    sentence("GPGGA,,2500.00,X,08000.0,W,1")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                decode_sentence(raw)

    def test_unknown_sentences_remain_available(self):
        message = decode_sentence(sentence("PSEAZ,28.3,,1.0"))
        self.assertEqual(message.fields, ("28.3", "", "1.0"))
        self.assertEqual(message.values, {"field_01": "28.3", "field_02": None, "field_03": "1.0"})


class SurveyorTransportTests(unittest.TestCase):
    def connect_mock(self, chunks, **kwargs):
        sock = Mock()
        sock.recv.side_effect = chunks
        with patch("socket.create_connection", return_value=sock):
            transport = SurveyorTransport(**kwargs).connect()
        self.addCleanup(transport.close)
        return transport, sock

    def test_split_and_coalesced_tcp_frames(self):
        transport, sock = self.connect_mock([b"$PSEA", b"D,L\r", b"\n\r\n$NEXT\r\n$LAST", b"\n"])
        self.assertEqual([transport.receive() for _ in range(3)], ["$PSEAD,L", "$NEXT", "$LAST"])
        sock.send.assert_not_called()
        sock.sendall.assert_not_called()

    def test_timeout_preserves_partial_frame(self):
        transport, _ = self.connect_mock([b"$PART", socket.timeout(), b"IAL\r\n"])
        with self.assertRaises(socket.timeout):
            transport.receive()
        self.assertEqual(transport.receive(), "$PARTIAL")

    def test_eof_does_not_publish_partial_frame(self):
        transport, sock = self.connect_mock([b"$PARTIAL", b""])
        with self.assertRaises(EOFError):
            transport.receive()
        sock.close.assert_called_once()

    def test_invalid_and_oversized_frames_close_connection(self):
        for chunks in ([b"12345"], [b"12345\n"], [b"\xff\n"]):
            with self.subTest(chunks=chunks):
                transport, sock = self.connect_mock(chunks, max_line_bytes=4)
                with self.assertRaises(ValueError):
                    transport.receive()
                sock.close.assert_called_once()

    def test_reconnect_discards_old_buffer(self):
        transport, _ = self.connect_mock([b"OLD\nSTALE\n"])
        self.assertEqual(transport.receive(), "OLD")
        transport.close()
        new_socket = Mock()
        new_socket.recv.return_value = b"NEW\n"
        with patch("socket.create_connection", return_value=new_socket):
            transport.connect()
        self.assertEqual(transport.receive(), "NEW")


class SurveyorSensorsTests(unittest.TestCase):
    def test_endpoint_overrides_and_response_formats(self):
        endpoints = SurveyorEndpoints(lidar_url="http://local/lidar", exo2_url="http://local/exo")
        with SurveyorSensors(endpoints) as client:
            response = Mock()
            response.json.return_value = [1.0, 2.0]
            response.text = "25.0 7.2\r\n"
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            with patch.object(client.session, "get", return_value=response) as get:
                self.assertEqual(client.get_lidar_data(), [1.0, 2.0])
                get.assert_called_with("http://local/lidar", timeout=3.0)
                self.assertEqual(client.get_exo2_data(), "25.0 7.2\r\n")
                get.assert_called_with("http://local/exo", timeout=3.0)
            self.assertFalse(client.session.trust_env)

    def test_failed_camera_response_is_closed(self):
        with SurveyorSensors() as client:
            response = Mock()
            response.raise_for_status.side_effect = requests.HTTPError("unavailable")
            with patch.object(client.session, "get", return_value=response), self.assertRaises(requests.HTTPError):
                client.open_camera_stream()
            response.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
