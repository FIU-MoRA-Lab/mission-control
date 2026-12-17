---
title: Add a sensor
description: Write a JSON Lines producer and verify its readings without a boat.
---

## Produce one reading per line

Save this synthetic temperature source as `water.py` in the checkout. Replace the sample dictionary with your device readings when ready and remove the synthetic flag.

```python
import json
import time

while True:
    sample = {"temperature": 21.5, "synthetic": True}
    print(json.dumps({"data": sample}, allow_nan=False), flush=True)
    time.sleep(1)
```

Run `uv run python water.py` and check for one line per second. Stop with Ctrl+C. Send diagnostics to stderr. The producer controls the sampling rate.

## Register the producer

Save this as `sensors.json` in the same directory. Commands are argument arrays executed without a shell. Use absolute paths if the working directory differs.

```json
{
  "sensors": [{
    "id": "water_v1",
    "command": ["python3", "-u", "water.py"],
    "metadata": {"schema": "water.v1", "units": {"temperature": "degC"}}
  }]
}
```

Use a unique ID of 1–64 letters, digits, underscores or hyphens starting with a letter or digit. Change the ID and schema when units or meanings change. Each `data` value must be a JSON object with finite numbers.

If you know acquisition time, supply both `timestamp_ns` and `clock` alongside `data`. Use nonnegative integer nanoseconds with `sensor_boot` for device uptime or `sensor_unix` for synchronized UTC. Otherwise omit both. Arrival time is recorded separately.

## Verify capture

```sh
uv run mission-recorder --sensors sensors.json --sensor-only --duration 5 --formats jsonl
```

Check the printed output file for `water_v1` and its temperature. Omitting `--formats` enables MCAP, JSONL and RRD. To plot the stream in Heron or BlueBoat, launch with the configuration loaded.

```sh
MISSION_CONTROL_SENSORS="$PWD/sensors.json" uv run mission-control --demo
```

Look for `temperature` under `/sensors/water_v1` in **Recordings & layers**. Select **Record** and then **Pause & Save** to keep a session. Surveyor uses its [own sensor service](../../sdk/surveyor/). For distributed collection, [register the same producer on a fleet node](../../fleet/readings/).

## Write directly from Python

If your process already owns an open `SessionRecorder`, call `recorder.log_sensor("water_v1", {"temperature": 21.5}, metadata={"units": {"temperature": "degC"}})`. This writes to that recording only. Check `recorder.errors` after closing.
