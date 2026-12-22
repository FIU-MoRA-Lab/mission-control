---
title: Use the window
description: Launch the native workspace for Heron, BlueBoat, or Surveyor and use its terminal and recordings.
---

Open the window using [Direct](../direct/) or [ROS](../ros/). Check the status area for the connection type. Each window operates one boat.

## Use the workspace

Check the boat’s location on the map and look for recent readings in the plots. Before driving, follow the checks for [Heron or BlueBoat](../../boats/bluerobotics/#before-you-drive) or [Surveyor](../../boats/surveyor/#before-you-drive).

Use **Record** to start and **Pause & Save** to finish. GPS keeps updating while recording is paused. Direct saves on your laptop. ROS saves on the boat.

BlueBoat streams live MAVLink telemetry to the ground station and records it automatically onboard. Use **Download recordings** to copy telemetry to your computer. Separate ROS sensor streams stay onboard unless you enable sharing for each topic.

Open **Recordings & layers** to compare a saved trip with live data. Replaying a trip won’t send commands to the boat.

## Open the embedded terminal

Select **Terminal** in the top bar. It opens in the Mission Control folder and already knows which boat you selected.

Paste this command to print the latest boat data.

```sh
python -c 'from backend.sdk import MissionControl; mc = MissionControl.connect(); print(mc.state()); mc.close()'
```

If you prefer a separate terminal, [choose your boat and connection](../../sdk/overview/#run-it-from-shore) in the launch command.

`Ctrl+C` interrupts terminal commands. `Ctrl/Cmd` + `+` or `−` changes terminal font size. **Esc activates the app's kill switch**, including while the terminal is focused. Quit through the Mission Control window so it can run its shutdown flow.

Continue to [read GPS and record with Python](../../sdk/overview/).

## Extra launch options for Direct

```sh
# Override the MAVLink connection.
uv run mission-control --boat heron --connection udpin:0.0.0.0:14550

# Open Heron's map with an initial waypoint file.
uv run mission-control --boat heron --mission-file /absolute/path/route.geojson

# Start Surveyor without camera, LiDAR, and EXO2 workers.
uv run mission-control --boat surveyor --no-sensors

# Open an existing recording in an offline Heron workspace.
uv run mission-control --boat heron --demo --recording /absolute/path/session.mcap
```

`--host HOST`, `--port PORT`, and `--log PATH` are Surveyor options. Overriding the controller host does not change the launcher's network setup or sensor endpoints. `--fiu-root PATH` selects a local basemap directory. Run `uv run mission-control --help` for the native CLI summary.
