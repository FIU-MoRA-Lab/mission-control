# Rust frontend

The native window embeds Rerun's viewer alongside custom egui panels. Rust
source lives directly here; `Cargo.toml` points at `main.rs`, so no additional
`src/` directory is needed.

| File / directory | Owns |
| --- | --- |
| `main.rs` | Arguments, loopback Rerun receiver, bridge startup, and native window |
| `viewer.rs` | Rerun renderer/viewer setup |
| `terminal.rs` | Persistent shell drawer, per-window SDK discovery and shell environment |
| `vendor/egui_term/` | Vendored egui terminal widget and Alacritty PTY backend |
| `custom_map/` | Opt-in custom FIU view using public Rerun APIs and standard walkers |
| `vendor/re_view_map/` | Geographic FIU view and hooks for map route tools |
| `../boats/bluerobotics/frontend/app.rs` | Shared state, input, emergency-stop shortcut and lifecycle |
| `../boats/bluerobotics/frontend/ui/` | Shared telemetry, camera, recordings, plots and window layout |
| `ui/map_controls.rs` | Shared waypoint editor and lake controls |
| `../boats/bluerobotics/frontend/bridge/` | Shared protocol, API client and Python child-process worker |
| `../boats/surveyor/frontend/controls.rs` | Surveyor mode/thrust/heading controls within the shared workspace |

`main.rs` and `ui/mod.rs` include Blue Robotics modules through explicit Rust paths.
Map rendering stays shared; additional boat integrations will supply their own
controls and fields. Each instance owns one boat. All three profiles use the same Rerun
receiver, application layout, map/camera views, recording tabs and field controls.
The shared worker chooses a boat-specific Python backend. Surveyor does not start
the Blue Robotics controller or send MAVLink commands; its workspace enables its own
expiring command capabilities and translates controls to Surveyor modes.

From the repository root:

```sh
cargo check --manifest-path frontend/Cargo.toml --locked
cargo fmt --manifest-path frontend/Cargo.toml --check
uv run mission-control --boat heron --demo
```

`target/` contains generated builds and is ignored. Python SDK data producers
and view blueprints live in `../boats/bluerobotics/visualization/`; those are separate from these
custom widgets. See [architecture](../docs/architecture.md) for the bridge.

Development builds use light optimization and 16 codegen units, with stronger
optimization and one codegen unit for the viewer, spatial view, and application, to keep the
Rerun binary's unwind tables within Apple's compact-unwind offset limit. Panic
unwinding and linker diagnostics remain enabled. Changing these settings
requires a one-time dependency rebuild.

Incremental compilation is enabled for development builds and for the application
crate in release builds. Release dependencies retain Cargo's default settings,
so enabling the application cache does not rebuild the Rerun dependency graph.
Optimization levels and codegen-unit counts are unchanged. The first build seeds
the cache; later Rust edits reuse it at the cost of additional disk space. See
[Cargo's incremental compilation settings](https://doc.rust-lang.org/cargo/reference/profiles.html#incremental).

Build the release app used by the launcher, with a timing report:

```sh
cargo build --manifest-path frontend/Cargo.toml --release --locked --timings
```

Cargo writes reports under `target/cargo-timings/`. Keep `target/` between edits;
cleaning it discards cached work and makes the next build slower. Use `cargo check`
for compiler feedback when you do not need to run the app. Python-only edits do
not require rebuilding Rust.

The launcher uses the release binary when it is fresh and runs Cargo to rebuild
it after Rust source changes. `CARGO_INCREMENTAL=0` disables incremental caches
for a build when disk space is more important than rebuild speed.

On macOS arm64 with Rust 1.97.1 (2026-12-10), rebuilding a small help-text edit
with dependencies already compiled took 14.22 seconds with application
incremental compilation disabled and 11.00 seconds with a warm incremental cache
(about 23% faster). A timestamp-only rebuild fell from 14.72 to 7.51 seconds.
These measure local rebuilds, not clean builds; results vary with the edit.

See [custom map prototype](../docs/custom-map-prototype.md) for the opt-in run commands and comparison criteria.
