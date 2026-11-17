# Boat integrations

Each boat owns its controller, API implementation, protocol handling, input policy,
SDK, experiments, telemetry fields, recording adapters, and visualization defaults.
There is no shared vehicle-control interface to maintain across boats.

- [`heron/`](heron/README.md): implemented Heron integration.
- [`surveyor/`](surveyor/README.md): Surveyor connections, controller/runtime,
  event/media logging, standalone API/SDK, route missions, and sensor collection implemented;
  common native map/camera/control/recording workspace, boat-specific plot fields,
  joystick input and replay implemented. GPS waypoint motion experiments and a timed
  in-place spin case are available through the Surveyor SDK runner.

One app instance owns one boat and one backend. Backend HTTP ports and viewer
receiver ports are allocated independently. Launch Heron and Surveyor separately
for two independent windows, with no boat switching inside a window. Both use the
same saved Ethernet adapter with different IP settings; simultaneous hardware
connections require suitable separate network configuration/adapters.

Shared map rendering, basemap assets, geographic projection and tile handling live
outside these folders. Each boat owns its missions, locations, safety configuration,
field names, layout defaults and eventually its separately saved layout customizations.
There is no cross-instance map overlay yet.
