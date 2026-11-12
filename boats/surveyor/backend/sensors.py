"""HTTP sensor endpoints; no onboard installation or service startup side effects."""
from importlib.resources import files
import json
import math
import time

import requests

from .searobotics.network import SurveyorEndpoints

PARAMETERS = json.loads(files("boats.surveyor.backend").joinpath("exo2_parameters.json").read_text())


def response_chunks(response, *, stop=None):
    """Read available bytes without waiting to fill an iter_content chunk.

    Checking between read1 calls also lets deadlines/stop events interrupt a
    peer that trickles bytes without ever triggering the socket read timeout.
    """
    while stop is None or not stop.is_set():
        try:
            chunk = response.raw.read1(65536, decode_content=True)
        except Exception as exc:
            # Raw urllib3 stream errors do not use requests' exception hierarchy.
            raise requests.ConnectionError(f"Sensor stream read failed: {exc}") from exc
        if not chunk:
            break
        yield chunk


def decode_exo2(parameter_text, data_text):
    tokens = parameter_text.split()
    if not 1 <= len(tokens) <= 256 or any(not token.isdecimal() for token in tokens):
        raise ValueError("EXO2 para response must contain ordered numeric parameter codes")
    codes = [int(token) for token in tokens]
    raw_values = data_text.split()
    if len(codes) != len(raw_values):
        raise ValueError("EXO2 parameter count does not match the measurement count")
    readings = []
    for code, token in zip(codes, raw_values):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("EXO2 returned a non-finite measurement")
        definition = PARAMETERS.get(str(code), dict(name=f"EXO2 parameter {code}", unit=None))
        readings.append(dict(code=code, value=value, raw_value=token,
                             known=str(code) in PARAMETERS, **definition))
    return dict(readings=readings, parameter_codes=codes, raw=data_text,
                raw_parameters=parameter_text, metadata_source="legacy_reference",
                onboard_timestamp_ns=None)


def decode_lidar(payload):
    if not isinstance(payload, list) or len(payload) != 360:
        raise ValueError("Expected a 360-element lidar distance vector")
    distances = []
    for value in payload:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError("Lidar distances must be finite, nonnegative metres")
        distances.append(float(value) if value > 0 else None)
    return dict(distances_m=distances, raw_distances_m=payload, angles_deg=list(range(360)),
                valid_returns=sum(value is not None for value in distances),
                coordinate_frame="sensor", mounting_verified=False, onboard_timestamp_ns=None)


class SurveyorSensors:
    def __init__(self, endpoints=None, *, timeout=3.0):
        self.endpoints = endpoints or SurveyorEndpoints()
        self.timeout = timeout
        self.session = requests.Session()
        # Boat LAN requests must stay local even when HTTP proxies are configured.
        self.session.trust_env = False

    def _json(self, url):
        with self.session.get(url, timeout=self.timeout) as response:
            response.raise_for_status()
            return response.json()

    def get_lidar_data(self):
        return self._json(self.endpoints.lidar_url)

    def get_exo2_data(self):
        """Return raw sonde text from the legacy EXO2 HTTP server."""
        with self.session.get(self.endpoints.exo2_url, timeout=self.timeout) as response:
            response.raise_for_status()
            return response.text

    def _bounded_text(self, method, url, *, data=None, limit=65536):
        """Read one bounded response; HTTP redirects never leave the boat endpoint."""
        deadline = time.monotonic() + self.timeout * 2
        with self.session.request(method, url, data=data, timeout=self.timeout,
                                  stream=True, allow_redirects=False) as response:
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError(f"Unexpected sensor HTTP status {response.status_code}")
            body = bytearray()
            for chunk in response_chunks(response):
                body.extend(chunk)
                if len(body) > limit or time.monotonic() >= deadline:
                    raise ValueError("Sensor response exceeded size/time budget")
            return body.decode("utf-8").strip(), response.headers.get("Content-Type", "")

    @staticmethod
    def _unwrap(text, content_type, field):
        if "json" in content_type.lower():
            payload = json.loads(text)
            if not isinstance(payload, dict) or not isinstance(payload.get(field), str):
                raise ValueError(f"Expected EXO2 JSON {field} text")
            return payload[field]
        return text

    def read_lidar(self):
        text, _ = self._bounded_text("GET", self.endpoints.lidar_url)
        return decode_lidar(json.loads(text))

    def read_exo2(self):
        # para is read-only sonde discovery, not init/configuration. Query it
        # for each sample so a changed channel order cannot silently relabel data.
        parameters, kind = self._bounded_text("POST", self.endpoints.exo2_url, data=b"para")
        parameters = self._unwrap(parameters, kind, "response")
        data, kind = self._bounded_text("GET", self.endpoints.exo2_url)
        return decode_exo2(parameters, self._unwrap(data, kind, "data"))

    def open_camera_stream(self):
        """Return a streaming MJPEG response; caller must close it after use."""
        response = self.session.get(self.endpoints.camera_url, timeout=self.timeout, stream=True, allow_redirects=False)
        try:
            response.raise_for_status()
        except Exception:
            response.close()
            raise
        return response

    def close(self):
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
