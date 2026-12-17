---
title: Troubleshooting
description: Diagnose connection, experiment and sensor problems.
---

## Network setup failed before simulation

The main launcher checks the network for `run` even with `--mode simulation`. Use the [direct batch command](../../start/code-mode/) offline. For the viewer, use `--demo` on Heron or BlueBoat.

## No backend connection file

Start the matching viewer and wait for it to become ready. Retry from its **Terminal**. In another shell check the [profile and endpoint variables](../commands/). A batch with its own backend uses a private descriptor in the batch directory.

## Experiment stopped

Read `results.json` and `failure.txt` in the printed batch directory. Check `startup.json` for live connection blockers. Verify confirmed mode, arming and position before retrying. A failed batch stops subsequent cases.

## Sensor count stays at zero

Run the producer command directly. Check for flushed JSON lines and keep diagnostics on stderr. Inspect `mc.state()["sensors"]` for errors. Correct the adapter and restart capture because the desktop manager does not restart failed producers. Check `recording_error` for writer failures.

## Shore is missing readings

Compare source and destination exports with the same origin and stream. Check `uv run mission-fleet status` for pending records and `uv run mission-fleet --only boat_a logs` for producer errors. Verify disk space and peer connectivity. If shore has rows but plots are empty, check the absolute paths and cursor in [shore.json](../../sensors/fleet-display/).
