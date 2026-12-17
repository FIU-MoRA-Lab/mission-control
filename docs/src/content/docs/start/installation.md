---
title: Installation
description: Prepare Python and Rust, install Mission Control, and launch an offline demo.
---

Mission Control is a Python backend and a native Rust/Rerun frontend. Work from a checkout of this repository so the launcher can find the frontend, boat settings, and assets.

## Prerequisites

| Tool | Requirement |
| --- | --- |
| Python | 3.13 or newer, as required by `pyproject.toml` |
| uv | Python environment and dependency management |
| Rust / Cargo | Install through rustup; `rust-toolchain.toml` pins Rust 1.98.0 |
| Native build tools | A working compiler/linker; on macOS, install Xcode Command Line Tools |
| Node.js / npm | Needed only to develop this documentation site; check `docs/node_modules/astro/package.json` for the installed Astro version's supported Node versions |

The live networking helpers target macOS. Other hosts need their boat network configured manually. The viewer also needs a graphical desktop.

## Install the application

From the repository root:

```sh
uv sync
```

Optional dependencies are separate:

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

The launcher builds `frontend/target/release/mission-control-viewer` when necessary. The initial release build can take time. Later launches reuse the binary when the checked sources are older than it.

Use `--boat blueboat --demo` for the BlueBoat profile. Surveyor has no documented offline demo path; use its running backend with the [Surveyor SDK](../../sdk/surveyor/).

## Verify code mode without a boat

List the available cases without starting a backend:

```sh
uv run python -m boats.bluerobotics.backend.batch \
  boats/bluerobotics/experiments/motion_timed/02_straight_runs.py --list
```

Download [straight.py](/straight.py) to the checkout root. It supplies a starting point inside the lake so the simulation can run without map input.

```sh
uv run python -m boats.bluerobotics.backend.batch straight.py --mode simulation
```

Continue with [the UI](../ui/), [code mode](../code-mode/), or [fleet setup](../../fleet/setup/).
