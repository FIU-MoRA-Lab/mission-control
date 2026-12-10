# Surveyor recording checklist

Surveyor sessions write matching `events.jsonl`, `events.mcap`, and `events.rrd`
files. JSONL and MCAP are the event record: they preserve the raw NMEA sentence,
positional fields, decoded values, command bodies, event IDs, and event-specific
metadata. RRD is the field-oriented view for plots and tables; it records each
NMEA field as a typed signal, retains nulls, and includes field descriptions.
Known protocol fields use semantic names; undocumented vendor fields use
position-based names such as `field_01`. Raw NMEA text is kept in JSONL/MCAP,
not newly written to RRD. Use JSONL/MCAP when exact event ordering or full
command metadata matters, and RRD for querying, plotting, or tabular analysis.

| Data to recover | JSONL / MCAP | RRD | Limits / interpretation |
|---|---|---|---|
| UTC timestamp | Yes: `timestamp_ns` on each event; source receive time is `data.received_ns`. | Yes: `receive_time` plus relative `mission` timeline. | These are ground-station timestamps. `onboard_timestamp_ns` is currently null. GGA's UTC time is separately decoded when supplied. |
| Latitude / longitude | Yes: decoded GGA values plus raw sentence. | Yes: `/surveyor/GPGGA` or `/surveyor/GNGGA` fields. | Null when GPS fix quality is zero or coordinates are absent. |
| Heading | Yes: PSEAA and PSEAD decoded fields. | Yes: magnetic heading and reported command heading. | PSEAA is reported magnetic heading; PSEAD is a command target. |
| Control mode | Yes: PSEAD decoded mode and raw sentence. | Yes: mode code and mode text. | Reports onboard status; a transmitted command alone is not confirmation. |
| Commanded thrust / differential thrust | Yes: requested and transmitted NMEA command bodies, IDs and outcomes; PSEAD reported targets. | Yes: requested, sent, and reported percentage plots. | These are command values, not measured propeller thrust or RPM. |
| Mission start / end | Yes: mission creation and transition events with UTC timestamps, IDs, and state. | Event text plus telemetry timelines. | Route completion is a GPS proximity estimate; firmware completion acknowledgment is not verified. |
| Waypoint sequence / index | Yes: uploaded route in mission metadata and `mission_waypoint_estimate` events with index, distance, and GPS receive timestamp. | Event text and recorded GPS fields. | Index is zero-based in the estimate event. The arrival is a ground-station estimate. |
| Operator interventions | Yes: control acquired/released, API actions/rejections, joystick samples, command requests/transmissions, stop/reset events. | Thrust plots and event text; less command metadata than JSONL/MCAP. | Native UI joystick samples are recorded while a joystick is connected. |
| Stop / ERP events | Yes: explicit `stop_requested` with cause; ERP appears as an `api_command` plus transmitted command. | Event text and transmitted command fields. | A stop request does not prove the motors physically stopped. |
| GPS fix quality, satellites, HDOP, altitude | Yes: decoded GGA fields and raw sentence. | Yes: typed fields, including explicit null values. | Availability depends on what the receiver sends. |
| Speed over ground | Yes: VTG knots/km/h values, GPS mode, and raw sentence. | Yes: typed knots and km/h fields with null samples. | Requires valid GPS/VTG data. No-fix readings remain null. |
| Battery / power | Yes: PSEAB battery voltage, charge/fuel remaining, current, temperature, charge used, and port/starboard/system/thruster/bilge currents when supplied. | Yes: typed, named PSEAB fields with nulls retained. | The controller reference does not specify units for these values; check the vessel firmware documentation before assigning units. |
| Motor / thruster status | Yes: PSEAD mode/targets, PSEAB current fields, PSEAE analog/digital I/O, and PSEAF/PSEAG fault codes. | Yes: typed PSEAB/PSEAE values and decoded PSEAD/fault fields. | Current and I/O state are reported telemetry; no RPM or independent physical-thrust confirmation is available. Fault-code meanings remain vendor-specific. |
| Network connection status | Yes: connected/disconnected events, errors, and control-expiry reasons. | Event text and connection lifecycle. | No packet-loss, signal-strength, or detailed link-quality telemetry is currently recorded. |
| Raw NMEA messages | Yes: complete valid sentence; invalid sentences are recorded with the validation error. | Yes: raw sentence text alongside decoded fields. | Main operator and native device feeds are separate sources. |
| Native device feeds | Yes: exact low-level controller, GPS, thruster, IMU, battery and RC byte streams, with source, connection ID, byte offset and receive timestamps. | Yes: binary payloads and decoded native controller/GPS/RC fields under `/surveyor/native/`. | No downsampling. GPS GGA/VTG, RC PSEAJ and controller PSEAA were measured at 10 Hz; native controller PSEAB/PSEAD/PSEAE/PSEAF at 2 Hz. Binary buses are preserved without guessing their protocol fields. |
| Wind / current / weather | Only if an enabled sensor source explicitly supplies such readings. | Sensor samples are typed when supplied. | No wind/current/weather source is currently configured or decoded for Surveyor. |
| Camera / lidar / EXO2 samples | Yes when the corresponding sensor is enabled and available; camera frames reference saved JPEGs. | Sensor samples and camera timeline; RRD does not embed JPEG bytes. | Sensor outages are recorded as status/errors; availability is not guaranteed. |

## Completeness checks

- Confirm all three recording files finalized and `recording_error` is empty.
- Check `telemetry_sources` for each expected device's connected status, byte
  count and recent receive age. Missing/disconnected feeds are recording gaps.
- Use `native_telemetry` with `source="gps"` for native-rate GPS analysis;
  operator `telemetry` remains at approximately 1 Hz. Raw TCP chunk counts are
  not sensor sample counts. Reconstruct bytes separately for each connection ID.
- Use `native_telemetry` with `source="controller"` for controller messages
  before operator-port forwarding: PSEAA at 10 Hz and PSEAB/PSEAD/PSEAE/PSEAF
  at approximately 2 Hz in live verification.
- Confirm telemetry events include the expected sentence types for the run, such
  as PSEAA, PSEAB, PSEAD, PSEAE, GGA, and VTG. Vendor sensor/configuration
  sentences are also retained as typed position-based fields when undocumented.
- For speed analysis, confirm GGA fix quality is nonzero and VTG mode is not `N`.
- For battery analysis, confirm PSEAB values are present; do not interpret their
  units without the controller or vessel-specific documentation.
- Keep the associated camera media directory with the logs when camera frames matter.
- Treat null telemetry and unavailable physical feedback as unavailable data, not zero.
