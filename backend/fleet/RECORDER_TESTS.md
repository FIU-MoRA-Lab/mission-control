# Recorder → SQLite → DTN7 → Rerun verification

Tested on the physical Mac and ARM64 Pi on December 15, 2026. The Pi uses the
installed minimal Python environment; Rerun export uses the Mac checkout.

## Results

- The shared Pi `SessionRecorder` wrote 1,000 complete synthetic eight-float
  records, with source boot timestamps and metadata, into the fleet SQLite archive.
- The data tunnel was disconnected. All local API handoffs completed; DTN7 kept
  the bundles in sled. The Pi service restarted while offline with those bundles.
- Reconnection delivered all 1,000 records while the Python sender was SIGSTOP'd.
  DTN7 performed forwarding independently. After Python resumed, all 1,000 archive
  acknowledgements returned. The measured disconnect lasted about 8.7 seconds.
- The Mac exported those same 1,000 records to
  [recorder-pi-history.rrd](../../state/fleet/recorder-pi-history.rrd).
  The Rerun reader counted exactly 1,000 metadata rows with source boot clocks and
  agent entity paths. `rerun rrd verify` passed. The file is about 726 kB.
- `gcs/planner_test` sent an addressed message to `pi/worker_test`; the Pi read it
  and replied. The planner received the reply with the matching request ID.
- A separate actual Pi recorder kept collecting in all three file states:
  paused, recording, and saved. All three records reached the Mac without errors.
- The native three-node test carried full recorder records and a fragmented 150 kB
  payload through a relay restart with the source offline. An addressed agent
  message and archive acknowledgements returned through the relay after the source
  rejoined. The relay's application journal stayed empty for transit data.

Raw evidence: [recorder-rerun-report.json](../../state/fleet/recorder-rerun-report.json),
[dtn7-recorder-recovery.json](../../state/fleet/dtn7-recorder-recovery.json), and
[final archive audit](../../state/fleet/recorder-final-audit.json).

## Native sled issue found and fixed

The first new recorder recovery run exposed a pre-existing stale metadata entry
in upstream DTN7 v0.21.0: it referenced a body that had already been removed. An
unconditional lookup unwrap could panic and stop queued forwarding. A concurrent
stale metadata update could also revive a previously deleted entry.

The checked-in [dtn7-sled.patch](dtn7-sled.patch) makes missing-body/metadata
lookups return `None` and rejects attempts to revive deleted metadata. Two focused
Rust regression tests pass. Both Mac and Pi binaries were rebuilt from the pinned
upstream commit plus that patch; the build manifest records executable and patch
SHA-256 hashes. The builder rejects additional tracked source changes.

Installing the fixes recovered the original stalled 1,000 records from their
existing native queue. The fresh 1,000-record recovery test above then passed.
The final audit checks **both sets: 2,000 records, identical IDs and payload hashes,
and 2,000 destination archive receipts**. Nothing was re-created from the Python
archive to make the forwarding test pass.

## Other checks

114 combined Python regressions passed, including recorder clocks, file lifecycle,
sensor recording, fleet deployment, Rerun integration and all boat workspaces.
A further 60 affected regressions passed after the final status/display edits.
Native relay/message integration passed, as did both Rust sled regressions.
The frontend passed `cargo check --offline` and a release build.

Unit tests explicitly cover archive-before-projection failure handling, no replay
feedback loop, recipient/expiry filtering, and continuous archive capture while
manual files are paused/saved. Workspace tests check that history does not arm a
vehicle or require a live vehicle socket. Real boat radio association, physical
three-boat range and power-loss recovery were not tested.

The Pi's normal health producer remains enabled; test producers are finite.
Existing archives and persistent DTN7 stores remain outside versioned releases.


## Final local API handoff recovery

An additional restart check exposed an unconfirmed local API intent whose native
metadata survived without its body. The adapter now renews only that unconfirmed
intent's BPv7 ID, retaining the same authenticated frame and immutable record IDs.
It verifies readable, CRC-valid retained bytes or a completed native tombstone
before clearing its local packet. It never replays packets already handed off.
Focused tests cover metadata-only retention, successful retention, completed
forwarding, and renewed local submission without duplicate archive writes.

The native metadata API also supports exact-ID lookups, avoiding an ever-growing
full metadata response for each handoff. Original Mac/Pi recording evidence above
remains from December 15; subsequent updates require the Pi to be connected again.
