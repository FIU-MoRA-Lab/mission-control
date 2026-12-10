# Boat integrations

- [`bluerobotics/`](bluerobotics/README.md): shared Raspberry Pi / Navigator /
  ArduRover implementation for Heron and BlueBoat. Owns the controller, API, SDK,
  native UI, telemetry, recording, experiments, services and perception tools.
- [`heron/`](heron/README.md): Heron settings and documentation only.
- [`blueboat/`](blueboat/README.md): BlueBoat settings and documentation only.
- [`surveyor/`](surveyor/README.md): independent SeaRobotics controller, protocol,
  API/SDK, experiments and sensor integration.

One app instance owns one boat and one backend. Select `--boat heron`,
`--boat blueboat` or `--boat surveyor`; there is no boat switching inside a window.
Heron and BlueBoat use identical code with independent settings. Surveyor keeps
its own protocol implementation and uses the common native workspace and utilities.

Map rendering, basemap assets, projection, tile handling and HTTP transport remain
outside the integrations. Blue Robotics generated state lives in `state/<boat>/`,
with recordings in `logs/<boat>/`. Heron and BlueBoat folders contain settings and
docs, never implementation or runtime output.

Default Heron and BlueBoat network addresses and UDP port overlap. Use one live
boat at a time, or configure distinct networks and endpoints. Backend HTTP ports
and viewer receiver ports are allocated independently. No cross-instance map
overlay is implemented.
