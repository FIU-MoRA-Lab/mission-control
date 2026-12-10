# Update the Surveyor SDK to use direct GPS

> Implementation status (December 2, 2026): the local backend now exposes a
> direct GPS cache in `/sdk/state.navigation`; Python `MissionControl.state()`
> uses it by default, with explicit operator opt-in. Read the current source
> and `boats/surveyor/README.md` before applying this original handoff. The
> historical descriptions below describe the starting state. Live vessel
> verification and inspection of the separate TrajEditUSV consumer remain.

## Task

Implement direct GPS as the default navigation input for the Surveyor SDK and
SDK-based experiments. This must be a supported Mission Control feature, not
a separate socket reader in the experiment, a log-file reader, or an increase
in polling frequency against the existing 1 Hz operator data.

Inspect the current working tree first and preserve unrelated changes. Do not
deploy firmware, modify GPS receiver settings, or command the physical boat.

## Evidence and current behavior

- The direct GPS stream on the configured boat host, TCP port `8200`, was
  previously measured at approximately **10 Hz** for `GPGGA` and `GPVTG`.
- The operator connection, normally port `8001`, publishes those messages at
  approximately **0.99 Hz**. Faster reads of that connection do not create new
  position measurements.
- The supplied December 2 T0 experiment export contains only the slower
  operator GPS records and no `native_*` events. Why the direct stream was
  absent in that run has not been established.
- `NativeTelemetryStreams` already reads and decodes direct device streams,
  but currently records their data independently of controller state. Its
  snapshot exposes source health, not a usable latest decoded GPS fix.
- `MissionControl.state()` reads `/sdk/state`; its regular `messages` and
  `values` currently originate from operator telemetry.
- Native recording alone therefore does not switch the SDK's position input.
- A local change already makes `SurveyorEndpoints.native_telemetry_ports`
  follow the configured boat host instead of requiring an exact match to
  `192.168.0.50`. Preserve this behavior. An explicit `telemetry_ports=()` still
  disables direct readers.

Useful prior evidence:

`logs/surveyor/native_verification_20261124_5a52b8bd/verification.json`

The experiment's turns may involve tracker logic, GPS timing, and vessel
response. Do not treat a particular waypoint-advancement bug as proven.

## Files to inspect

Within this repository:

- `boats/surveyor/backend/searobotics/native_telemetry.py`
- `boats/surveyor/backend/searobotics/network.py`
- `boats/surveyor/backend/controller/runtime.py`
- `boats/surveyor/backend/controller/vehicle_control.py`
- `boats/surveyor/backend/bridge/runtime.py`
- `boats/surveyor/backend/sdk/client.py`
- `boats/surveyor/backend/recording.py`
- `boats/surveyor/experiments/motion/motion.py`
- `tests/test_surveyor_native_telemetry.py`
- `tests/test_surveyor_sdk_targets.py`
- `tests/test_surveyor_api.py`
- `tests/test_surveyor_experiment_recording.py`

If the TrajEditUSV checkout is available, also inspect `field/sdk.py` and
`field/run.py`, especially `MissionControlBackend` and the 10 Hz tracker.
The supplied experiment wrapper `closed_loop.py` delegates tracking to these
modules; it does not implement the follower itself. Report explicitly if this
checkout is unavailable rather than claiming the external consumer is updated.

## Implementation requirements

### 1. Keep direct GPS available independently of recording

Maintain a bounded, thread-safe cache of the latest decoded messages from
the direct GPS source. Cache supported GGA and VTG talker variants separately.
Update it on receipt, without waiting for a recorder queue, file write, or UI
refresh. Direct navigation must continue when recording is paused, disabled,
saved, or failing. Remove any recorder-existence dependency that prevents the
direct GPS reader from serving SDK navigation.

Use the existing native reader and decoder. Do not introduce a second GPS
socket for each SDK client. Preserve raw native byte/message recording when
recording is active, including experiment-batch routing.

### 2. Make the SDK use the direct source by default

Expose the cached direct GPS through the authenticated backend API and make
the SDK's default navigation read use it. A separately named optional method
that leaves existing experiment position reads on 1 Hz telemetry is not a
complete implementation.

Inspect actual consumers before choosing the API shape. Existing consumers
read `state()['messages']['GPGGA'/'GNGGA']`, `state()['gps_ready']`, and sometimes
position/speed fields in `state()['values']`. Provide a coherent direct-GPS
view for these SDK reads, or update all relevant consumers to a documented
canonical navigation object. Preserve access to the original operator data
with clear source labels. Avoid mixing a direct fix's coordinates with an
operator fix's timestamp, fix quality, or speed freshness.

Each navigation message must expose:

- source name, host, port, and connection identity;
- original sentence type, raw sentence, and decoded values;
- actual ground-station receive timestamp;
- GPS UTC measurement time when present;
- monotonic receive time internally for age calculations;
- age, stale status, validity, and a sequence or equivalent update identity.

Repeated SDK reads must retain the original sample timestamp/identity until
a new message arrives. An HTTP poll is not a new measurement. Document how
the SDK reports direct-source availability and the effective source.

### 3. Define loss, invalid-fix, and fallback behavior

- Reject invalid checksums and malformed data; they must not refresh GPS age.
- A new GGA reporting no fix must invalidate navigation immediately rather
  than leaving the previous good position marked ready.
- Position readiness must depend on fresh valid position data, not on any
  traffic arriving on the socket. Fresh VTG cannot keep old GGA fresh.
- Clear or invalidate navigation appropriately on disconnect/reconnect;
  never present a prior connection's fix as newly received.
- Use monotonic time for freshness. Select and document an explicit freshness
  policy; preserve consumer stop behavior or update it deliberately with tests.
- When the configured direct source is unavailable or stale, report it.
  Do not silently fall back to 1 Hz operator GPS while claiming direct mode.
  Any legacy fallback must be explicit and report its effective source.

### 4. Preserve control authority and existing mission behavior

Direct GPS is a navigation observation source. It must not refresh operator
link health, `PSEAD` status, ownership, command leases, or stop interlocks.
Do not pass arbitrary native sentences into `controller.accept_sentence()`:
a native `PSEAD` must not grant control authority.

Keep primary command transport, watchdogs, explicit stop/reset, and mode
acknowledgment behavior intact. Distinguish SDK navigation readiness from
command authorization. Inspect mission/proximity consumers and keep their
coordinate source consistent; do not accidentally change onboard route
execution or completion semantics while changing an SDK snapshot.

GPS antenna position and `VCGLL` vessel-center position may differ. Preserve
the selected coordinate reference and its provenance; do not merge them as
if they were interchangeable samples.

### 5. Integrate the experiment

If TrajEditUSV is available, make `MissionControlBackend` obtain position,
speed, timestamps, and fix age from the SDK's direct navigation view. Keep
its heading commands on the ordinary Mission Control control scope.

Do not change the planner's 2.2 s planning interval merely to implement this
feed. Its 10 Hz tracker should be able to receive newly acquired GPS samples
between planning ticks. If it only updates its position every planning tick,
identify and correct that consumption bottleneck explicitly.

## Verification

Use fake clocks, fake sockets, and local API tests; no boat connection is
required for implementation. Cover these behaviors:

1. Feed distinct direct GPS fixes at 100 ms intervals while operator fixes
   arrive once per second. Assert SDK navigation follows the direct fixes
   and their original acquisition identities, not the operator positions.
2. Exercise the backend-to-SDK API path, not only the cache in isolation.
3. Repeated reads without new GPS do not refresh sample age or sequence.
4. Recording off/paused/failed does not disable direct navigation. Active
   batches still contain native GPS records at the supplied input rate.
5. Invalid fix, malformed data, stale GGA with fresh VTG, disconnect, and
   reconnect produce the specified readiness/freshness behavior.
6. Fresh direct GPS cannot revive stale operator status, grant ownership,
   bypass the command lease, or clear a stop latch.
7. Direct readers follow a configured hostname or alternate boat address;
   explicit reader disable and custom port layouts still work.
8. Multiple SDK clients share the backend reader and receive independent,
   immutable snapshots. Reader shutdown/reconnect remains clean.

Run relevant existing recording, SDK, mission, and control regressions. Some
tests import sibling modules; use the repository's test runner or include
both the repository root and `tests` on `PYTHONPATH`. Report real failures
separately from unavailable localhost permissions or pre-existing assertions.

For later live verification, record a short stationary capture and compare
direct GPS and SDK-selected updates by source, sequence, and timestamp. Count
unique valid GPS epochs rather than HTTP polls or TCP chunks. Approximately
10 Hz is a prior observation, not a guaranteed new result. Do not report live
success until it is measured on the running deployment.

## Deliverables

- Integrated backend and SDK changes, with meaningful regression tests.
- Consumer changes in TrajEditUSV if that checkout is available.
- Updated SDK documentation showing how the default direct feed is read,
  how its rate/freshness is inspected, and what happens on source loss.
- A concise report of changed files, passed/failed checks, remaining external
  integration, and which running process must restart to load the update.

Completion means the SDK actually serves direct GPS for navigation. Capturing
10 Hz logs while continuing to steer from 1 Hz positions is not completion.
