---
title: Set up a fleet
description: Configure a shore station and boat computer for durable sensor delivery.
---

Each computer saves readings in SQLite. Peers synchronize missing records when connectivity returns. Another boat can carry a copy to shore. A destination receipt confirms storage. Fleet messages never start boat motion.

## Prepare the inventory

Run `uv sync --extra fleet` on the Mac. Review the existing `fleet.json` in the repository root. Only run `uv run mission-fleet init` if you need a new inventory. This example uses placeholder addresses on an existing VPN.

```json
{
  "fleet": "boats",
  "network": "vpn",
  "destination": "gcs",
  "nodes": [
    {"id": "gcs", "local": true, "address": "100.64.0.10"},
    {"id": "boat_a", "host": "boat-a.local", "user": "operator", "address": "100.64.0.11"}
  ]
}
```

Use unique node IDs. Set `host` and `user` for SSH installation and `address` for peer traffic on TCP 7447. Targets need Python 3.13+ with venv and pip. Use `trusted-lan` only on a trusted network. Raw fleet TCP carries authenticated but unencrypted data.

## Preview and install

```sh
uv run mission-fleet plan
```

Review the hosts before installing. The plan runs locally. Installation contacts the listed computers and starts user services.

```sh
uv run mission-fleet install
uv run mission-fleet status
```

On Linux, an administrator can enable startup after logout with `sudo loginctl enable-linger operator` using the service account name. Mac services start at login. Back up `state/fleet-deploy/boats/fleet.key` privately for upgrades.

[Add a reading](../readings/) and monitor `pending`. All enrolled nodes can eventually hold every stream. History has no automatic deletion and the default logical quota is 1 GiB per node. Leave room for SQLite indexes and temporary files.
