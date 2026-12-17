# Fleet messaging with DTN7

Send sensor readings, positions and mission updates between boat computers and
Mission Control. **DTN7 handles storing, carrying and forwarding bundles when
links disappear.** SQLite keeps the original and received sensor history.

Your Mac and Pi use `fleet.json`. Their data travels through an encrypted SSH
tunnel over Ethernet. To check them:

```sh
uv run mission-fleet status
uv run mission-fleet --only pi logs
```

## Use it as the boat recorder

The boat app now connects its recorder to this SQLite archive automatically when
this fleet is installed. Heron, BlueBoat and Surveyor share that path. SQLite/DTN7
keeps collecting while manual file recording is paused or saved. Incoming archive
records appear in Rerun under `/agents/<node>/<agent>/<destination>/...`.

See [recorder and agent messaging](RECORDER.md) for Python usage, mailboxes,
record distribution, and exporting existing SQLite history to `.rrd`.

## Install on more boats

Targets need Python 3.13+ with venv/pip and working SSH access. Build the pinned
DTN7 binaries once on the Mac (requires Rust/rustup, Git and uv):

```sh
uv sync --extra fleet
uv run python -m backend.fleet.build_dtn7 --linux-arm64
```

This creates `state/dtn7-bin/dtnd-darwin-arm64` for an Apple Silicon Mac and
`state/dtn7-bin/dtnd-linux-arm64` for ARM64 Linux boats. Other architectures need
a matching DTN7 build with `store_sled` enabled; see the [reference](REFERENCE.md).

For a new fleet, copy [fleet.example.json](fleet.example.json) to another
inventory filename. Keep your existing `fleet.json` for the current Mac/Pi.
Edit each computer's:

- `id`: unique name, such as `gcs` or `boat_a`.
- `local`: `true` for the installer's Mac; otherwise set SSH `host` and `user`.
- `address`: its fleet IPv4 address on your existing VPN or trusted network.
- `dtn7.binary_source`: installer-side path to the binary for that computer.

The example connects every enrolled node to its peers on TCP port 4556. The
VPN/radio/IP network must already work. Your current Mac/Pi inventory instead
uses explicit loopback peers and the existing SSH tunnel.

```sh
uv run mission-fleet --inventory new-fleet.json plan
uv run mission-fleet --inventory new-fleet.json install
uv run mission-fleet --inventory new-fleet.json status
```

For a boat without Internet, include matching `cbor2==5.6.5` wheels:
`install --wheelhouse state/fleet/wheels`. The native DTN7 binary is bundled
and copied automatically; Rust is not needed on the boat.

On Linux, enable startup after logout/reboot once:

```sh
sudo loginctl enable-linger diana
```

Mac services start at user login. Keep the same private deployment key directory
(`state/fleet-deploy/<fleet>/`) when updating an existing fleet.

## Plug in an existing sensor

Add this to the boat's entry in the inventory:

```json
"sensors": [
  {
    "id": "water_v1",
    "command": ["{python}", "/home/diana/sensors/water.py"],
    "metadata": {"units": {"temperature": "degC"}}
  }
]
```

Your sensor script chooses its own rate and prints and flushes one JSON line
per reading. For example:

```json
{"data":{"temperature":21.5,"depth":3.2}}
```

Any structured sensor payload works: floats, arrays, objects, strings and booleans.
The script must exist on the boat; use its existing Python interpreter if it needs
hardware libraries. Multiple producers can run at different rates.

```sh
uv run mission-fleet --only pi install --wheelhouse state/fleet/wheels
```

Use the appropriate boat ID/inventory for other boats. The current Pi includes
its real CPU-temperature/uptime sensor. Its 1 Hz setting is that sensor's test
configuration; messaging has no fixed 1 Hz limit.

## Read received data

```sh
uv run python -m backend.fleet \
  --config "$HOME/.local/share/mission-fleet/boats/current/node.json" \
  export --origin pi --stream /sensors/pi_health_v1 --follow
```

For Mission Control's SensorManager, run that export command as a sensor producer
with `--sensor-jsonl`. Choose a local sensor ID that includes the originating boat.

## Update and manage

```sh
uv run mission-fleet install --wheelhouse state/fleet/wheels
uv run mission-fleet --only pi restart
uv run mission-fleet --only pi rollback
uv run mission-fleet stop
```

Updates preserve the SQLite history and DTN7's on-disk queue. `pending` means
samples awaiting confirmation from the destination's archive. A relay carries
DTN7 bundles until delivery or bundle expiry; it does not archive every sensor.

The default bundle lifetime is one day (`dtn7.lifetime_seconds`). Set it longer
for longer disconnected trips. Clocks must be correct. Monitor pending samples,
DTN7 retained bundles and disk space. Sensor history has a 1 GiB logical quota;
DTN7's separate queue also consumes disk. Mission messages are stored, **never
automatically executed**.

See [technical details](REFERENCE.md), [recorder tests](RECORDER_TESTS.md), and
[earlier DTN7 rate tests](DTN7_TESTS.md).
