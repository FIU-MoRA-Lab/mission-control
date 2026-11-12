# Heron

Run from the repository root:

```sh
uv run mission-control --boat heron
uv run mission-control --boat heron --demo
uv run mission-control --boat heron run boats/heron/experiments/motion/ --mode simulation
uv run mission-control --boat heron run boats/heron/experiments/motion/ --attach --mode simulation
```

`heron` is the default when `--boat` is omitted. This integration is independent of
the sibling Heron repository; Mission Control does not import code from it.

See [connection and restore settings](NETWORK.md) for Heron's saved Ethernet
configuration and the command to restore it after switching boats.

| Directory | Responsibility |
| --- | --- |
| `backend/controller/`, `backend/control/` | Vehicle actions, missions, control and safety policy |
| `backend/mavlink/`, `backend/input/` | Heron protocol, telemetry and input handling |
| `backend/bridge/` | Managed Heron API startup and controller/viewer composition |
| `backend/sdk/`, `backend/batch.py` | Explicit Heron Python API and experiment runner |
| `backend/logger/`, `backend/recordings/`, `backend/analysis/` | Heron recording formats, decoding and analysis |
| `backend/camera.py`, `backend/camera_service.py` | Heron camera integration and deployment helper |
| `visualization/` | Rerun logging, field catalogs, presets, replay and default blueprints |
| `frontend/` | Heron app state, bridge worker, controls, plots and panel layout |
| `experiments/` | Heron experiment scripts and their settings |
| `services/perception/` | Independent perception training environment, datasets and model outputs |
| `config/` | Heron locations and safety geometry |
| `paths.py` | Heron resource and generated-data paths |

Python callers import explicitly:

```python
from boats.heron.backend.sdk import MissionControl, Waypoint
```

The native Rust sources compile into the existing `frontend/Cargo.toml` binary
through explicit module paths. Shared map controls and renderers stay in `frontend/`.
Heron's existing map presets and layout-saving behavior are preserved.

Future default session recordings go to `logs/heron/`. Connection discovery, run
indexes, and other generated state are scoped beneath `boats/heron/.mission-control/`.
`MISSION_CONTROL_DATA_DIR` relocates the data root; Heron state is then scoped under
`<root>/boats/heron/`, with session logs in `<root>/logs/heron/`.
Explicit `MISSION_CONTROL_LOG_DIR`, `HERON_LOG_DIR`, and endpoint-file overrides keep
their exact paths. Use distinct overrides when running independent instances.

## Balancing the thrusters

In the Joystick panel, disarm and select **Read vehicle limits**. Keep the weaker
thruster at 100%, reduce the stronger side with its **Left limit** or **Right limit**
slider, then select **Apply limits** and wait for vehicle confirmation. Re-arm for
each test run. **Restore 100%** restores both original output ranges.

These sliders scale each motor's PWM range around its unchanged neutral in both
forward and reverse. They affect live joystick and experiment commands through
the autopilot's output configuration; they do not change simulation dynamics.
Percentages measure configured PWM travel, not RPM or thrust. Currently supported:
ArduPilot Normal PWM motors with outputs 1 and 3 assigned to Throttle Left/Right
(either order). Physical wiring must match those assignments.

Changes persist on the autopilot, including after closing the app. Original
calibration and recovery information are saved under
`boats/heron/.mission-control/thruster-limits-*.json`, scoped to the connection,
system and component. Keep that file to retain the original meaning of 100%.
Use the same connection address when returning to the boat. On first use with a
new connection, the current vehicle ranges become its baseline. External changes
to output mapping/calibration are rejected; reconcile them against the saved
baseline before using the sliders again. Do not reuse a connection's saved
baseline for a different boat.

Application waits for fresh parameter echoes and a full readback. Failed or lost
replies leave an explicit unconfirmed state; some writes may already have reached
the vehicle. Read again, then apply both limits or restore 100%. Each experiment
manifest includes the latest confirmed limit snapshot and its confirmation time;
read the vehicle limits before recording on a restarted backend.

Existing logs and saved missions have not been migrated. Load old recordings by
path and import existing mission files explicitly. Boat identity metadata and
recording autodetection are deferred; this refactor keeps existing recording schemas.
