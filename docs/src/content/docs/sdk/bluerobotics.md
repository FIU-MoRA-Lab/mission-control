---
title: Heron and BlueBoat SDK
description: Connect to the MAVLink backend, record a simulation and control motion.
---

## Record a simulated pulse

Start `uv run mission-control --boat heron --demo`. Save this script as `pulse.py` and run `uv run python pulse.py` in the window's Terminal.

```python
from backend.sdk import MissionControl, Waypoint

with MissionControl.connect(mode="simulation") as mc:
    print(mc.state()["sdk"])
    with mc.record("straight") as run:
        with mc.control(start=Waypoint(25.7581, -80.37365)) as drive:
            drive.pulse(2, throttle=0.2, steering=0)
    print(run.directory, run.status())
```

The backend times the two seconds and requests neutral at the deadline. The script waits for the recording files to close. Use `mc.runs()` to list indexed runs.

## Choose a movement

| Call inside `mc.control()` | Behavior |
|---|---|
| `drive.move(speed_mps=0.5, duration_s=3)` | Hold starting heading and measured speed. Supply `heading_deg` or `turn_rate_deg_s` to change direction. |
| `drive.turn_to(heading_deg=90)` | Turn toward east with zero forward thrust. Drift is possible. |
| `drive.go_to(point, speed_mps=0.5)` | Follow a direct segment using MANUAL feedback and request neutral on arrival. |
| `drive.follow_waypoints(points, speed_mps=0.5)` | Visit points in order using the same feedback movement on each leg. |
| `drive.set(throttle=0.2, steering=0)` | Return immediately. Refresh before the default 0.25 second expiry. |
| `drive.hold(2, throttle=0.2, steering=0)` | Refresh from Python and zero the axes on exit. |
| `drive.stop()` | Interrupt this movement and request neutral. |

Axes range from −1 to 1. Positive throttle is forward and positive steering turns clockwise. For separate inputs use `mc.control(kind="thrusters")` and supply `left` and `right` instead. A requested input of 0.2 represents 20% of the input range. Actual speed depends on the boat and conditions.

## Read the map and execute a path

`mc.routes.get()` reads the draft. `mc.routes.names()` lists saved routes. `mc.routes.wait_for_points(2, timeout=60)` returns exactly two map points or raises `TimeoutError`. Points are `Waypoint(lat, lon)` in decimal degrees. Use `mc.routes.set(points)` to replace the draft or `mc.routes.move(index, point)` to reposition one point by its zero-based index.

Use `mc.area()` to inspect boundaries. For a serialized path built like those in `boats/bluerobotics/experiments/motion/_paths.py`, call `mc.validate(path)` before `run = mc.run("survey", path)`. Execution starts asynchronously. A timeout from `run.wait_until_finished(timeout=60)` leaves execution active. Call `run.cancel()` to request cancellation.

## Live control

Connect with `mode="live"` against the intended live backend. Inside the client context, wrap the control block in `with mc.armed_manual():` as in [the batch example](../../start/code-mode/). This requests MANUAL, waits for confirmed arming and requests disarming on exit. Feedback movements need valid navigation data. `mc.stop()` triggers the global stop and requires a UI reset before control can resume.
