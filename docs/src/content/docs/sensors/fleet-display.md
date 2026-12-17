---
title: Display fleet readings
description: Feed a received boat stream into the desktop recorder and plots.
---

First [verify the shore export](../../fleet/readings/). Save this local configuration as `shore.json` in the checkout, replacing the absolute paths with the checkout interpreter and installed shore configuration.

```json
{
  "sensors": [{
    "id": "boat_a_water_v1",
    "command": [
      "/absolute/path/mission-control/.venv/bin/python", "-m", "backend.fleet",
      "--config", "/Users/operator/.local/share/mission-fleet/boats/current/node.json",
      "export", "--origin", "boat_a", "--stream", "/sensors/water_v1",
      "--sensor-jsonl", "--follow"
    ],
    "metadata": {"schema": "water.v1", "units": {"temperature": "degC"}}
  }]
}
```

The exporter projects the selected stream into producer JSON lines. Copy units and schema into the local config because this view carries only data and source time. The origin in the local ID separates identical sensors on different boats.

```sh
MISSION_CONTROL_SENSORS="$PWD/shore.json" uv run mission-control --boat heron --demo
```

Open **Recordings & layers** and select `temperature` from `/sensors/boat_a_water_v1`. Check `mc.state()["sensors"]` for a growing sample count.

By default the exporter replays history before following new rows. To resume after local journal index 425, add `"--after", "425"` to the command array. Get the index from the full export on this same node. Backfilled readings may be old even when they just arrived. Use live vehicle telemetry for control.
