# Heron settings

Heron uses the shared [Blue Robotics implementation](../bluerobotics/README.md).
This folder contains only Heron configuration and documentation.

```sh
uv run mission-control --boat heron
uv run mission-control --boat heron --demo
uv run mission-control --boat heron run boats/bluerobotics/experiments/motion/ --mode simulation
```

Heron is the default when `--boat` is omitted. Python callers use
`from boats.bluerobotics.backend.sdk import MissionControl, Waypoint`.

| File | Responsibility |
| --- | --- |
| [`settings/vehicle.toml`](settings/vehicle.toml) | Network, saved adapter, MAVLink and optional camera defaults |
| [`settings/fiu_lake.geojson`](settings/fiu_lake.geojson) | Heron safety geometry |
| [`settings/experiments/corridor.json`](settings/experiments/corridor.json) | Heron motion experiment coordinates and transit settings |
| [`NETWORK.md`](NETWORK.md) | Saved Ethernet configuration and restoration |

Generated state lives in `state/heron/`, including calibration and discovery in
`state/heron/.mission-control/`. Recordings default to `logs/heron/`.
Set `MISSION_CONTROL_DATA_DIR` to relocate these roots, or use the explicit
`MISSION_CONTROL_LOG_DIR` and `MISSION_CONTROL_ENDPOINT_FILE` overrides.

All controller, SDK, frontend, experiments, services and perception training code
now lives in `boats/bluerobotics/`. Old Heron imports and module commands are
removed. See the shared guide for [thruster balancing](../bluerobotics/README.md#thruster-balancing).
