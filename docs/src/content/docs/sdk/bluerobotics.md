---
title: Heron and BlueBoat SDK
description: Connect to the MAVLink backend, record a simulation and control motion.
---

Use this guide to try a movement in simulation, change how the boat turns or check a planned path. For a script that also runs on Surveyor, use [Control and motion](../motion/).

## Record a simulated pulse

A pulse holds the same motor input for a fixed time. This example gives the simulated boat 20% forward input for two seconds.

Open the demo from the Mission Control folder.

```sh
uv run mission-control --boat heron --demo
```

Save the following as `pulse.py` in the same folder. Open **Terminal** in the demo window and run `uv run python pulse.py`.

```python
from backend.sdk import MissionControl, Waypoint

with MissionControl.connect(mode="simulation") as mc:
    print(mc.state()["sdk"])
    with mc.record("straight") as run:
        with mc.control(start=Waypoint(25.7581, -80.37365)) as drive:
            drive.native.pulse(2, throttle=0.2, steering=0)
    print(run.directory, run.status())
```

The script prints the recording folder and the run’s status. The computer controlling the boat times the pulse and requests neutral when the two seconds end. On a live boat, a pulse could keep running until its deadline even if your laptop disconnects.

## Choose how to steer

These examples belong inside a control block. Try one at a time in the demo in place of the `pulse()` line.

| Goal | Command |
| --- | --- |
| Keep the current heading for three seconds | `drive.native.move(speed_mps=0.5, duration_s=3)` |
| Turn clockwise while moving | `drive.native.move(speed_mps=0.5, turn_rate_deg_s=10, duration_s=3)` |
| Face east with zero forward thrust | `drive.native.turn_to(heading_deg=90)` |

A turn rate of 10 means the requested heading changes by 10° each second. You can choose −60 to 60° per second. Use either a turn rate or a fixed heading in one call. The boat can drift even with zero forward thrust.

To change speed gradually, add `acceleration_mps2` to `move()`. Values from 0.01 to 2 control how quickly the target speed changes. The boat’s actual acceleration depends on conditions.

## Read the map and execute a path

Use [the shared route commands](../routes/) to edit points. Heron and BlueBoat also let you list saved routes and wait for an operator to place points.

```python
print(mc.native.routes.names())
points = mc.native.routes.wait_for_points(2, timeout=60)
```

The second line waits up to a minute for exactly two points. If the operator hasn’t placed them by then, Python raises `TimeoutError`.

For a prepared path like those in `boats/bluerobotics/experiments/motion/_paths.py`, check the boundaries with `mc.native.area()` and call `mc.native.validate(path)` before starting.

**A wait timeout can leave the boat moving.** The call `run = mc.native.run("survey", path)` starts the path and returns immediately. If `run.wait_until_finished(timeout=60)` times out, call `run.cancel()` to request cancellation.

## Live control

Complete the [boat checks](../../boats/bluerobotics/#before-you-drive) before using `mode="live"`. The optional [armed_manual() block](../../reference/controllers/#mc-armed-manual) switches to MANUAL, arms the boat and requests disarming on exit. Use it only when you intend to arm the motors.

See [how to stop and release control](../motion/#stop-and-release-control) before running a live experiment.
