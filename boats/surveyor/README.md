# SeaRobotics Surveyor

Endpoint connections, a controller/runtime, sensor collection, JSONL/media logging,
and a standalone HTTP API/Python SDK with route missions are implemented.
`uv run mission-control --boat surveyor` restores Surveyor's Ethernet settings
and opens the same native workspace as Heron: map and track, camera, persistent
controls, Vehicle and Recordings & layers tabs, plots, and replay timeline.
The window starts Surveyor's own backend; it supplies Surveyor telemetry/sensor
fields and Surveyor commands in the common layout. Missing live values remain
unavailable rather than becoming zero. Plot catalogs contain Surveyor fields,
not MAVLink/servo fields from Heron.

```sh
uv run mission-control --boat surveyor
uv run mission-control --boat surveyor --no-sensors
```

`--host`, `--port`, and `--log` override the telemetry endpoint/session log.
The native workspace enables commands, but sends no motion command on startup.
The control panel exposes Standby, joystick thrust/differential thrust,
magnetic heading, Station Keep, HYPACK, Waypoint (the route already
stored onboard), and Go to ERP. There are no manual thrust sliders. Selecting
Thruster requests neutral; enable the joystick to drive. Heading uses the boat's
reported thrust between 0 and 70%, rounded to a whole percent. HYPACK
selects mode `I` and requires an external navigation feed; the workspace does
not generate HYPACK navigation sentences. Its command format comes from the
[HYPACK Common Drivers SeaRobotics PSEAC table](https://amp.xylem.com/m/62451c2079c632b6/original/2026-HYPACK-Common-Drivers.pdf).
Commands also follow the supplied SeaRobotics interface specification 205840
Rev E, pp. 4-5. Thrusters On/Off use `THR_ON`/`THR_OFF` in PSEAC field 5;
Speed uses mode `G` with speed over ground in knots, and Compass Cal uses mode `3`.
Speed targets are bounded to the documented HYCAT vessel envelope of 0-7.5 knots
(an application limit, not an NMEA protocol limit).
Thrusters On requires standby and sends zero targets with the enable command.
Thrusters Off revokes ownership, cancels a mission, latches the software stop,
and sends standby/zero targets with `THR_OFF`. Reset the software stop before
enabling again. It remains available without fresh telemetry or a control scope.
No power state is inferred from sent commands. Surveyor has no implemented
MAVLink-style arm/disarm command. These software controls do not replace the
physical kill switch.

The **Sensor & computer power** section sends documented power commands for
ADCP/ADP, GPS, camera, lidar, depth sounder, side-scan sonar, and DAC. DAC Off
requires confirmation because it cuts supply power; shut Windows down first.
EXO2 is displayed but disabled: the operations manual confirms its power switch,
but neither supplied document identifies its command/output mapping. Do not
assume `EXTERN` or a generic digital output is the EXO2 circuit. The authoritative
device/command catalog lives in `backend/searobotics/commands.py`.
Sensor power writes preserve an existing motion lease and its GPS requirement.
GPS Off is rejected while a GPS-dependent mode is active. Switch power after
stopping an active route mission. Power requests and transmitted outcomes are
shown separately from physical state, which remains unknown until the vessel's
output/status mapping is verified. Reconnect clears request history and does
not replay power commands. Acquisition polling and hardware power are separate.
Joystick enabling requires fresh input and centered sticks. Focus loss pauses
joystick input; missing UI updates or HID input releases the UI's control lease
and requests standby. SDK ownership stays exclusive and is never renewed by UI
observation. Esc/the software kill switch revoke control and request standby.

The joystick mapping is the same as Heron's: left-stick Y controls normalized
thrust and right-stick X controls normalized differential thrust. Each axis is
converted to a percentage and independently capped at +/-70, matching the
reference Surveyor control limits (half stick requests 50%, full stick caps at 70%).
The display uses Heron's independent nonblocking 120 Hz latest-input pipe;
manual command transmission samples the newest HID state at 50 Hz (20 ms
nominal interval), separately from visualization and 20 Hz input recording.
Missed deadlines do not queue or replay old targets. TCP uses `TCP_NODELAY` on
every connection to avoid batching small control sentences. This reduces app-side
latency; it does not alter onboard motor direction-change dwell or make physical
motor response instantaneous. HTTP snapshots read a cached field
catalog and do not wait on Rerun or disk flushing. Repeated constant state/text
values are compacted visually; JSONL/MCAP retain all admitted source events.

The control panel shows requested controls alongside vehicle-reported thrust and
difference, plus the raw `PSEAF`/`PSEAG` fault codes. A transmitted command, reported
Thruster mode or reported target percentage does not demonstrate propeller motion.
Fault letters are preserved without assigning undocumented meanings. Hardware
motor-enable/stop status and the manufacturer's fault-code table are needed if
the boat accepts targets while its thrusters remain stopped.

Map tools edit a local route, mission thrust percentage, and explicit recovery
point. Confirming Start uploads the route then starts it when upload completes;
connection loss/failure never retries or restarts motion. Firmware acknowledgment
and route-completion limitations documented below still apply. The FIU lake
overlay is visual context; this adapter does not claim Heron's geographic guards.

Sessions save JSONL, MCAP and RRD together; the Recordings & layers tab loads
Surveyor JSONL/MCAP or RRD, selects Surveyor fields, and preserves recorded map,
camera and telemetry timing. Loading a replay releases UI control; recorded data
never sends commands. Camera media paths in old JSONL/MCAP logs resolve beside
their source log, so retain the associated media folder. Closing the window stops
its backend, finalizes files and removes its connection record. Standalone API
commands below remain read-only unless `--allow-commands` is explicitly provided.

## Connection layer

Like Heron's `backend/mavlink/`, `backend/searobotics/` separates endpoint settings,
transport, and telemetry decoding. Surveyor uses NMEA-style ASCII sentences over
TCP, independently of Heron's MAVLink controller.

Defaults come from the [old FIU controller](https://github.com/FIU-MoRA-Lab/searobotics_surveyor).
Live telemetry was first verified at `192.168.0.50:8003`. A read-only check on
November 9, 2026, identified port **8001** as Primary (PSEAD operator IDs `1,1`)
and port **8003** as Secondary while Primary retains control (`2,1`). The default
is now **8001**. A successful TCP connection to 8003 alone does not grant control.
The native UI shows operator authority, and motion requests on a known
non-controlling link are rejected. No Windows application is required.

| Endpoint | Default |
| --- | --- |
| Vehicle TCP control and telemetry (Primary) | `192.168.0.50:8001` |
| Camera MJPEG stream | `http://192.168.0.20:5001/video_feed` |
| Lidar JSON measurements | `http://192.168.0.20:5002/data` |
| EXO2 raw text | `http://192.168.0.68:5000/data` |

The laptop uses `192.168.0.200/24`. Selecting `--boat surveyor` runs network setup
before dispatch, using Surveyor's settings independently of Heron. Help and
`--list` skip setup. The standalone telemetry and API backend commands below
also restore these settings when using the default boat host. Pass `--no-ip-setup`
to those standalone commands to retain the current configuration; custom hosts
skip automatic setup.

On macOS the saved USB adapter (`00:e0:4c:68:0a:36`) is identified by MAC address,
so device/service renaming is supported. If the live address or subnet differs,
macOS prompts for administrator authorization; the application never reads or
stores your password. Cancellation or setup failure stops startup. Automatic
Surveyor host configuration currently supports macOS; other systems can configure
the address manually and use `--no-ip-setup`.

To configure the network alone, without opening connections or sending commands:

```sh
uv run python -m boats.surveyor.backend.searobotics.network
uv run python -m boats.surveyor.backend.searobotics.network --dry-run
```

Heron's configuration and restore command are saved in
[../heron/NETWORK.md](../heron/NETWORK.md).

Receive telemetry without sending control commands:

```sh
uv run python -m boats.surveyor.backend --duration 10
uv run python -m boats.surveyor.backend --host 192.168.0.50 --port 8001 --duration 5
```

The command prints one JSON object per valid sentence and exits with failure if
the connection fails or no valid messages arrive. GPS, attitude, and command
status sentences have decoded values; unknown sentences keep their raw fields.
Missing fields remain `null`, and GPS no-fix clears the coordinates. TCP reads
preserve split sentences across reads/timeouts and validate NMEA checksums.

Python connection example:

```python
from boats.surveyor.backend.searobotics.network import SurveyorEndpoints
from boats.surveyor.backend.searobotics.transport import SurveyorTransport
from boats.surveyor.backend.searobotics.telemetry import decode_sentence
from boats.surveyor.backend.sensors import SurveyorSensors

endpoints = SurveyorEndpoints(host="192.168.0.50", port=8001)
with SurveyorTransport(endpoints) as connection:
    message = decode_sentence(connection.receive())
    print(message.values)

# Requires the onboard sensor servers to be running.
with SurveyorSensors(endpoints) as sensors:
    lidar = sensors.get_lidar_data()
    sonde_text = sensors.get_exo2_data()
    # open_camera_stream() returns a requests streaming response to close after use.
```

Connections are explicit and bounded by socket/HTTP timeouts. TCP disconnects
raise `EOFError`; reconnect explicitly to start a new session. Sensor failures
raise requests exceptions. Constructors do not connect or initialize sensors.
Camera/lidar services were unavailable and the legacy EXO2 acquisition host did not
respond during the live check; sensor collection has been verified against
simulated HTTP/MJPEG servers. Live sensor data is still unverified.

## Controller and runtime

`backend/controller/vehicle_control.py` owns current state and explicit commands;
`backend/controller/runtime.py` owns the receiver, connection recovery, control
expiry, and shutdown. The runtime records events by default. It does not change
the laptop's network settings or initialize onboard sensors.

Monitor controller state and save telemetry/lifecycle events without sending commands:

```sh
uv run python -m boats.surveyor.backend --state --duration 10
uv run python -m boats.surveyor.backend --state --duration 10 --log /tmp/surveyor-session.jsonl
```

Use a new log filename each time; existing logs are not overwritten.

```python
from boats.surveyor.backend.controller import ControllerRuntime, SurveyorController

controller = SurveyorController()  # Commands disabled by default.
with ControllerRuntime(controller) as runtime:
    # Connection/reconnection happens in the background; snapshots do not wait.
    snapshot = runtime.snapshot()
```

For a control application, construct `SurveyorController(allow_commands=True)`
and run it inside `ControllerRuntime`. The runtime must stay active while
issuing commands so it can enforce expiry. Standalone controller methods do
not run a watchdog thread themselves.

| Method | Behavior |
| --- | --- |
| `set_standby_mode()` | Request standby, including when telemetry is stale |
| `set_thruster_mode(thrust, thrust_diff)` | Integer base and differential thrust, each within `[-70, 70]` |
| `set_heading_mode(thrust, degrees)` | Integer thrust `[0, 70]`, magnetic heading `[0, 360]` |
| `set_speed_mode(speed_knots, degrees)` | Speed over ground `[0, 7.5]` knots, magnetic heading `[0, 360]`; requires GPS |
| `set_compass_cal_mode()` | Request onboard compass calibration with a motion watchdog |
| `set_power(device, enabled)` | Allowlisted documented circuit and a strict boolean; transmitted does not confirm power |
| `set_station_keep_mode()` | Request station keeping with a fresh GPS fix |
| `set_waypoint_mode()` | Activate the route already stored onboard with a fresh GPS fix |
| `set_hypack_mode()` | Select external HYPACK navigation with a fresh GPS fix |
| `set_erp_mode()` | Request the already configured recovery point with a fresh GPS fix |
| `renew_control()` | Extend the active control lease without sending another command |
| `stop()` / `reset_stop()` | Latch a software stop and request standby / explicitly clear the latch |

Motion commands require a fresh `PSEAD` status (default maximum age: 3 seconds).
All motion modes require a caller heartbeat through `renew_control()` or new
commands within the default 0.75-second lease. Expired control, lost GPS during
navigation, stale status, or recording failure triggers one best-effort standby
request and latches the stop. A new command cannot revive an expired lease;
reset explicitly after resolving the cause. `reset_stop()` sends no command.

Telemetry mode and command outcomes are separate: `transmitted` only means the
TCP write completed, not that the boat accepted or completed the action. Failed
writes are marked `uncertain`, disconnect, and are never retried. Incoming mode
telemetry is not an acknowledgment tied to a specific command. Mode changes
and stop behavior still require hardware validation.

Snapshots contain decoded values, raw sentences, per-sentence ages/staleness,
connection health, invalid-message count, last-command outcome, and recording
errors. GPS/status freshness is independent of unrelated traffic. Disconnect
clears current telemetry; reconnect never replays motion commands. Shutdown
requests standby only if this controller still has an active motion lease.
A software stop cannot guarantee a physical stop over a failed connection.

## Event logging

`backend/recording.py` uses a bounded background queue to keep disk I/O out of
the command/receive path. Default logs go to
`logs/surveyor/<UTC-session-id>/events.jsonl`, respecting `MISSION_CONTROL_DATA_DIR`.
Pass an explicit `SurveyorRecorder(path)` to the controller to select a destination.
`ControllerRuntime(..., record=False)` disables automatic recorder creation.

Events preserve raw/decoded telemetry, rejected invalid sentences, connection
lifecycle, command requests and write outcomes linked by ID, and control-expiry
reasons. Each record has a schema version, boat identity, ground-station Unix
and monotonic timestamps; telemetry also has acquisition time. Unknown onboard
time remains `null`. Queue admission does not imply the record is durable yet.
Normal shutdown drains the queue, flushes, and uses the shared file-publication
utility to sync/publish the `.part` file. Queue/disk failure is visible through
`recording_error` and blocks new motion; standby remains available. Failed
recordings retain `.part` files instead of publishing a complete session.

## Backend API and Python SDK

Start the standalone API (read-only by default):

```sh
uv run python -m boats.surveyor.backend.bridge
```

The backend reuses `backend/bridge/http_server.py`, listens on an ephemeral
loopback port, and prints one readiness JSON record. The bearer token is a
credential: keep that readiness record private. A mode-0600 connection file is
published under `boats/surveyor/.mission-control/connection.json`, respecting
`MISSION_CONTROL_DATA_DIR`. `SURVEYOR_ENDPOINT_FILE` selects an explicit path.
Surveyor never reads Heron's default connection file. Both boats reuse the same
atomic connection-file publication utility. SDK attachment verifies boat identity
and API version even when URL/token are supplied explicitly.

```python
from boats.surveyor.backend.sdk import MissionControl

with MissionControl() as mc:
    print(mc.state())
```

Vehicle commands require an API process started with `--allow-commands`.
`--host`, `--port`, and `--log` override the boat endpoint and event-log path.
The SDK cannot enable commands on a read-only backend. All command bodies,
limits, freshness checks, and logging remain owned by the controller.

The following illustrates the control API for an explicitly enabled and
hardware-validated deployment:

```python
with MissionControl() as mc:
    with mc.control(label="experiment") as control:
        result = control.set_thruster_mode(10, 0)
        # Before control.lease_s elapses, call control.renew() or send a new
        # target; state reads alone do not extend control.
        control.renew()
        control.set_standby_mode()
```

Only one control scope can own the boat. Each scope receives a private capability
separate from the public owner ID shown in state/logs. Scope exit or client close
releases ownership and requests standby if that owner is moving. Idle scopes also
expire. Releasing an old scope is idempotent and cannot stop a newer owner.
The SDK starts no heartbeat thread; lease renewal is explicit. Network failures
are surfaced and neither HTTP commands nor boat writes are automatically retried.

`mc.stop()` revokes the owner and requests a latched software stop, without
requiring that owner's capability. `mc.reset_stop()` clears the latch after
controller checks; it does not restore ownership or start motion. Scope methods
also include heading, station keeping, existing-route activation, and recovery
mode. Route upload and execution use the mission API below.

| Route | Contract |
| --- | --- |
| `GET /state`, `GET /sdk/state` | State, health, public owner, logging errors; neither renews control |
| `GET /sensors/camera.jpg` | Latest fresh JPEG with acquisition timestamp/sequence headers; bearer authentication required |
| `POST /command` | `acquire`, `renew`, `release`, `thruster`, `heading`, `speed`, `compass_cal`, `standby`, `station_keep`, `hypack`, `waypoint`, `erp`, `power`, `stop`, `reset_stop` |
| `POST /command` (missions) | `route_upload`, `mission_start`, `mission_cancel`; each requires control `id` |
| `POST /prepare-quit` | Revoke control and request standby if moving |
| `POST /shutdown` | Prepare quit and shut down the HTTP server/runtime |

Commands use JSON objects with `action`; owned actions also require the scope's
`id`. Thrust uses `thrust`/`thrust_diff`, heading uses `thrust`/`degrees`.
Speed uses `speed_knots`/`degrees`. Power uses `device`/`enabled`; all power
commands require ownership except global thrusters Off. SDK scopes expose
`set_power`, `set_speed_mode`, `set_compass_cal_mode`, and `set_hypack_mode`;
`mc.disable_thrusters()` is available without a scope. Ordinary `mc.stop()` still
requests standby and a latched software stop; it does not switch thruster power.
Successful responses retain the controller's `transmitted` write outcome rather
than claiming physical completion. Surveyor arming semantics are not implemented;
quit preparation reports `arming_supported: false`.

The API defaults to JSONL recording, including public ownership changes,
command correlation IDs, and rejected API actions. Private capabilities are not
written to the event log or returned in state. SIGINT/SIGTERM and managed-parent
stdin EOF shut down the runtime, finalize logs, and remove the connection file
only if it still belongs to that process. A server used by an embedded caller
must be paired with `SurveyorBackend.close()` on exit.

## Route upload and mission execution

`backend/controller/missions.py` owns route validation, paced upload, and mission
state. The existing runtime ticks the state machine without sleeping inside API
requests or holding a lock for the entire upload. No new worker is started for
each mission. Only one mission can upload or execute at a time.

```python
from boats.surveyor.backend.sdk import MissionControl, Route, Waypoint

plan = Route(
    waypoints=(Waypoint(25.75, -80.375), Waypoint(25.751, -80.375)),
    recovery_point=Waypoint(25.749, -80.375),
    throttle_pct=20,
)

# Requires an explicitly command-enabled backend and validated hardware setup.
with MissionControl() as mc:
    with mc.control(label="route experiment") as control:
        mission = control.upload_route(plan)  # Returns immediately; does not start motion.
        upload = mission.wait_until_uploaded(timeout=120)
        mission.start(arrival_radius_m=2, timeout_s=300, mode_timeout_s=10)
        result = mission.wait_until_finished(timeout=310)
```

`Route` accepts 1–256 points (an application limit), a required recovery point,
and an integer throttle percentage in `[1, 70]`. Coordinates are finite WGS84
decimal degrees. Invalid requests are rejected before upload writes. A route
cannot replace an active upload/execution; cancel it first. Request standby
before uploading if manual motion is active.

The upload sends standby, begins file mode with the payload-line count, sends
the throttle configuration, recovery point (index 0), route points (indexes 1+),
ends file mode, and requests standby again. Each body is framed/checksummed once;
degree/minute formatting includes leading zeroes and rounding carry. Upload
frames are paced at least 0.1 seconds apart, with status and control ownership
checked between writes. Actual pacing also depends on the receive-loop tick.

State is exposed as `mc.state()["mission"]` / `mission.status()`:

| Status | Meaning |
| --- | --- |
| `uploading` | Frames are being transmitted; `frames_sent`/`frames_total` show progress |
| `uploaded` | Every frame was written, including final standby; `upload_outcome` is `transmitted` |
| `starting` | Waypoint-mode request was written; waiting for a newer `PSEAD` reporting `W` |
| `running` | Waypoint mode was observed; fresh GPS samples estimate sequential waypoint arrivals |
| `completed` | Every point was observed inside the arrival radius and standby was transmitted |
| `cancelled`, `failed` | Execution/upload ended with a recorded reason |

There is no verified upload acknowledgment in the reference library.
`upload_confirmed` and `completion_confirmed` remain false; completion is labeled
`gps_proximity_estimate`, not an onboard completion acknowledgment. The code does
not infer meanings for undocumented `PSEAF`/`PSEAJ` fields. Hardware validation
of the upload/mission protocol is still required before live operation.

Starting requires a completed upload in the same connection generation plus
fresh status/GPS. GPS observations already present at start are not counted as
new progress. Each new GPS sample can advance at most one waypoint. Mode-start
timeout, execution timeout, lost GPS, unexpected mode changes, stale status,
recording failure, or connection loss abort execution. Where the same connection
is still available, failure requests a latched software stop. Reconnecting never
replays an upload or starts motion; upload again before starting a route.

`mission.cancel()` requests standby for an active upload/execution. Aborting an
upload does not send the file-end/commit command for the partial payload. Mission
IDs protect against cancelling a replacement. `mc.stop()`, control release/expiry,
and backend shutdown also cancel active missions. Releasing a scope after a
completed upload retains that route; another scope can attach with
`control.mission(mission_id)` and explicitly start it on the same connection.

The SDK's `wait_until_uploaded()` and `wait_until_finished()` explicitly renew
their owning scope while waiting. Bare status polling does not. Timeout or
interruption of those SDK waits attempts cancellation of that mission and
preserves the original error. Ownership loss cannot be recovered by a stale
handle. Logs correlate mission transitions and upload frames to command IDs,
and record estimated waypoint arrivals with their GPS acquisition timestamps.

## Sensor collection

The standalone API starts independent camera, lidar, and EXO2 workers by default.
Each owns its HTTP session, bounded requests, retry backoff, and health state.
Sensor network I/O does not hold the controller/API locks. An unavailable sensor
does not prevent telemetry, manual commands, or route execution. EXO2 is optional;
it is not a prerequisite for controlling the boat.

The boat is controlled directly at `192.168.0.50:8001`. The Windows application is
not required. The old repository used `192.168.0.68:5000` as an EXO2 acquisition
service; that service can run on another suitable host and its URL can be changed.
The app does not install/start services on the Pi or Windows machine, power the
sonde while its output mapping is unknown, change its configuration, or issue the legacy `init` command. EXO2 polling
does issue the read-only `para` and `data` queries through its acquisition server.

```sh
# Optional camera/lidar collection while EXO2 is disconnected:
uv run python -m boats.surveyor.backend.bridge --sensors camera lidar

# Boat-only backend; no sensor network traffic:
uv run python -m boats.surveyor.backend.bridge --sensors

# Example alternate acquisition host (must actually serve EXO2 there):
uv run python -m boats.surveyor.backend.bridge --exo2-url http://192.168.0.20:5000/data
```

`--camera-url` and `--lidar-url` override those endpoints too. Sensor URLs must be
HTTP(S), without embedded credentials/query strings, and redirects are not followed.
For embedded use, pass `SensorService(endpoints, enabled=(...))` to
`SurveyorBackend(..., sensors=service)`. Without a service, embedded backends do
not start sensor requests and their `sensors` state is empty.

```python
from pathlib import Path
from boats.surveyor.backend.sdk import MissionControl

with MissionControl() as mc:
    sensors = mc.sensors()  # Cached snapshots; never polls hardware directly.
    lidar = sensors["lidar"]
    if lidar["fresh"]:
        distances = lidar["data"]["distances_m"]
    if sensors["camera"]["fresh"]:
        frame = mc.camera_frame()
        Path("/tmp/surveyor-camera.jpg").write_bytes(frame.jpeg)
        print(frame.sequence, frame.acquired_ns)
```

Each snapshot includes `enabled`, `connected`, `status`, `fresh`/`stale`, age,
ground-station acquisition time, sequence number, last error, failure count, and
last valid data. Default stale age is 3 seconds. Status distinguishes `disabled`,
`waiting`, `healthy`, `no_returns` (lidar), `unavailable`, `stale`, and `closed`.
Cached old data is retained for inspection; consumers must check freshness.
The servers provide no trustworthy source timestamps, so freshness describes
HTTP/frame acquisition, not proven sensor acquisition time. Cached data inside
an onboard server cannot be detected from the legacy payload alone.

### Lidar

The legacy `/data` format is exactly 360 distances in metres. The API retains
the raw vector, exposes angles 0–359, and converts zero/no-return entries to
`null` in the normalized vector. Negative/non-finite values or another shape
are rejected. All-zero scans report `no_returns`; they are not treated as a
clear path. The coordinate frame is the sensor frame; mounting/orientation has
not been verified and this layer provides no collision-avoidance behavior.

### EXO2

Both the plain-text server and Flask JSON envelopes (`response` for `para`,
`data` for samples) are supported. Parameter order is queried for each sample;
readings are emitted as an ordered list with code, name, unit, numeric value,
and raw token. Count mismatch, non-finite measurements, or malformed responses
report an error rather than relabeling values. Duplicate codes retain their
positions. Unknown codes are retained with unknown units.

`backend/exo2_parameters.json` records 65 parameter definitions from the legacy
repository. Metadata is labeled `legacy_reference` and still needs verification
against the connected sonde/configuration. Date/time tokens keep their raw values
and declared formats; they are not converted into guessed Unix timestamps.

### Camera and recording

MJPEG JPEGs are parsed across arbitrary chunks, validated with Pillow, and kept
as a latest-frame cache. Frame size is limited to 2 MB and dimensions to 16 million
pixels. Authenticated `GET /sensors/camera.jpg` serves a fresh frame with
`X-Acquired-Timestamp-Ns` and `X-Frame-Sequence`; stale/unavailable frames return
503 and live responses are not cached. The native workspace forwards fresh frames
to the common Rerun camera view.

Lidar/EXO2 samples are polled and logged at approximately 1 Hz by default. Camera
state updates for each parsed frame; default recordings sample frames at most
once per second. JPEG files go beside the session under
`<log-stem>_media/camera/`; JSONL events contain relative paths, byte counts,
sequences, and acquisition timestamps. Copy that media directory with the log.
Image files are written/synced on the camera worker and published before their
event is queued. This is sampled image recording, not a full-rate video file.
Sensor workers stop before the JSONL recorder is drained/finalized.

Sensor failures are logged on status/error changes with bounded retry backoff.
Recording failures remain visible in the shared `recording_error` and follow
the controller's existing logging-failure stop policy. Missing sensor hardware
alone does not trigger that policy.

The reference setup describes the Pi at `192.168.0.20`, but supplies no SSH login
credentials. Live camera/lidar verification requires access to start/check the
onboard services. EXO2 additionally requires a connected, powered sonde and a
reachable acquisition service. The original Windows control application is
independent of this requirement.

## Remaining integration

Full old-controller feature coverage is the target. Live sensor verification,
onboard sensor-service deployment, standalone lidar scan visualization, and
experiment batch integration remain. Reuse the existing onboard sensor servers initially;
validate their behavior before replacing them. Keep the old repository as a
protocol reference rather than adding its runtime/dependency stack.

Reuse the shared map renderer and basemap infrastructure. Keep Surveyor's missions,
locations, settings and saved layouts separate. Running alongside Heron will use a
separate backend and app window; no shared control interface is required.
