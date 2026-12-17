# Fleet DTN7 reference

Start with the [simple README](README.md). See [RECORDER.md](RECORDER.md) for
the shared logger, continuous capture, Rerun archive feed and multi-agent mailbox.

## What runs

Each installed fleet service starts the pinned [DTN7-rs](https://github.com/dtn7/dtn7-rs)
v0.21.0 daemon, commit `4d1f6e034034639e09404cc54450b5b2bf153eac`, built
with `--no-default-features --features store_sled`, plus the checked-in
[dtn7-sled.patch](dtn7-sled.patch). The patch handles missing sled entries without
panicking and prevents stale forwarding metadata from reviving deleted bundles.
The patch also adds exact-ID metadata queries for bounded handoff checks as
the native store grows. The sled fixes have focused Rust regression tests. The build manifest records
the patch hash as well as the upstream commit and executable hashes. DTN7 provides BPv7 forwarding,
TCP convergence, epidemic routing and persistent bundle retention. The default
upstream memory store is explicitly replaced with **sled**.

`backend/fleet/dtn.py` is an application adapter. It batches at most 128 archived
records, compresses and authenticates them, and submits CRC32C-protected BPv7
bundles to DTN7. Frames are fragmented below the pinned TCPCL 64,000-byte transfer
limit and reassembled transactionally at the destination. `bpv7.py` encodes and
checks those API bundles; it is not a routing or retransmission implementation.

SQLite keeps the sensor archive, durable intentions to hand messages to the local
DTN7 API, and receive reassembly state. Once DTN7 confirms local retention, the
adapter discards the API packet from its outbox. **Network retries and transit
copies belong to DTN7.** The legacy Zenoh `Node` does not run for `transport:dtn7`.
It remains available only for explicit legacy configurations without that setting.

An HTTP 200 from `/insert` is not enough to confirm retention: upstream schedules
its write asynchronously. The adapter waits for `ForwardPending` or a completed
`Deleted` tombstone before recording local handoff, and checks that a retained body is readable and
CRC-valid. If an unconfirmed API submission is stuck after a partial sled write,
the adapter retains the same authenticated frame and retries local submission with
a fresh BPv7 ID. It does not re-submit packets already handed off to DTN7.

The destination `/fleet` endpoint is intentionally **not registered** as a DTN7
application agent. The pinned agent pop/websocket APIs remove bundles before our
archive transaction can commit. Instead, local unregistered bundles stay in sled;
the adapter lists and downloads them non-destructively, commits their samples and
reply intent together, and only then calls `/delete`. A failed archive write leaves
the bundle for a retry. Repeated bundles do not create repeated samples.

`pending` clears only after an authenticated acknowledgement of destination archive
commit returns through DTN7. It does not mean mission execution or physical sensor
accuracy. Native DTN7 `delivered` counters refer to its own agent API and stay zero
with this archive-before-delete integration; use archive receipts for delivery.

## Fleet configuration

Set global `transport` to `dtn7`. Per-node `dtn7` options override global ones:

| Field | Meaning |
| --- | --- |
| `binary_source` | Installer-side native executable, copied into the release |
| `api_port` | Local IPv6-loopback HTTP API, default 3000 |
| `cla_port` | TCP convergence listener, default 4556 |
| `cla_bind` | `127.0.0.1` for tunnels; `0.0.0.0` for an existing private network |
| `peers` | Explicit `tcp://IPv4:port/node_id` peers; omitted means inventory mesh |
| `lifetime_seconds` | Bundle lifetime, default 86400; range 60–2592000 |

The example exposes the convergence listener on the existing VPN/trusted network.
Raw DTN TCP is not encrypted. The current Mac/Pi installation binds both DTN7
APIs and convergence listeners to loopback and uses encrypted SSH forwarding:

| Computer | HTTP API | Convergence listener | Outgoing tunnel peer |
| --- | --- | --- | --- |
| Mac `gcs` | `[::1]:3000` | `127.0.0.1:4556` | `127.0.0.1:14557/pi` |
| Pi `pi` | `[::1]:3001` | `127.0.0.1:4557` | `127.0.0.1:14556/gcs` |

The tunnel forwards Mac 14557 to Pi 4557 and Pi 14556 back to Mac 4556. SSH
management remains separate, which allows testing a data outage without losing
management access. This is a logical data-link disconnect, not unplugging Ethernet.

To carry another boat's bundles, enroll all application IDs in the same fleet/key
and configure reachable DTN peers between the boats. Those peers may be absent
and return later; discovery of radio links/association is outside this installer.
Epidemic routing retains transit copies and forwards to connected peers, including
the final destination when encountered. Relay archives remain empty for transit
data. Native queue expiry bounds carrying time; archives have separate retention.

For standalone configs, `dtn7.binary` names the executable and `dtn7.workdir`
names its persistent store. Relative paths resolve beside the JSON config.
Installer-generated configs expand both to release/stable installation paths.
Never share a workdir between daemon instances or delete it during an update.

## Builds and deployment

`python -m backend.fleet.build_dtn7 --linux-arm64` builds this pinned source for
the host and cross-builds a static ARM64 Linux executable with cargo-zigbuild/Zig.
It saves commit, feature flags and SHA-256 hashes in `state/dtn7-bin/manifest.json`.
Rust, rustup, uv and Git are build-host prerequisites. Cross tools are installed in
an isolated `state/dtn7-tools` environment. Already prepared builds are reused.

For another architecture, build on that architecture or use a suitable toolchain:

```sh
cargo build --locked --release -p dtn7 --bin dtnd \
  --no-default-features --features store_sled
```

Apply the checked-in `dtn7-sled.patch` to the pinned checkout before manual
builds, then give `binary_source` its resulting executable. The
installer runs its `--version` check, installs `cbor2==5.6.5`, and starts a minimal
Python service. Onboard computers do not need the Mission Control viewer or Rust.
Offline wheelhouses must match each target's Python ABI and architecture.

`plan` validates without contacting hosts. `prepare` creates private bundles.
`install` creates versioned releases, checks imports and service startup, and
rolls back code if activation fails. Data, keys and `dtn7-store` stay outside releases.
A rollback never rewinds recorded samples. Old Zenoh releases can be selected
explicitly with rollback; they do not understand DTN7 peers.

Private archives include the fleet HMAC key. Back up and reuse
`state/fleet-deploy/<fleet>/fleet.key`; do not commit it. SSH accepts unknown host
keys on first connection and rejects changed keys. The current Pi uses a separate,
verified known-hosts file because its IP has also been used by other boats.

HMAC authenticates a mutually trusted fleet, without per-boat impersonation
protection from another key holder. Application addresses and hashes are checked.
CRC32C detects BPv7 corruption. Use an encrypted network/tunnel for privacy.

## Sensors, rates and timestamps

A producer prints one flushed JSON object per sample:

```json
{"data":{"channels":[1.2,3.4]},"timestamp_ns":123456,"clock":"sensor_boot"}
```

`clock` may be `sensor_boot` or `sensor_unix`. Omit timestamp/clock when unknown.
Original clock, acquisition timestamp, receive timestamp, units and arbitrary
sensor metadata are preserved. Streams become `/sensors/<id>`. Change the ID when
field meanings or units change. Binary payloads need an explicit base64 encoding.
An individual encoded sample is limited to 1 MiB; chunk larger camera/cloud data
in a sensor-specific adapter.

`ingest_batch_samples` (1–128) and `ingest_batch_ms` group durable archive writes.
Defaults are 1 and 10 ms; the tested Ethernet setup uses 128 and 50 ms. Pending
readings are accepted only once their SQLite FULL-synchronous transaction commits.
Producer exit and clean shutdown flush the batch. A hard crash can lose readings
still in a producer pipe or pre-commit batch. Backpressure requires a producer or
hardware driver that can wait; physical device buffers can still overrun.

`bytes_per_second` paces new API handoffs. It is **not a radio airtime cap**: DTN7
can drain an existing queue or transmit relay copies faster when a link returns.
Use modem/network traffic shaping when a hard bandwidth ceiling is necessary.
Legacy `page_bytes`, `page_items` and `interval` do not tune DTN7 forwarding.

The archive quota covers logical JSON bodies, not indexes, WAL, outbox, DTN7's
sled store or total filesystem usage. SQLite retains accepted history; DTN7
retains native bundles until forwarding/deletion/expiry. Neither an application
receipt nor bundle expiry automatically erases sensor history. Monitor disk and
pending samples. A failed or corrupted DTN store needs explicit recovery from
the source archive; there is no automatic resubmission of handed-off records.

## Positions and missions

Publish structured data through the same durable path:

```sh
python -m backend.fleet --config /path/to/node.json publish \
  --kind position --stream gps --destination gcs --json '{"lat":25,"lon":-80}'
python -m backend.fleet --config /path/to/node.json publish \
  --kind mission --stream mission --destination pi --ttl 600 \
  --json '{"revision":1,"waypoints":[[25,-80]]}'
```

Mission updates require expiry and integer revision. Expired observations remain
in the audit archive. The receiver must check expiry/revision/authority/readiness
before any use; this service never executes missions or autopilot commands.
DTN7 mode has no separate priority/live-control lane. Do not use delayed positions
as fresh navigation state or treat this as a real-time actuator-control channel.

## Verification

```sh
python -m unittest tests.test_fleet tests.test_fleet_deploy \
  tests.test_fleet_dtn tests.test_sensor_recording
FLEET_DTND="$PWD/state/dtn7-bin/dtnd-darwin-arm64" \
  python -m unittest tests.test_fleet_dtn_network -v
```

The native three-node test disconnects the source, restarts a relay carrying
fragmented data, delivers to shore, and returns acknowledgements when the source
comes back. It does not simulate radio association or prove physical boat range.
See [DTN7_TESTS.md](DTN7_TESTS.md) for the actual Mac/Pi recovery and rate results.
The older `RATE_TESTS.md` and Zenoh network tests describe the prior transport.
