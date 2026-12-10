# SeaRobotics Surveyor

Endpoint connections, a controller/runtime, sensor collection, three-format logging,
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
reported thrust between 0 and 100%, rounded to a whole percent. HYPACK
selects mode `I` and requires an external navigation feed; the workspace does
not generate HYPACK navigation sentences. Its command format comes from the
[HYPACK Common Drivers SeaRobotics PSEAC table](https://amp.xylem.com/m/62451c2079c632b6/original/2026-HYPACK-Common-Drivers.pdf).
Commands also follow the supplied SeaRobotics interface specification 205840
Rev E, pp. 4-5. Thrusters On/Off use `THR_ON`/`THR_OFF` in PSEAC field 5;
Speed uses mode `G` with speed over ground in knots, and Compass Cal uses mode `3`.
Speed targets are bounded to the documented HYCAT vessel envelope of 0-7.5 knots
(an application limit, not an NMEA protocol limit).
The Data layers tab includes requested/sent/reported thrust plots, GPS speed over
ground in knots and km/h, commanded speed targets, course/heading, GPS position
and quality, and attitude. The live header shows GPS speed in m/s when VTG and
the GPS fix are fresh.
Thrusters On requests standby first when a control mode is active, then sends
zero targets with the enable command.
Thrusters Off revokes ownership, cancels a mission, and sends standby/zero
targets with `THR_OFF`. It is a reversible power safety control; select On to
send `THR_ON` and return to standby. The emergency Stop is separate: it latches
the software stop, sends five zero-thrust NMEA commands, then requests standby.
Reset that latch explicitly before issuing motion commands. Thrusters Off
remains available without fresh telemetry or a control scope.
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
converted to its full percentage range independently, up to +/-100%.
The display uses Heron's independent nonblocking 120 Hz latest-input pipe;
manual command transmission samples the newest HID state at 20 Hz (50 ms
nominal interval), separately from visualization and 20 Hz input recording.
This is the laptop transmission schedule. Offline inspection of the installed
`asv121` identified a separate nominal 5 Hz gate for forwarding routine thrust
and differential targets to the low-level controller; the passive port-8002
recording measured approximately 4.8 Hz. The application's 20 Hz default does
not establish 20 Hz target application at the motors. The derivation and evidence are in
[Onboard computer architecture](ONBOARD_COMPUTER_ARCHITECTURE.md#thrust-and-differential-command-rates).
The [December 2 command-rate investigation](CONTROL_COMMAND_RATE_INVESTIGATION_2026-12-02.md)
documents the low-level nominal 20 Hz thrust schedule and offline 10/20 Hz
forwarding candidates. The [20 Hz implementation record](CONTROL_RATE_UPDATE_2026-12-02.md)
documents the SDK/joystick change and the prepared onboard candidate, which
has not been installed or hardware-tested.
That record also documents the latest measured input delay, the proposed
onboard deployment scope, validation steps, and rollback procedure.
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

Every recorded session saves JSONL, MCAP and RRD together; the Recordings & layers tab loads
Surveyor JSONL/MCAP or RRD, selects Surveyor fields, and preserves recorded map,
camera and telemetry timing. Loading a replay releases UI control; recorded data
never sends commands. Camera media paths in old JSONL/MCAP logs resolve beside
their source log, so retain the associated media folder. Closing the window stops
its backend, finalizes files and removes its connection record. Standalone API
commands below remain read-only unless `--allow-commands` is explicitly provided.

## Connection layer

For the onboard process diagram, startup sequence, port map, file inventory,
and the distinction between native device rates and operator reporting, see
[Onboard computer architecture](ONBOARD_COMPUTER_ARCHITECTURE.md). The
[controller telemetry update record](CONTROLLER_TELEMETRY_UPDATE_2026-11-24.md)
documents the saved original installation and the unchanged onboard settings.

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
the connection fails or no valid messages arrive. GPS fix, position, course,
and speed; PSEAA attitude/IMU values; and PSEAD control status are decoded into
named values. Every sentence also retains its raw text and positional fields.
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
| `set_thruster_mode(thrust, thrust_diff)` | Integer base and differential thrust, each within `[-100, 100]` |
| `set_heading_mode(thrust, degrees)` | Integer thrust `[0, 100]`, magnetic heading `[0, 360]` |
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
navigation, stale status, or lost control authority triggers one best-effort standby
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
the command/receive path. Each session writes `events.jsonl`, `events.mcap`,
and `events.rrd` beside one another. Default logs go to
`logs/surveyor/<UTC-session-id>/events.jsonl`, respecting `MISSION_CONTROL_DATA_DIR`.
Pass an explicit `SurveyorRecorder(path)` to the controller to select a destination.
`ControllerRuntime(..., record=False)` disables automatic recorder creation.

On the default vessel, the runtime also opens receive-only device connections
from the verified onboard `COMM.cfg`: low-level controller `8002`, GPS `8200`, thruster bus `8201`, Orientus
IMU `8204`, battery bus `8205`, and RC interface `8208`. Every incoming byte is
recorded at its existing native rate, without a polling delay or deduplication.
Live checks on November 24, 2026 measured GGA/VTG, RC PSEAJ and low-level
controller PSEAA at **10 Hz**. Low-level PSEAB, PSEAD, PSEAE, PSEAF and PTQM0/1
arrive at approximately **2 Hz**, while the operator telemetry stream remains
approximately **1 Hz**. These are rates
already produced by the installed devices, not a claim that every device has
been reconfigured to its hardware maximum. The native readers never send data.

`native_stream_bytes` events retain exact base64 bytes, source/host/port,
connection ID, sequence, byte offset and acquisition timestamps. Concatenate
decoded payloads in byte-offset order within each connection to reconstruct a
stream; TCP chunks are not packet boundaries. Binary IMU, battery and thruster
protocols remain raw, rather than being assigned guessed units or fields.
Controller/GPS/RC NMEA additionally produces `native_telemetry` events with raw sentences
and decoded fields. JSONL, MCAP and RRD all retain the native data. MCAP topics
and RRD paths are grouped under `/surveyor/native/<source>/`; choose **Native
device telemetry** or **GPS position and quality** to plot decoded native data.
The **Attitude and motion**, **Heading and course**, **Battery and power** and
**Control chain** presets also include native controller fields.

Recordings retain **both** GPS feeds independently, even though the Python
SDK selects direct GPS for navigation:

| Feed | JSONL event | MCAP channel | Rerun position channel example |
| --- | --- | --- | --- |
| Operator/controller output, approximately 1 Hz | `telemetry` with `sentence_type="GPGGA"` | `/surveyor/telemetry` | `/surveyor/GPGGA/latitude_deg` |
| Direct GPS, previously measured near 10 Hz | `native_telemetry` with `source="gps"` and `sentence_type="GPGGA"` | `/surveyor/native/gps/native_telemetry` | `/surveyor/native/gps/GPGGA/latitude_deg` |

Longitude, fix quality and other decoded fields follow the same distinct
paths; speed uses `GPVTG`/`GNVTG`, and `GNGGA` positions retain their talker name.
Both feeds retain their own acquisition timestamps. The SDK cache does not
replace, merge, or downsample these recording events; repeated identical
messages are still recorded. The same separation applies to experiment batches
while manual recording is paused. Actual rates depend on received data.

Read-only inspection of the installed `asv121` program found that its operator
publishing loop compares elapsed ticks with one full second before publishing
the batch (`0xb6ec`–`0xb70c`). This gate is compiled into the program; the
`PSEAY` handler does not change it. Increasing the operator port's own rate
would therefore require a verified controller software change/update. Reading
port `8002` captures controller-generated messages before that slower forwarding
step, without modifying the onboard software or its control loop.

Native feed state, byte counts, receive age and connection errors are exposed
in `telemetry_sources` and the UI's **Native telemetry recording** panel.
Unavailable feeds reconnect independently; their bytes cannot refresh control
authority, control-link freshness or navigation state. Thrust commands still
use the primary control connection. Manual Record/Pause/Save and experiment
batches retain their existing behavior, including fail-visible queue overflow.
Recording runs independently of vehicle control. Paused, saved, disabled, or
failed recording does not prevent mode selection, joystick input, SDK control,
or mission execution, and commands do not automatically resume recording.
Queue, disk, and writer errors remain visible in `recording_error`; they do
not reject commands, revoke ownership, latch a stop, or disconnect telemetry.
Control authority, fresh status/GPS where required, input leases, and stop
interlocks continue to govern control. Explicit recording operations can
report failure without disabling control.
Surveyor autoconnect starts the native readers on the configured boat host,
including direct GPS on port 8200. Changing `--host` also moves those readers;
it does not silently disable them. For a different device-port layout, supply
`SurveyorEndpoints(host=..., telemetry_ports=(("gps", 8200), ...))`. Set
`telemetry_ports=()` to disable native readers explicitly. Native reader health
is available in `/sdk/state` under `telemetry_sources`. The backend also exposes
the latest direct GPS in `navigation`; the Python SDK uses it for navigation
by default. Operator telemetry remains separate for command authority and
onboard mission monitoring.

Each JSONL line and MCAP message is one event. A telemetry event keeps the
complete raw NMEA sentence, its original positional field array, and decoded
named values together. The RRD stores every named decoded NMEA value as a typed
field sample, including explicit nulls, and records per-field descriptions,
units, and sentence type. It also keeps the raw sentence on its recording
timeline for inspection. This does not turn one NMEA sentence into multiple
JSONL rows; the RRD exposes each named field as its own signal for tables and
plots.

See the [recording checklist](RECORDING_CHECKLIST.md) for each recoverable field,
its JSONL/MCAP and RRD representation, and current telemetry gaps.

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

### Waypoint missions from Python

With the Surveyor workspace open, run the complete live mission template from a
second terminal:

```sh
uv run python boats/surveyor/experiments/motion/waypoint_mission_template.py
```

Edit its ordered `Waypoint` coordinates, recovery point, and `throttle_pct`
before running. The SDK upload publishes the route to the open workspace; the
map displays a translucent directional path, numbered waypoints, and the
recovery point. Uploading prepares the route; `mission.start()` requests
waypoint mode and starts motion. Surveyor route missions use throttle percent,
not a target speed in m/s. The complete editable example is
[`waypoint_mission_template.py`](experiments/motion/waypoint_mission_template.py).

The map's **Load route** picker accepts JSON, GeoJSON, and CSV. GeoJSON path
coordinates are read in longitude/latitude order; CSV needs a header with
`lat,lon` or `latitude,longitude` columns. For CSV, set a recovery point in the
map before loading, or choose **Set recovery to current GPS** afterward. In
Python, `Route.from_file("route.geojson")` reads a route that includes its
recovery point; for CSV or files without one, pass it explicitly, for example
`Route.from_file("route.csv", recovery_point=Waypoint(25.7581, -80.3736))`.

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

### SDK direct GPS navigation

`MissionControl.state()` uses the shared direct GPS reader on the configured
boat host, port **8200**, by default. Existing SDK consumers of `messages`
(`GPGGA`/`GNGGA`, `GPVTG`/`GNVTG`), GPS fields in `values`, and `gps_ready`
therefore receive direct GPS rather than 1 Hz operator positions. GLL vessel-center
positions are excluded from this view to avoid mixing coordinate references.
No separate connection in the experiment is needed.

```python
from boats.surveyor.backend.sdk import MissionControl

with MissionControl.connect() as mc:
    state = mc.state()
    nav = state["navigation"]  # Also available as mc.navigation().
    if nav["ready"]:
        fix = nav["position"]
        print(fix["values"]["latitude_deg"], fix["values"]["longitude_deg"])
        print(fix["source"], fix["port"], fix["sequence"], fix["received_ns"], fix["age_s"])
```

The direct source was previously measured near **10 Hz**; this is not a
promise of achieved hardware rate. Polling returns the latest sample and does
not refresh its timestamp or sequence. Poll often enough to consume new fixes;
an experiment that reads position only every 2.2 seconds still has that limitation.
GGA supplies position/quality/UTC time; VTG supplies independently aged speed/course.
Both `GP` and `GN` talkers are supported. The SDK does not replace magnetic
heading feedback with GPS course over ground.

A position becomes stale after **0.5 seconds** (five nominal 10 Hz periods).
No fix, source disconnect, or stale position makes `gps_ready=False` immediately
on the next read. Invalid/stale position or speed fields are omitted from
merged `values`; inspect the corresponding message for its age and validity.
The SDK's `messages` aliases include only the newest fresh, valid position
and speed messages; historical/stale/invalid samples remain visible in
`navigation.position`, `navigation.speed`, and `navigation.messages`.
Malformed messages and repeated identical GGA epochs do not refresh a fix.
Direct source loss does not silently fall back to operator GPS. Use
`mc.state(gps_source="operator")` explicitly for the legacy view; direct-mode
snapshots also retain operator GPS under `operator_navigation`.

The standalone HTTP backend's `/sdk/state` retains its operator `messages`/`values`
and provides direct samples in the additional `navigation` object. The Python
SDK projects that object into its familiar navigation fields. The UI workspace
also uses this direct view for position, speed, fix quality, satellites and
the map marker/track. Its responses preserve operator GPS in `operator_navigation`.
Raw HTTP clients should read `navigation` for explicit source provenance.
The direct cache runs even when
recording is off, paused, saved, or failing. Control status, link freshness,
ownership, leases and stop interlocks always remain operator-derived; onboard
mission execution/arrival monitoring retains its existing operator GPS source.
Restart the updated backend and restart/reimport SDK clients to load the change.

The live map updates at the direct GPS rate, including while recording is
paused, and uses each fix's receive timestamp. Operator GGA/GLL messages remain
in their recording channels but cannot move or clear the main direct-GPS map
marker. Stale or invalid direct GPS clears position availability instead of
falling back to operator coordinates. Heading and control status keep their
existing sources. Both raw GPS feeds remain separately recorded.

### Simple SDK targets

The high-level Surveyor SDK offers Heron-style `set()`, `hold()`, `move()`, and
`stop()` calls while retaining Surveyor's native units and onboard NMEA modes:

```python
from boats.surveyor.backend.sdk import MissionControl

with MissionControl.connect() as mc:
    with mc.control(label="experiment") as control:
        control.set(thrust_pct=20, thrust_diff_pct=0)  # PSEAC T
        control.hold(3, thrust_pct=25, heading_deg=90)  # PSEAC C
        control.move(speed_knots=1.5, heading_deg=90, duration_s=5)  # PSEAC G
        control.move(thrust_pct=25, heading_deg=180, duration_s=3)  # PSEAC C
        control.stop()  # Standby for this owner; keeps the scope available.
```

`set()` accepts exactly one pair: `thrust_pct`/`thrust_diff_pct` (difference defaults to 0),
`thrust_pct`/`heading_deg`, or `speed_knots`/`heading_deg`. Direct thrust and
differential thrust are integers in `[-100, 100]`; heading-mode thrust is an
integer in `[0, 100]`. Magnetic heading is an integer in `[0, 360]`; speed is
`[0, 7.5]` knots and requires fresh GPS. Values pass to the existing native
commands without normalization, unit conversion, or an added backend controller.
The original `set_thruster_mode`, `set_heading_mode`, and `set_speed_mode`
methods remain available.

`hold(seconds, **target)` and `move(...)` block and refresh native targets at
`rate_hz` (default 20 Hz). Their duration runs in the calling SDK process;
completion or interruption requests standby. If the caller
stalls or disconnects, the existing backend watchdog expires the command and
latches the stop. `set()` alone still requires explicit renewal before
`control.lease_s` expires. Successful writes confirm transmission, not measured
speed or completed travel. Scope `control.stop()` requests standby; global
`mc.stop()` retains its emergency-stop behavior.

For changing programmatic input, `control.stream(targets)` samples an iterable
of `set()` argument mappings at a default 20 Hz, then requests standby on
completion or interruption. It accepts `rate_hz` like `hold()` and `move()`;
the requested period must be shorter than the control lease. For example:

```python
with MissionControl.connect() as mc:
    with mc.control(label="streamed input") as control:
        control.stream(
            {"thrust_pct": thrust, "thrust_diff_pct": 0}
            for thrust in (0, 10, 20, 10, 0)
        )
```

Timing runs in the caller. Computation, network, and server work can reduce
achieved rates. The next input is sampled at the send deadline; missed
deadlines do not cause a burst of catch-up commands. Single `set()` and native
mode calls remain immediate, one-command operations. These application rates
do not change the onboard supervisor's forwarding rate by themselves.

Only one control scope can own the boat. Each scope receives a private capability
separate from the public owner ID shown in state/logs. Scope exit or client close
releases ownership and requests standby if that owner is moving. Idle scopes also
expire. Releasing an old scope is idempotent and cannot stop a newer owner.
The SDK starts no heartbeat thread; lease renewal is explicit. Network failures
are surfaced and neither HTTP commands nor boat writes are automatically retried.

`mc.stop()` revokes the owner, sends five zero-thrust commands, and requests a
latched software stop, without requiring that owner's capability.
`mc.reset_stop()` clears the latch after controller checks; it does not restore
ownership or start motion. Scope methods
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
`mc.disable_thrusters()` is available without a scope and can be reversed with
`set_power("thrusters", True)`. `mc.stop()` is the emergency action: it sends
repeated zero-thrust commands and latches the software stop; it does not switch
thruster power.
Successful responses retain the controller's `transmitted` write outcome rather
than claiming physical completion. Surveyor arming semantics are not implemented;
quit preparation reports `arming_supported: false`.

The API defaults to JSONL, MCAP and RRD recording, including public ownership changes,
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
and an integer throttle percentage in `[1, 100]`. Coordinates are finite WGS84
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
or connection loss abort execution. Where the same connection
is still available, failure requests a latched software stop. Reconnecting never
replays an upload or starts motion; upload again before starting a route.
After waypoint mode has been observed, station keeping (`R`) at the final
waypoint starts a **five-second arrival confirmation window**, provided all
previous waypoints were reached. GPS and mode reports arrive separately; a
previously processed GPS sample is not required to update again in the same
control tick as the mode report. The mission waits for subsequent fresh GPS
samples inside the requested arrival radius. It fails if confirmation times
out, GPS is lost, or another unexpected mode is reported. Station keeping before
the final waypoint still fails immediately. This remains a GPS arrival
estimate rather than a firmware completion acknowledgment.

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
Sensor workers stop before the event recorder is drained and all three formats
are finalized.

Sensor failures are logged on status/error changes with bounded retry backoff.
Recording failures remain visible in the shared `recording_error` and do not
affect control or its watchdogs. Missing sensor hardware alone also does not
disable manual control.

The reference setup describes the Pi at `192.168.0.20`, but supplies no SSH login
credentials. Live camera/lidar verification requires access to start/check the
onboard services. EXO2 additionally requires a connected, powered sonde and a
reachable acquisition service. The original Windows control application is
independent of this requirement.

## Remaining integration

Full old-controller feature coverage is the target. Live sensor verification,
onboard sensor-service deployment, and standalone lidar scan visualization
remain. Reuse the existing onboard sensor servers initially;
validate their behavior before replacing them. Keep the old repository as a
protocol reference rather than adding its runtime/dependency stack.

## Motion experiments

The Surveyor experiment runner follows GPS waypoints; waypoint arrival ends each
leg. `--max-seconds` is a failure timeout, not a run duration. The only timed
case is `spin`, which applies zero forward thrust and differential thrust in
place. Experiments require a connected Surveyor backend started with command
control enabled; they are live commands and do not simulate the boat.

The runners connect through `MissionControl.connect()` and import their route
types from the SDK. Spin sends `control.set(thrust_pct=0, thrust_diff_pct=...)`;
acceleration sends `control.set(thrust_pct=..., heading_deg=...)`. Both check
fresh GPS feedback between targets and finish with `control.stop()`. Neutral
pauses also use `stop()` and explicitly renew the scope lease. GPS route runs
use `upload_route()` and the mission wait methods so arrival, recording and
recovery remain supervised.

Every experiment command automatically starts an independent recording batch
**before acquiring control or moving**. No manual Record click is needed.
The batch covers the approach, five-second pauses, maneuver, recovery, and control
release. `thrust-ramp` records all four levels and their returns in one batch.
The runner prints the batch directory; under the shared log root it contains:

```text
surveyor/batches/<unique batch>/
    manifest.json
    events.jsonl
    events.mcap
    events.rrd
    events_media/camera/  # frames received while the batch is active
```

Success, failure and Ctrl+C finalize the batch with the result in `manifest.json`.
Recording errors prevent execution or abort the active experiment, and failed
recording files retain their partial-file names. The batch is independent of
the workspace's manual recording, which keeps its existing setting. Restart
the Surveyor workspace after updating the backend to enable the batch API.

```sh
# Terminal 1: open the Surveyor workspace and connect to the boat.
uv run mission-control --boat surveyor

# Terminal 2: choose one experiment; wait for recovery before running another.
uv run python -m boats.surveyor.experiments.motion.motion --list
uv run python -m boats.surveyor.experiments.motion.motion acceleration --arrival-radius-m 5
uv run python -m boats.surveyor.experiments.motion.motion straight-25
uv run python -m boats.surveyor.experiments.motion.motion straight-50
uv run python -m boats.surveyor.experiments.motion.motion straight-75
uv run python -m boats.surveyor.experiments.motion.motion straight-100
# Or automatically run all four thrust levels with recovery between them:
uv run python -m boats.surveyor.experiments.motion.motion thrust-ramp
uv run python -m boats.surveyor.experiments.motion.motion gps-zigzag --thrust-pct 25 --arrival-radius-m 5
uv run python -m boats.surveyor.experiments.motion.motion spin --seconds 10
uv run python -m boats.surveyor.experiments.motion.motion spin --seconds 10 --thrust-diff 25
uv run python -m boats.surveyor.experiments.motion.motion spin --seconds 10 --thrust-diff -75
```

The default [`corridor.json`](experiments/motion/corridor.json), [`zigzag.json`](experiments/motion/zigzag.json),
and [`loop.json`](experiments/motion/loop.json) routes all lie in the north end of the
lake, inside the shoreline safety buffer and outside fountain exclusion radii. Each route segment
and recovery path is checked against the lake safety geometry before upload.
Route experiments automatically navigate to waypoint 1 if the boat is more than
3 m away, using the configured recovery thrust (30% for bundled routes).
The direct approach from the current GPS position is checked against the lake
safety geometry before upload; an unsafe approach is rejected without movement.
An approach failure stops the experiment before its outbound run.
For the default corridor, waypoint 1 is **25.75832, -80.37384**. Every GPS experiment sets its recovery
point to waypoint 1, overriding any different `recovery_point` in the route file.
Before each outbound run, it waits **5 seconds in standby with thrust neutral**
at waypoint 1. On arrival at the final waypoint, it again waits **5 seconds with
thrust neutral**, then uploads and executes a separate
one-waypoint return mission. It waits for GPS arrival within 3 m and requests
standby before finishing or advancing to the next thrust level. A failed outbound or
return mission stops the sequence; it never starts the next level after failure.
The pauses keep the control lease alive. Standby does not actively hold position;
the boat may drift. After the start pause, GPS proximity is checked again. If the
boat drifted outside the configured arrival tolerance, one transfer at the route
file's approach/recovery thrust brings it back before the maneuver starts. The
five-second pause is not repeated after this correction, preventing an endless
pause/drift/reposition loop. The correction uses normal GPS arrival and mapped
clearance checks; a failed correction stops the experiment without retrying.
After the endpoint pause, recovery is planned from the actual fresh GPS position
rather than requiring the boat to remain inside the endpoint's arrival circle.
Position checks use the same latest fresh GPGGA/GNGGA fix as mission arrival,
rather than the merged position field, which may contain a VCGLL vessel-center
position with different timing or precision.
The experiments default to a consistent **3 m** arrival tolerance: the November 16
batch `00439600266e493a9482efd0410ce5dd` observed the boat switch to station
keeping approximately 2.78 m from its single approach waypoint, outside the
previous 2 m software tolerance. This is an observed transition, not a confirmed
firmware radius setting.
The later batch `fcc4b7f0e1c34b59be20014e82f8880a` switched to station keeping at
**4.53 m**, just after its GPS sample was processed. This is why the arrival
confirmation window handles separate message timing and why a mode switch alone
does not prove arrival within 3 m.

Use `--arrival-radius-m` to explicitly select a different GPS tolerance for the
approach, outbound route, pre-run position checks and recovery. It defaults to
3 m and is never automatically widened. For a 5 m arrival tolerance:

```sh
uv run python -m boats.surveyor.experiments.motion.motion straight-25 --arrival-radius-m 5
```

For spin, the drift radius must exceed the chosen arrival tolerance, and the
whole drift circle must still pass the mapped clearance checks. A 5 m arrival
tolerance therefore cannot be combined with the default 5 m spin drift radius.

Default routes now use wider spacing in the northern part of the lake, north
of the fountains. The straight corridor has just **two endpoints 33.05 m apart**,
with no intermediate target switches. Zigzag traverses the northern corridor
three times, with **10 waypoints, 9 legs and 8 interior turns**. Its legs stay
**14.16–20.93 m** apart; the full maneuver is about **147.73 m** before recovery.
The closed loop has four **16.50 m** legs and starts at
**25.75832, -80.37381**. These paths and direct returns pass the mapped shoreline
and fountain clearance checks; revised routes still need an observed boat run.

Custom route files need ordered `waypoints` and optional `throttle_pct` (default
20%). That configured percentage controls the return mission; the bundled routes
use **30%** for recovery. The `gps-loop` route must end near its first waypoint.
Use `--thrust-pct` to select the maneuver's constant route thrust for `gps-zigzag`
or `gps-loop`, as a whole percent from **1 to 100**. If omitted, the route file's
`throttle_pct` is used (30% for the bundled routes). The override applies only
to the outbound maneuver: approach and recovery still use the route file's
configured thrust. Every run retains automatic batch recording, both five-second
neutral pauses, and recovery to waypoint 1. Run thrust levels independently:

```sh
uv run python -m boats.surveyor.experiments.motion.motion gps-zigzag --thrust-pct 25 --arrival-radius-m 5
uv run python -m boats.surveyor.experiments.motion.motion gps-zigzag --thrust-pct 50 --arrival-radius-m 5
uv run python -m boats.surveyor.experiments.motion.motion gps-zigzag --thrust-pct 75 --arrival-radius-m 5
uv run python -m boats.surveyor.experiments.motion.motion gps-zigzag --thrust-pct 100 --arrival-radius-m 5
```

`thrust-ramp` repeats the **entire route** at 25%, returns to waypoint 1, repeats
at 50%, returns, repeats at 75%, returns, then repeats at 100% and returns.
This is the stepped sequence. For the single-run midpoint ramp, use
**`acceleration`**:

```sh
uv run python -m boats.surveyor.experiments.motion.motion acceleration --arrival-radius-m 5
```

Acceleration approaches waypoint 1, pauses neutral for five seconds, corrects
pause drift if needed, then aligns toward the endpoint in heading mode with
zero forward thrust. It requires fresh GPS, PSEAD status, PSEAA magnetic heading,
and GPVTG/GNVTG true and magnetic course. The course pair converts geographic
guidance to magnetic heading without assuming those reference frames match.
Alignment must be observed before applying forward thrust.

The profile uses distance from the **actual GPS launch position after alignment**
to the route endpoint. The runner prints that launch position and midpoint.
The requested profile is 0% at launch, 50% at one-quarter distance, 100% at the
midpoint, 50% at three-quarters, and 0% at the endpoint. A 5% launch assist gets
the stationary boat moving until the rising profile reaches 5%; this minimum
is never reapplied during deceleration. Commands use whole thrust percentages
and received GPS fixes, so the sampled requests may not hit the midpoint peak
exactly. The profile is distance-based, not a time-based thrust ramp.

The onboard heading controller steers while the SDK updates thrust and heading.
It stops on GPS/heading/course loss, an unexpected mode change after heading
mode is observed, mapped clearance failure, more than 5 m of path deviation,
or the `--max-seconds` failure timeout. Failure attempts neutral and standby,
preserves the recording, and does not start recovery. Endpoint arrival uses
`--arrival-radius-m`: entering that circle ends the profile and requests zero,
even if the exact endpoint has not been reached. Deceleration reduces requested
forward thrust; it does not apply reverse thrust or guarantee physical braking.
After success it pauses neutral for five seconds and returns to waypoint 1 at
the configured recovery thrust (30% for the default corridor). This new control
profile has only been tested with fake telemetry, not on the boat.

Each `straight-*` command runs just that thrust level and returns, allowing you
to inspect the result before choosing the next command. Zigzag and loop also
return to waypoint 1. `spin` alone uses
`--seconds` (default 10, maximum 3600). `--max-seconds` (default 600) limits each
waypoint mission if GPS arrival never occurs. A GPS loop follows a closed path;
it does not rotate in place.
Spin accepts `--thrust-diff` as an integer from **-100 to 100%** (default **50%**).
Forward thrust remains zero; changing the sign requests the opposite spin
direction. Run each differential separately, for example 25, 50, 75, 100,
then -25, -50, -75, -100. Each spin ends with neutral and standby.

Spin uses its own [`spin.json`](experiments/motion/spin.json) waypoint:
**25.75832, -80.373675**, in the northern middle of the lake, north of the
fountains. It requires fresh GPS and automatically navigates to that waypoint
at 30% route thrust, waits five seconds with neutral thrust, spins, waits five
seconds with neutral thrust, then navigates back to the same waypoint.
If the first pause moves it outside the arrival tolerance but still inside its
spin drift limit, it makes one corrective transfer before spinning. Exceeding
the spin drift limit still aborts; correction never overrides that limit.
The approach and return segments must clear the mapped lake safety geometry.
`--route` can override the spin file; its first waypoint is the spin center.

The default **5 m** drift limit can be set with `--spin-radius-m` (must exceed
the 3 m arrival tolerance). Before taking control, the full drift circle is
checked against the shoreline and fountain exclusions, including the map's
safety padding. GPS is checked before each differential command, with at most
0.2 seconds of sleep between checks, and throughout both pauses. If GPS becomes
unavailable, a state request fails, or the drift limit is exceeded, the run
aborts; the spin cleanup attempts neutral and standby, with no automatic return
or subsequent spin. On successful completion, the return uses fresh GPS and a
validated segment from the boat's actual position.

```sh
uv run python -m boats.surveyor.experiments.motion.motion spin --seconds 10 --thrust-diff 25 --spin-radius-m 5
```

This is a GPS drift monitor, not active position holding or collision avoidance.
GPS error, telemetry/network delay and coasting can carry the boat beyond the
configured radius; leave additional physical clearance. No live boat validation
has been performed for this experiment.

Reuse the shared map renderer and basemap infrastructure. Keep Surveyor's missions,
locations, settings and saved layouts separate. Running alongside Heron will use a
separate backend and app window; no shared control interface is required.
