---
title: Add fleet readings
description: Register a boat sensor or append readings directly to a node journal.
---

## Collect continuously on a boat

After [fleet setup](../setup/), copy [water.py](../../sensors/producers/) to `/home/operator/sensors/water.py` on `boat_a`. The installer does not copy arbitrary device scripts. Merge this property into that node in `fleet.json`, keeping any existing producers.

```json
{
  "sensors": [{
    "id": "water_v1",
    "command": ["{python}", "/home/operator/sensors/water.py"],
    "metadata": {"schema": "water.v1", "units": {"temperature": "degC"}}
  }]
}
```

`{python}` selects the managed interpreter. Ensure device libraries are available to it. Apply the change from shore.

```sh
uv run mission-fleet plan
uv run mission-fleet --only boat_a install
uv run mission-fleet --only boat_a logs
```

## Verify delivery at shore

Use the installed node configuration for database operations. The inventory describes the whole deployment and cannot be passed as a node config.

```sh
NODE="$HOME/.local/share/mission-fleet/boats/current/node.json"
uv run python -m backend.fleet --config "$NODE" export --origin boat_a --stream /sensors/water_v1 --follow
```

Look for `sample.data.temperature` and the correct origin. Stop following with Ctrl+C. Replace `boats` if your fleet name differs.

## Append a single test or a batch

From the same shore shell, write to a separate test stream. These readings originate on the local node. They persist and replicate like any other readings.

```sh
uv run python -m backend.fleet --config "$NODE" publish --stream /sensors/test_v1 --json '{"data":{"synthetic":true,"temperature":21.5}}'
uv run python -m backend.fleet.demo_sensor --count 3 | uv run python -m backend.fleet --config "$NODE" ingest --stream /sensors/demo_v1
uv run python -m backend.fleet --config "$NODE" export --stream /sensors/demo_v1
```

Each `accepted` response confirms a local commit. Check the destination export for remote arrival. Keep encoded fleet samples below 1 MiB even though local producers allow 8 MiB lines. [Display received readings](../../sensors/fleet-display/) in the desktop app.
