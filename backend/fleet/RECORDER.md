# One recorder for SQLite, DTN7 and Rerun

The shared recorder now uses SQLite as its durable communication history.
DTN7 forwards those committed records between computers, including through relays.
Rerun reads the committed history for display and `.rrd` export.

```text
boat telemetry / sensors / local events
                 ↓
       shared recorder worker
                 ↓
       SQLite communication archive
          ↙                    ↘
    Rerun history        DTN7 persistent bundles
                              ↓
                    peer / relay / shore
                              ↓
                      destination SQLite
                              ↓
                       destination Rerun
```

## In the boat app

With the installed `boats` fleet, the normal app launch automatically finds its
DTN7 config. Heron/BlueBoat use the shared `SessionRecorder`; Surveyor's event
recorder uses the same archive adapter. The native backend entry points also
configure the archive when launched directly by the frontend.

```sh
uv run mission-control --boat heron
uv run mission-control --boat blueboat
uv run mission-control --boat surveyor
```

**SQLite communication history keeps running while file recording is paused or
saved.** The Record/Pause/Save controls manage MCAP, JSONL and RRD files. Closing
the backend stops that backend's capture; the independently installed fleet
service continues acquiring its configured producers and forwarding its queue.

Use a distinct agent ID for each simultaneous boat/program:

```sh
uv run mission-control --boat heron --agent heron_01
```

Override the default fleet with `--fleet-config /path/to/node.json`. To run without
the communication archive, use `--no-fleet`. Those flags also work on the boat
backend and `mission-recorder` command lines. Changing Python backend code takes
effect on the next app/backend launch.

Both workspaces tail committed archive rows into Rerun. Fields are grouped under:

```text
/agents/<origin-node>/<agent>/<destination>/<original-topic>/...
```

Original timestamps, source clock, metadata and nonfinite numeric markers are
preserved. Boot clocks are scoped to the source agent and archive session. Delayed
history goes only to visualization; it never updates the live controller state or
renews control leases. Projected records cannot be re-archived and sent in a loop.
The workspace initially reads the latest 1,000 journal positions, then follows new
records. Export explicitly when you need older history.

## Open SQLite history in Rerun

On the Mac, using the checkout environment with the Rerun SDK:

```sh
uv run python -m backend.fleet \
  --config "$HOME/.local/share/mission-fleet/boats/current/node.json" \
  rerun --origin pi --output state/fleet/pi-history.rrd
```

Open the resulting file in Rerun/Mission Control. Add `--agent NAME` or
`--stream /sensors/NAME` to select a stream. `--after INDEX` selects a journal
position; the default is the beginning of history. `--follow` keeps the export
running until Ctrl+C, and `--connect rerun+http://127.0.0.1:PORT/proxy` optionally
streams to an already running Rerun receiver while saving the file.

## From a Python agent or sensor program

On the Pi, use the installed `current/.venv/bin/python` from its `current/app`
directory. A SQLite-only recorder needs no Rerun, MCAP or MAVLink dependency:

```python
from boats.bluerobotics.backend.logger.session_recorder import SessionRecorder

with SessionRecorder(
    formats=("sqlite",), auto_path=False,
    fleet_config="../node.json", fleet_agent="water_agent",
) as recorder:
    recorder.log_sensor("water", {"temperature": 21.5, "channels": [1.2, 3.4]})
    recorder.flush()  # Wait until the archive transaction commits.
    recorder.send_message("gcs", {"event": "sample_ready"}, recipient="planner", ttl=300)
```

On a full backend, add `fleet_config=...` and `fleet_agent=...` to any existing
`SessionRecorder`; its usual MAVLink, input and sensor methods are unchanged.
`MISSION_CONTROL_FLEET_CONFIG` and `MISSION_CONTROL_AGENT_ID` set process defaults
for SDK users. The app configures those defaults automatically.

The normal fleet daemon's configured sensor producers also use this archive
adapter. Existing `/sensors/<id>` journal stream names remain valid, and
`export --sensor-jsonl` still works with the complete record envelope.

## Agent messages

```python
message = recorder.send_message(
    "pi", {"task": "collect_water_sample"}, recipient="worker", ttl=300,
)
for row in recorder.messages(after=last_index):
    print(row["origin"], row["sample"]["agent"], row["sample"]["data"])
    last_index = row["index"]
```

The destination is a fleet **node**, such as `pi` or `gcs`. `recipient` optionally
selects a program/agent on that node. Sending commits to local SQLite before
returning; DTN7 delivers asynchronously. Reads exclude expired messages and other
recipients and do not consume/delete history. Save the last index in the agent's
own state when you need restartable consumption. Consumers must make their own
actions idempotent; repeated reads are allowed. Nothing executes automatically.

Equivalent CLI commands:

```sh
uv run python -m backend.fleet --config /path/to/node.json \
  send --agent planner --to pi --recipient worker --ttl 300 \
  --json '{"task":"collect_water_sample"}'
uv run python -m backend.fleet --config /path/to/node.json \
  messages --agent worker --after 0
```

Records normally go to `destination` (`gcs` by default). To distribute recorded
observations to several nodes, set `record_destinations: ["gcs", "boat_b"]` in
the inventory and reinstall, or use `fleet_destinations` in `SessionRecorder`.
Each recipient has its own archive receipt. DTN7's configured topology determines
which peers/relays carry them; agents never need to implement relay logic.

## Acceptance and file behavior

Recorder input queues are bounded. SQLite writes run on the recorder worker,
with batches up to 128 records and FULL-synchronous transactions. `write` queues a
record; `flush` waits for its durable archive commit. Do not treat a queued reading
as committed before that point. A hard crash can lose pre-commit queue contents.
Queue exhaustion and archive errors are reported. If SQLite fails, the shared
recorder retains its failed in-memory batch, rejects new admissions, and reports
that records remain uncommitted; it does not publish them as committed file data.

The Rerun/MCAP/JSONL files are projections alongside the archive. They can be
regenerated from committed history; saving a file does not stop communication.
Experiment copies do not write a second outbound archive when the parent recorder
already provides continuous communication history.

Camera events preserve their metadata and local media references. Shipping image
files themselves still requires an explicit chunking/media adapter; this does not
turn local file paths into transported image bytes.

Watch archive quota, disk space and destination `pending` counts. Existing history
and the DTN7 store live outside versioned releases. See [REFERENCE](REFERENCE.md)
for native retention, bandwidth and trust details, and
[RECORDER_TESTS](RECORDER_TESTS.md) for physical Mac/Pi verification.
