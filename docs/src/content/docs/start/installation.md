---
title: Installation
description: Prepare Python and Rust, install Mission Control, and launch an offline demo.
---

You can try Mission Control on your laptop before connecting a boat. Run the commands below from the Mission Control folder, where you’ll find `pyproject.toml`.

## Prerequisites

| Tool | Requirement |
| --- | --- |
| Python | 3.13 or newer, as required by `pyproject.toml` |
| uv | Python environment and dependency management |
| Rust / Cargo | Install through rustup; `rust-toolchain.toml` pins Rust 1.98.0 |
| Native build tools | A working compiler/linker; on macOS, install Xcode Command Line Tools |
| Node.js / npm | Needed only to develop this documentation site; check `docs/node_modules/astro/package.json` for the installed Astro version's supported Node versions |

You need a graphical desktop to open the window. For a live Direct connection, Mission Control can set up Ethernet on macOS. On Windows and Linux, configure the boat network yourself.

## Install the application

Install the Python packages for the app.

```sh
uv sync
```

You can skip the following commands for the demo, the shared SDK and ordinary ROS connections. Only install the extras you plan to use.

```sh
# Durable fleet messaging (Zenoh).
uv sync --extra fleet

# Analysis notebooks (marimo, Polars, Altair).
uv sync --extra analysis

# Both optional groups.
uv sync --extra fleet --extra analysis
```

## Open an offline workspace

```sh
uv run mission-control --boat heron --demo
```

The first launch builds the desktop app. It may take a few minutes before you see the map. Later launches reuse the app until the source changes.

Use `--boat blueboat --demo` for the BlueBoat profile. Surveyor requires a [live connection](../../boats/surveyor/).

## Optional offline experiment

List the available cases without starting a backend:

```sh
uv run python -m boats.bluerobotics.backend.batch \
  boats/bluerobotics/experiments/motion_timed/02_straight_runs.py --list
```

Download [straight.py](../../straight.py) to the checkout root. It supplies a starting point inside the lake so the simulation can run without map input.

```sh
uv run python -m boats.bluerobotics.backend.batch straight.py --mode simulation
```

Next, [choose Direct or ROS](../transports/).
