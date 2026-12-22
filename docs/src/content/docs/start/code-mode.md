---
title: Run code mode
description: Write Python experiments, run them in simulation or live mode, and collect automatic recordings.
---

For a regular Python script, [choose Direct or ROS and run the same file on any boat](../../sdk/overview/).

## Run a batch on Heron or BlueBoat

Use the Direct batch runner for a directory of experiments or a file that defines `run(mc)` or `EXPERIMENTS`.

```sh
uv run mission-control [--boat heron|blueboat] run <file-or-directory> [options]
```

The launcher checks the boat network even for simulated batches and attachments. For offline work, invoke `uv run python -m boats.bluerobotics.backend.batch` directly as shown below. Prefix that command with `MISSION_CONTROL_VEHICLE_PROFILE=blueboat` to switch profiles.

The runner starts one backend, runs experiments in order, and records each case. The default mode is **simulation**. `--mode live` explicitly selects real vehicle execution.

:::note[Surveyor uses standalone scripts]
Use `uv run mission-control --transport ros --boat surveyor run survey.py` or open the Direct Surveyor window and choose `--transport direct`. See [Surveyor code mode](#surveyor-scripts).
:::

## Write your first experiment

Create `experiments/straight.py` at the repository root:

```python title="experiments/straight.py"
def run(mc, *, seconds=2):
    from boats.bluerobotics.backend.sdk import Waypoint
    start = Waypoint(25.7581, -80.37365) if mc.default_mode == "simulation" else None
    with mc.armed_manual():
        with mc.control(start=start) as control:
            control.pulse(seconds, throttle=0.2, steering=0)
```

The runner passes an already connected `MissionControl` client as `mc`. `armed_manual()` is a no-op for vehicle actions in simulation; in live mode it selects MANUAL, requests normal arming, and requests disarming on exit. `pulse()` uses the backend clock and requests neutral when its duration expires.

Run it:

```sh
# Discover the case without starting a backend.
uv run python -m boats.bluerobotics.backend.batch experiments/straight.py --list

# Run and record in simulation.
uv run python -m boats.bluerobotics.backend.batch experiments/straight.py --mode simulation

# Show the same execution in the native viewer.
uv run python -m boats.bluerobotics.backend.batch experiments/straight.py --mode simulation --ui
```

Use `--boat blueboat` before `run` to select the BlueBoat profile. When `--ui` is used, the window remains available after completion; close the window to finish the process.

## Define several cases

Export an ordered `EXPERIMENTS` dictionary instead of a single `run(mc)` function:

```python title="experiments/compare.py"
from functools import partial


def straight(mc, throttle, *, seconds=2):
    from boats.bluerobotics.backend.sdk import Waypoint
    start = Waypoint(25.7581, -80.37365) if mc.default_mode == "simulation" else None
    with mc.armed_manual():
        with mc.control(start=start) as control:
            control.pulse(seconds, throttle=throttle, steering=0)


EXPERIMENTS = {
    "straight-20": partial(straight, throttle=0.2),
    "straight-30": partial(straight, throttle=0.3),
}
```

```sh
uv run python -m boats.bluerobotics.backend.batch experiments/compare.py --list
uv run python -m boats.bluerobotics.backend.batch experiments/compare.py --only straight-20 --seconds 3
```

Directory discovery sorts Python files and skips names beginning with `_`. A file's `EXPERIMENTS` mapping takes precedence over `run`. Functions must be synchronous and accept `mc`; `--seconds` works only when all selected functions accept that keyword. Modules are imported during discovery, including `--list`, so keep vehicle actions inside the case functions.

## Attach to an open window

Open **Terminal** in the running Heron/BlueBoat UI, then run:

```sh
uv run python -m boats.bluerobotics.backend.batch experiments/straight.py --attach --mode simulation
```

For a live UI, use `--attach --mode live` after preparing the boat for the commands in the experiment. Attaching leaves the app open. Omit `--ui`, `--connection`, and `--mission-file` with `--attach`; the existing backend owns those settings.

An external shell can pass an explicit descriptor:

```sh
uv run mission-control --boat blueboat run experiments/straight.py \
  --attach --mode live \
  --endpoint-file state/blueboat/.mission-control/connection.json
```

## Run live

After validating the case in simulation and preparing the operating area and boat:

```sh
uv run mission-control --boat heron run experiments/straight.py \
  --mode live --ui
```

The runner waits for the vehicle connection, then the experiment performs its explicit setup. Movement retains the backend's arming, MANUAL, link freshness, and geographic checks. The runner itself does not automatically arm the boat. A failing case stops the batch and preserves partial results.

### Bench operation without GPS

`--no-gps` is a live motor test option. It disables geographic checks and waypoint/AUTO navigation. MANUAL, arming, and link requirements remain. Each control scope is limited to 60 seconds; use finite pulses below 60 seconds with time for overhead.

```sh
uv run mission-control run experiments/straight.py \
  --mode live --no-gps --seconds 2
```

This command requests actual motor output. Use a prepared motor test setup. `--attach --no-gps` cannot enable the setting on an already running ordinary backend.

## Find recordings and results

The runner prints its batch directory. By default it is under `logs/<profile>/batches/`; `--output-dir PATH` overrides the root. Look for:

- `results.json`: case status, timing, and recording directories.
- `runs/`: recordings for each case, including copied `source.py`.
- `backend.log`: diagnostics when the runner starts its own backend.
- `failure.txt`: details after an exception or failed case.

Each case is already wrapped in `mc.record(...)`. Do not nest a second `mc.record()` inside a batch case.

## Surveyor scripts

First launch the Surveyor UI:

```sh
uv run mission-control --boat surveyor
```

Then, in its Terminal or another repository shell, run the supplied example:

```sh
uv run python -m boats.surveyor.experiments.template.heading_speed
```

That example sends real heading/thrust and speed commands; it has no simulation flag. For a recorded custom script, put `mc.control(...)` inside `mc.record("label")`. Follow [the Surveyor SDK guide](../../sdk/surveyor/) for units, leases, and route execution.
