"""Inactive camera adapter template. No camera backend or view is registered.

Copy this file outside the templates directory and implement acquire_frame()
using the chosen camera SDK/transport. It must return an encoded JPEG and its
acquisition timestamp/clock (None, "unavailable" if unknown). Release device and
network resources in your implementation and handle reconnects there.

Then explicitly add the implemented file to your own sensor config:
    {"sensors": [{"id": "camera_front_v1",
      "command": ["python3", "-u", "/absolute/path/my_camera_adapter.py"],
      "metadata": {"schema": "encoded-image.v1", "frame": "camera_front"}}]}

Set MISSION_CONTROL_SENSORS to that config path, or pass --sensors to
mission-recorder. This template is never discovered or started automatically.
The existing generic recorder stores these base64 image bytes in MCAP/JSONL/RRD
and experiment recordings. Implement visualization separately when adding an
adapter: no image pane, camera controls, decoder, host, port or service is built
into the application. Keep samples under the generic producer's 8 MiB line limit.
"""
import base64
import json


def acquire_frame():
    """Return (jpeg_bytes, source_timestamp_ns, source_clock), or None at EOF.

    Implement device acquisition here. source_clock must be sensor_boot,
    sensor_unix (synchronized UTC), or unavailable with a None timestamp.
    """
    raise NotImplementedError("Implement a camera adapter before adding it to your sensor configuration")


def main():
    sequence = 0
    while True:
        frame = acquire_frame()
        if frame is None:
            return
        contents, timestamp_ns, clock = frame
        sample = {"data": {"blob": base64.b64encode(contents).decode("ascii"),
                           "encoding": "base64", "media_type": "image/jpeg", "sequence": sequence}}
        if timestamp_ns is not None:
            sample.update(timestamp_ns=timestamp_ns, clock=clock)
        print(json.dumps(sample, allow_nan=False), flush=True)
        sequence += 1


if __name__ == "__main__":
    main()
