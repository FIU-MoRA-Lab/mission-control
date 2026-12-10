# Blue Robotics

Shared implementation for Heron and BlueBoat: Raspberry Pi, Navigator and
ArduRover/MAVLink. Both boats use the same controller, HTTP API, Python SDK,
recorders, native UI, experiments, perception tools and onboard service scripts.
The boat folders contain only settings and documentation; there are no Python
modules or compatibility aliases under `boats.heron` or `boats.blueboat`.

```sh
uv run mission-control --boat heron --demo
uv run mission-control --boat blueboat --demo
uv run mission-control --boat blueboat
uv run mission-control --boat heron run boats/bluerobotics/experiments/motion/ --mode simulation
```

Use the shared SDK:

```python
from boats.bluerobotics.backend.sdk import MissionControl, Waypoint

with MissionControl.connect(mode="simulation") as mc:
    print(mc.state())
```

`--boat` selects the process profile and propagates it to child processes. For a
direct module or SDK script, select it before importing the implementation:

```sh
MISSION_CONTROL_VEHICLE_PROFILE=blueboat uv run python your_script.py
MISSION_CONTROL_VEHICLE_PROFILE=heron uv run python -m boats.bluerobotics.backend.mavlink.network --dry-run
```

Heron is the default profile. A process owns one profile for its entire lifetime.
All former `boats.heron.*` imports and module commands must use
`boats.bluerobotics.*`; there is no fallback to the old package.

## Organization

| Directory | Responsibility |
| --- | --- |
| `backend/controller/`, `backend/control/` | Actions, missions, control and safety policy |
| `backend/mavlink/`, `backend/input/` | Protocol, telemetry and input handling |
| `backend/bridge/` | Shared API startup and controller/viewer composition |
| `backend/sdk/`, `backend/batch.py` | Python API and experiment runner |
| `backend/logger/`, `backend/recordings/`, `backend/analysis/` | Recording, decoding and analysis |
| `backend/camera.py`, `backend/camera_service.py` | Optional camera integration and deployment |
| `visualization/` | Rerun logging, field catalogs, presets, replay and blueprints |
| `frontend/` | Shared Rust state, bridge, controls, plots and layout |
| `experiments/` | Shared runnable experiment implementations |
| `services/` | Onboard scripts and isolated perception training environment |
| `profile.py`, `paths.py` | Profile loading, resources and generated-data paths |

Shared map renderers and basemap assets remain in the top-level `frontend/`,
`backend/mapping/` and `assets/` directories. Surveyor retains its own controller,
protocol and SDK, and imports shared utilities from their new Blue Robotics paths.

## Settings and generated files

Each boat owns an independent `boats/<boat>/settings/` directory:

- `vehicle.toml`: network, adapter, MAVLink and optional camera defaults.
- `fiu_lake.geojson`: safety geometry, initially the existing FIU lake geometry.
- `experiments/corridor.json`: coordinates and transit settings for motion cases.

See [Heron](../heron/README.md) and [BlueBoat](../blueboat/README.md).
Geometry and experiment settings are copied as independent configuration data;
changing one boat's settings never changes the other boat's settings.

Generated state goes to `state/<boat>/`, including `.mission-control/` discovery,
run indexes and thruster baselines. New recordings go to `logs/<boat>/`.
`MISSION_CONTROL_DATA_DIR` relocates these roots; `MISSION_CONTROL_LOG_DIR` and
`MISSION_CONTROL_ENDPOINT_FILE` explicitly override their respective locations.
`MISSION_CONTROL_CACHE_DIR` controls the shared imagery cache. Legacy `HERON_*`
and `BLUEBOAT_LOG_DIR` overrides are not supported.

Existing local Heron calibration and run indexes were moved to
`state/heron/.mission-control/` during this refactor. No runtime migration or
old-path lookup is provided. Existing recordings retain their original paths.

Heron and BlueBoat have the same default host/vehicle IPs and MAVLink port.
Connect one at a time with these settings. Simultaneous live operation needs
separate subnets, UDP ports and corresponding BlueOS forwarding settings.

## Thruster balancing

Disarm, select **Read vehicle limits**, adjust the left/right limits, select
**Apply limits**, and wait for vehicle confirmation. **Restore 100%** restores
the original output ranges saved for that vehicle connection. Limits persist on
the autopilot and affect joystick and live experiments; simulation is unaffected.

Supported output mapping is ArduPilot Normal PWM motors on outputs 1 and 3,
assigned to Throttle Left/Right in either order. Verify physical wiring and
configuration on each boat. The sliders scale PWM travel around neutral, not RPM
or measured thrust. Keep the weaker motor at 100% and reduce the stronger side.

Baselines are saved under `state/<boat>/.mission-control/thruster-limits-*.json`,
scoped to endpoint, system and component. Keep those files and use the same
connection address. External mapping/calibration changes are rejected until
reconciled with the baseline. Parameter writes require fresh echoes and readback;
a failed write may have partially reached the vehicle. Read again, then apply
both limits or restore 100%. Each experiment includes the latest confirmed limit
snapshot and confirmation time; read the limits after restarting the backend.
