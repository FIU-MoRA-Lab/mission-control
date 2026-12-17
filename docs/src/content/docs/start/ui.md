---
title: Run the UI
description: Launch the native workspace for Heron, BlueBoat, or Surveyor and use its terminal and recordings.
---

## Choose a boat

Run from the repository root:

```sh
# Offline workspace; skips boat network configuration.
uv run mission-control --boat heron --demo

# Live MAVLink boats.
uv run mission-control --boat heron
uv run mission-control --boat blueboat

# Live SeaRobotics Surveyor.
uv run mission-control --boat surveyor
```

Heron is the default when `--boat` is omitted. Each app instance operates one boat. Live launches run the selected boat's network setup before opening the viewer. On macOS this may prompt for administrator credentials to set the Ethernet address. If setup fails, the launcher exits.

| Profile | Ground station IP | Vehicle / controller | Transport |
| --- | --- | --- | --- |
| Heron | `192.168.2.1/24` | `192.168.2.2` | MAVLink, default `udpin:0.0.0.0:14550` |
| BlueBoat | `192.168.2.1/24` | `192.168.2.2` | MAVLink, default `udpin:0.0.0.0:14550` |
| Surveyor | `192.168.0.200/24` | `192.168.0.50:8001` | SeaRobotics operator connection |

Heron/BlueBoat settings live in `boats/bluerobotics/settings/<profile>/vehicle.toml`. Surveyor defaults live in `boats/surveyor/backend/searobotics/network.py`.

## Launch options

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

## Use the workspace

The workspace combines the Rerun map and plots with boat controls. Inspect connection health and confirmed boat state before acquiring live control. Heron/BlueBoat SDK movement requires confirmed MANUAL mode and arming; see [the SDK guide](../../sdk/bluerobotics/).

The top bar exposes **Record**, **Pause**, and **Pause & Save**. Live display can continue while disk recording is paused. **Pause & Save** closes and publishes the current files. Starting Record again after saving creates a new session.

Use **Recordings & layers** to load recordings and inspect available fields. Replayed readings are observations; replay does not issue boat commands. Live vehicle state remains available alongside replay.

## Open the embedded terminal

Select **Terminal** in the top bar. It opens a persistent local shell at the repository root, using the app's Python environment and a private descriptor for this window's backend.

Inspect state for the boat in this window with the shared SDK.

```sh
python -c 'from backend.sdk import MissionControl; mc = MissionControl.connect(); print(mc.state()); mc.close()'
```

The terminal automatically sets the selected boat profile and endpoint variable. In an external shell, select them explicitly when needed; see [commands and configuration](../../reference/commands/).

`Ctrl+C` interrupts terminal commands. `Ctrl/Cmd` + `+` or `−` changes terminal font size. **Esc activates the app's kill switch**, including while the terminal is focused. Quit through the Mission Control window so it can run its shutdown flow.

Next: [run an experiment against this window](../code-mode/#attach-to-an-open-window).
