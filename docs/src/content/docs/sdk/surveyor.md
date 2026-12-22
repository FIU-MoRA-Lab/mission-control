---
title: Surveyor SDK
description: Observe Surveyor sensors, manage control leases and upload routes.
---

Use this page to check Surveyor’s sensors, drive on a magnetic heading or upload a route separately from starting it. For a script that also runs on Heron and BlueBoat, see [Control and motion](../motion/).

## Check the sensors

Open Surveyor with `uv run mission-control --boat surveyor`. Save this example as `sensors.py` in the Mission Control folder. From a second terminal, run `uv run mission-control --transport direct --boat surveyor run sensors.py`.

```python
from backend.sdk import MissionControl

with MissionControl.connect() as mc:
    print("GPS ready", mc.state()["gps_ready"])
    for name, sensor in mc.native.sensors().items():
        print(name, sensor["status"])
```

The script reads the most recent reports from the camera, LiDAR and EXO2. It never takes control. If you need a separate observer with commands disabled, run `uv run python -m boats.surveyor.backend.bridge` instead of opening the window.

| If you need to… | Try this inside the connection block |
| --- | --- |
| Check when GPS readings arrived | `mc.native.navigation()` |
| Compare the GPS on port 8200 with the operator’s position | Compare `mc.state()` with `mc.state(gps_source="operator")` |
| Get a camera image over Direct | `frame = mc.native.camera_frame()` gives you `frame.jpeg`, `frame.acquired_ns` and `frame.sequence` |

If `gps_ready` is false, check the GPS feed before driving. The SDK keeps the two position sources separate. If the camera has no recent image, `camera_frame()` raises an error.

## Record a live movement

:::caution
This example requests real motion from a command-enabled Surveyor. Check the heading and clear the route before running it.
:::

```python
from backend.sdk import MissionControl

with MissionControl.connect(boat="surveyor", mode="live") as mc:
    with mc.record("heading-test"):
        with mc.control() as drive:
            drive.move(heading_deg=90, speed_mps=0.5, duration_s=3)
```

This requests a magnetic heading of 90° and a speed of 0.5 metres per second for three seconds. The SDK converts the speed to knots. Speed control requires a recent GPS reading.

## Choose speed or thrust

For a speed target, use `speed_mps`. To work in knots or set thrust directly, use `drive.native.move()` with `speed_knots` or `thrust_pct`. Pick one of the three and give the heading in whole degrees.

By default, `move()` and `hold()` send updates 20 times a second and request standby when finished. If you use `set()`, [your script must keep control active](../../reference/controllers/#command-timing).

## Upload and start a route

For a normal trip, set the recovery point and thrust on the map and use [the shared waypoint script](../routes/). If you need to check the upload before starting the boat, split those operations.

Load the route before taking control. The JSON file needs 1–256 waypoints and a recovery point.

```python
from boats.surveyor.backend.sdk import Route

route = Route.from_file("route.json")
```

CSV files need latitude and longitude columns and a separate `recovery_point` argument. GeoJSON stores longitude first.

Inside `with mc.control() as drive:`, send the file and wait for transmission to finish.

```python
mission = drive.native.upload_route(route)
mission.wait_until_uploaded()
```

**Upload completion only tells you that the sender finished.** Surveyor sends no confirmation that it received the full route.

When ready to move, call `mission.start()` in the same control block, followed by `mission.wait_until_finished()`. The SDK keeps control active while waiting and estimates arrival from GPS. To request cancellation, call `mission.cancel()`. See the [mission methods](../../reference/controllers/#surveyor-missions) for timeouts and return values.
