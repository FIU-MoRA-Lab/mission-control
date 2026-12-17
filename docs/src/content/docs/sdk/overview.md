---
title: Mission Control Python SDK
description: Connect to Surveyor, Heron, or BlueBoat and use the shared waypoint commands.
---

Open the [UI](../../start/ui/) and select **Terminal**. Import `MissionControl` and `Waypoint` from `backend.sdk`. Calling `MissionControl.connect()` in that terminal selects the window's backend. In an external shell, pass `boat="surveyor"`, `boat="heron"`, or `boat="blueboat"`, or pass the backend's connection file as `endpoint_file`. The default outside the terminal is the selected MAVLink profile, normally Heron. Keep connection files private because they contain a bearer token.

| | [Heron and BlueBoat](../bluerobotics/) | [Surveyor](../surveyor/) |
|---|---|---|
| Waypoint movement | `speed_mps`, default 1 m/s | `throttle_pct`, default 20%, and a required `recovery_point` |
| Input | normalized axes or left/right | integer thrust and differential percentages |
| Execution | simulation by default, explicit live mode | connected controller |
| Recording | `mc.record(name)` or automatic batch | `mc.recording_batch(label)` |

Start with `mc.state()` to inspect telemetry. Acquire exclusive control only for the part of your script that moves the boat. Leaving a control context releases ownership. A state read never extends a command lifetime.

## Edit the map draft

Use `mc.routes.get()` to read the draft, `mc.routes.set(points)` to replace it, or `mc.routes.move(index, point)` to reposition a point. Indices start at zero. Pass `Waypoint(lat, lon)` in decimal degrees. Draft edits send no movement commands. Surveyor draft editing requires the desktop workspace backend. Heron and BlueBoat also support draft editing on the headless batch backend.

## Move through waypoints

Inside `with mc.control() as drive:`, call `drive.go_to(point, ...)` for one destination or `drive.follow_waypoints(points, ...)` for an ordered sequence. Both calls block until completion and raise if movement fails. Supply `arrival_radius_m` in metres and `timeout_s` in seconds to override the defaults of 1 m and 180 s. The timeout applies to route execution. Surveyor waits for upload separately before starting it.

On Heron and BlueBoat, each leg uses MANUAL feedback and requests neutral on arrival. Simulation is the default. Live execution requires confirmed MANUAL and arming. Waypoint movement requires GPS and is unavailable in no-GPS motor test mode. On Surveyor, the SDK uploads and runs a native route and renews the control lease while waiting. Surveyor requires a command-enabled backend with controller authority and fresh GPS.

The boat-specific SDK imports remain available for native features such as Surveyor's separate route upload and start, and Heron's AUTO navigation.

For repeatable Heron and BlueBoat experiments, [code mode](../../start/code-mode/) supplies the client and handles recording. For interactive work, save the examples as Python files and run `uv run python filename.py` from the repository root.
