# Mission Control

A desktop app for viewing boat telemetry, planning routes, controlling boats,
and reviewing recordings. Supports Heron, BlueBoat, and SeaRobotics Surveyor.

## Installation

Start with a local copy of this repository and run the commands below from its
root folder.

Install these tools first:

- [uv](https://docs.astral.sh/uv/getting-started/installation/) to manage Python and dependencies. It installs the project's Python version (3.13+) when needed.
- [Rust and Cargo](https://rust-lang.org/tools/install/) to compile the desktop app. The repository selects Rust 1.98.0 automatically through rustup.
- On macOS, install the build tools with `xcode-select --install`. On Windows, Rust may also require Visual Studio C++ Build Tools.

Restart your terminal after installing the tools, then install the project dependencies:

```sh
uv sync --locked
```

## First build and run

Compile the desktop app:

```sh
cargo build --manifest-path frontend/Cargo.toml --release --locked
```

The first build downloads and compiles dependencies, so it can take a while.

Try the app without connecting a boat:

```sh
uv run mission-control --boat heron --demo
```

For a live connection, follow your boat's setup guide below, then launch it:

```sh
uv run mission-control --boat heron
uv run mission-control --boat blueboat
uv run mission-control --boat surveyor
```

Choose one command for the boat you want to use. The launcher builds the app if
needed and rebuilds it after Rust source changes.

## Boat documentation

- [Heron](boats/heron/README.md)
- [BlueBoat](boats/blueboat/README.md)
- [SeaRobotics Surveyor](boats/surveyor/README.md)

For more detail, see the [usage guide](docs/usage.md),
[Python SDK guide](docs/sdk.md), or [development guide](docs/development.md).
