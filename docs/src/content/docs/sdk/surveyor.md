---
title: Surveyor SDK
description: Observe Surveyor sensors, manage control leases and upload routes.
---

## Inspect telemetry

Launch `uv run mission-control --boat surveyor` or use `uv run python -m boats.surveyor.backend.bridge` for a standalone backend with vehicle commands disabled by default. Run this script in a second shell.

```python
from backend.sdk import MissionControl

with MissionControl.connect(boat="surveyor") as mc:
    print(mc.navigation())
    for name, sensor in mc.sensors().items():
        print(name, sensor["status"])
```

`mc.state()` uses direct GPS on port 8200. If it goes stale, check `gps_ready`. Use `mc.state(gps_source="operator")` to explicitly inspect operator GPS. The cached sensor service covers camera, LiDAR and EXO2. `mc.camera_frame()` returns a fresh JPEG with `acquired_ns` and `sequence` or raises an error when unavailable.

## Record a live movement

:::caution
This example requests real motion from a command-enabled Surveyor. Check the heading and clear the route before running it.
:::

```python
from backend.sdk import MissionControl

with MissionControl.connect(boat="surveyor") as mc:
    with mc.recording_batch("heading-test"):
        with mc.control(label="heading-test") as drive:
            drive.move(heading_deg=90, speed_knots=1.0, duration_s=3)
```

The controller needs fresh GPS for speed mode. To hold heading with fixed thrust, replace `speed_knots` with `thrust_pct=20`. Use integer magnetic headings and integer percentages. For direct thrust, use `drive.hold(3, thrust_pct=20, thrust_diff_pct=0)`.

`move` and `hold` refresh at 20 Hz by default and request standby afterward. For individual `drive.set(...)` calls, send another target or call `drive.renew()` before `drive.lease_s` elapses. There is no background heartbeat. `drive.stop()` requests standby while retaining ownership. `mc.stop()` revokes ownership and latches the global stop.

## Upload and start a route

For a blocking movement, call `drive.go_to(point, recovery_point=recovery)` or `drive.follow_waypoints(points, recovery_point=recovery, throttle_pct=20)` inside the control context. Use `Waypoint(lat, lon)` from `backend.sdk` for both destinations and recovery. These calls wait for transmission before starting and renew the lease until the mission finishes.

Use the native mission handle when you need to upload, inspect, and start separately.

Load `Route.from_file("route.json")` using `Route` from the Surveyor SDK. Include 1–256 waypoints and a recovery point. CSV files need latitude and longitude columns and a separate `recovery_point=Waypoint(latitude, longitude)` argument. GeoJSON coordinates use longitude first.

Inside the control context, call `mission = drive.upload_route(route)` and `mission.wait_until_uploaded()`. Upload completion means the sender finished transmitting. The controller supplies no verified upload acknowledgement. Start motion separately with `mission.start()` and use `mission.wait_until_finished()` to renew control while waiting. Completion is estimated from GPS proximity. Use `mission.cancel()` to cancel.
