# BlueBoat settings

BlueBoat uses the shared [Blue Robotics implementation](../bluerobotics/README.md),
including its controller, API, Python SDK, UI, experiments and onboard tools.
This folder contains only BlueBoat configuration and documentation.

```sh
uv run mission-control --boat blueboat --demo
uv run mission-control --boat blueboat
uv run mission-control --boat blueboat run boats/bluerobotics/experiments/motion/ --mode simulation
```

For a live connection, power on the boat and BaseStation, connect the BaseStation
to the computer with a USB-C data cable, then run
`uv run mission-control --boat blueboat`. The `--boat blueboat` flag automatically
configures the wired adapter to `192.168.2.1/24` before starting the app; no manual
System Settings changes are required. On macOS, approve the administrator prompt
if the address needs changing. Setup failure stops startup. `--demo` skips network
setup entirely.

| File | Responsibility |
| --- | --- |
| [`settings/vehicle.toml`](settings/vehicle.toml) | BaseStation network, saved adapter, MAVLink and optional camera defaults |
| [`settings/fiu_lake.geojson`](settings/fiu_lake.geojson) | BlueBoat safety geometry |
| [`settings/experiments/corridor.json`](settings/experiments/corridor.json) | BlueBoat motion experiment coordinates and transit settings |

The saved adapter MAC is the adapter observed on December 10, 2026; device and
service names are discovered. Network defaults follow
[Blue Robotics' setup guide](https://bluerobotics.com/learn/blueboat-software-setup/):
computer `192.168.2.1/24`, BaseStation `192.168.2.3`, Pi/BlueOS `192.168.2.2`,
and boat radio `192.168.2.4`. Configure BlueOS to send MAVLink UDP to
`192.168.2.1:14550`. BaseStation connectivity alone does not confirm telemetry.
Wait for **ONLINE** in Mission Control to confirm receipt of a vehicle heartbeat.
The optional camera URL assumes a Pi service configured separately; it is not a
verified BlueOS video endpoint.

Geometry and experiment coordinates start with the FIU defaults but are independent
BlueBoat settings. Edit them for the operating location and verify motor mapping
and physical calibration before live operation. Heron calibration is never reused.

Generated state lives in `state/blueboat/`, with discovery and calibration in
`state/blueboat/.mission-control/`. Recordings default to `logs/blueboat/`.
`MISSION_CONTROL_DATA_DIR` relocates these roots. Use `MISSION_CONTROL_LOG_DIR`
and `MISSION_CONTROL_ENDPOINT_FILE` for explicit per-instance overrides.

For a standalone SDK script, select the profile before importing code:

```sh
MISSION_CONTROL_VEHICLE_PROFILE=blueboat uv run python your_script.py
```

```python
from boats.bluerobotics.backend.sdk import MissionControl, Waypoint
```

Normal app and experiment launches set the profile automatically. Use one live
boat at a time with the default IPs and UDP port; simultaneous operation requires
separate networks, ports and BlueOS endpoint configuration.
