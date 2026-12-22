---
title: Commands and configuration
description: Find the right entry point, connection file and output directory.
---

| Task | Run from the checkout |
|---|---|
| [Install or update onboard software](../../start/ros/#install-mission-control-on-the-boat) | `uv run mission-control --boat heron deploy` |
| Offline viewer | `uv run mission-control --demo` |
| Discover experiments | `uv run mission-control run boats/bluerobotics/experiments/motion_timed --list` |
| Offline batch | `uv run python -m boats.bluerobotics.backend.batch experiments/straight.py` |
| Standalone Surveyor observer | `uv run python -m boats.surveyor.backend.bridge` |
| Check inventory | `uv run mission-fleet plan` |
| Check one service | `uv run mission-fleet --only boat_a status` |
| Capture sensors | `uv run mission-recorder --sensor-only --sensors sensors.json --duration 5` |

## External shell settings

Set variables before starting Python. The embedded Terminal sets the profile and connection file automatically.

| Variable | Default or effect |
|---|---|
| `MISSION_CONTROL_BOAT` | Desktop selection for the shared SDK, also settable in an external shell |
| `MISSION_CONTROL_VEHICLE_PROFILE` | `heron` or set to `blueboat` |
| `MISSION_CONTROL_ENDPOINT_FILE` | `state/<profile>/.mission-control/connection.json` |
| `SURVEYOR_ENDPOINT_FILE` | `boats/surveyor/.mission-control/connection.json` |
| `MISSION_CONTROL_DATA_DIR` | Checkout root for generated state |
| `MISSION_CONTROL_LOG_DIR` | Overrides the log directory, normally `logs/<profile>` for MAVLink |
| `MISSION_CONTROL_SENSORS` | Sensor configuration file loaded at startup |
