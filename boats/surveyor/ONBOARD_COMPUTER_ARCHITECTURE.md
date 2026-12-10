# Surveyor onboard computer architecture

Inspection date: November 24, 2026. Controller address: `192.168.0.50`.

## What the computer does

The Surveyor's controller is a TS-7800 ARM Linux computer running two main
SeaRobotics programs. The supervisory program, `asv121`, handles operator
communications, navigation, mission management, and the assembled vehicle
state. The low-level program, `XYCAT4`, handles hardware control, thruster
communications, IMU processing, battery monitoring, and low-level telemetry.
Several instances of a smaller program, `bc28`, connect TCP clients to one
another and, where configured, to serial devices.

`asv` and `LLC` here are processes on the same Linux computer, not names for
two separate computers.

This explains how the same computer can expose fast device data and slower
operator telemetry: they are different data paths through different programs.
The controller's operator feed was measured at approximately 1 Hz, while its
direct GPS feed and low-level attitude feed were measured at approximately
10 Hz. The FIU Python recorder adds a separate, configurable snapshot interval
that also defaults to 1 Hz.

Thrust command input has another timing stage: Mission Control's joystick
sender now defaults to 20 Hz (previously 50 Hz), but the installed supervisor forwards routine
thrust/differential targets to the low-level controller on a nominal 5 Hz
timer. Sending faster from the laptop does not remove that forwarding gate.

This document describes the installation found on this vessel. It is not a
generic specification for every SeaRobotics Surveyor or HYCAT.

## Evidence and confidence

The description combines the saved startup scripts and configuration, verified
executable symlinks, local inspection of the backed-up binaries, and live
receive-only recordings. The controller identified itself as `ts7800`, ARMv5,
running Linux `2.6.21-ts` during the earlier inspection.

- **Verified configuration** means a value or action appears in a saved file.
- **Measured behavior** means it was observed on the running vessel.
- **Binary evidence** means it was identified from executable metadata,
  symbols, strings, or disassembly. This can establish a code path without
  proving that every condition required to use it has been met.
- **Unresolved** means the exact meaning, active use, or behavior still needs
  confirmation. File names alone are not treated as proof.

No onboard settings, executable targets, or running services were changed to
prepare this document. The earlier backup operation created recovery files on
onboard storage. Earlier Mission Control recording changes were made on the
laptop, separately from the onboard programs.

## How the pieces connect

```mermaid
flowchart TD
    Operator["Laptop: Mission Control, ASVOIS, or FIU client"]
    OperatorBus["bc28: operator TCP buses 8001 / 8003"]
    ASV["asv121: supervision, navigation, missions, vehicle state"]
    LLCBus["bc28: low-level TCP bus 8002"]
    LLC["XYCAT4: low-level hardware control and monitoring"]
    GPS["GPS serial device"]
    GPSBus["bc28: GPS TCP / serial bridge 8200"]
    RC["PIC / RC serial interface"]
    RCBus["bc28: PIC TCP / serial bridge 8208"]
    Devices["Thruster controllers, Orientus IMU, battery interface"]
    DeviceBus["bc28: TCP / serial bridges 8201 / 8204 / 8205"]
    Clock["chktime: GPS-based system time check"]
    Logs["Onboard data directory selected by start script"]

    Operator <--> OperatorBus
    OperatorBus <--> ASV
    ASV <--> LLCBus
    LLCBus <--> LLC
    GPS <--> GPSBus
    GPSBus <--> ASV
    GPSBus --> Clock
    RC <--> RCBus
    RCBus <--> ASV
    Devices <--> DeviceBus
    DeviceBus <--> LLC
    ASV --> Logs
```

The diagram shows the principal functional paths. It does not describe every
internal message, optional hardware connection, or arbitration condition.
Mission Control's additional receive-only connections attach directly to the
TCP buses to record the data available there.

### TCP buses and serial bridges: `bc28`

`/searobot/bc` is a symlink to `/searobot/tso/bc28`. Its embedded usage text
explicitly describes accepting TCP connections, passing data between clients,
optionally passing data to and from a device, and optionally logging device
data to a file. The start script launches an instance for each applicable
`COMM.cfg` entry whose host is `127.0.0.1`.

Consequently, a TCP listener on port 8001 or 8200 is not, by itself, the
navigation program or the GPS receiver. It is the bus through which programs
exchange data with that endpoint. The `127.0.0.1` entries tell onboard programs
to connect locally; the corresponding ports were also accessible from the
laptop at `192.168.0.50` for the feeds that were measured.

These buses pass traffic in both directions. A client that only receives can
observe device responses and commands written by other clients. In particular,
observed `PSEAC` traffic is not evidence that the recorder sent thrust commands
or that a periodic telemetry generator runs at that same rate.

### Supervisory program: `asv121`

`/searobot/asv` points to `/searobot/tses/asv121`. Binary evidence includes
functions named `Mission_Manager`, `Speed_Controller`, `Get_Mission`,
`Merge_NMEA`, `Get_NMEA`, `Put_NMEA`, and communications initialization
functions. Its data includes `Strings_to_send`, `Strings_to_save`, and mission
file names.

Together with the startup files and measured feeds, this supports its role as
the supervisor that receives operator requests, maintains navigation and
mission state, exchanges commands/status with the low-level controller,
and publishes selected vehicle state to the operator buses. Operator telemetry
is an assembled state report; it is not a transparent copy of every byte from
every device.

On this boat, port **8001** was previously verified as the Primary operator
connection and port **8003** as Secondary. A connection to a TCP bus does not
establish control authority. Mission Control uses 8001 for its normal control
connection. The FIU reference defaults to 8003.

### Low-level program: `XYCAT4`

`/searobot/LLC` points to `/searobot/tses/XYCAT4`. Its symbols include
`Update_Viper`, `Get_Viper`, `Send_NMEA`, `adc_cfg_read`, `thruster_init`,
`Update_Thruster`, `Get_Thruster`, `Control_Imu`, `Update_Bms`, and `Get_Bms`.
It also contains Orientus IMU packet-processing functions and TS-7800 hardware
access functions.

This supports its role in interpreting low-level commands, interacting with
hardware, and generating the low-level attitude, battery, status, fault, RC,
and thruster reports seen on port 8002. Its transmit scheduler is separate
from the supervisor's approximately one-second reporting gate. A transmit
scheduler interval is not a guarantee about the execution time of all control
or hardware tasks under Linux.

## Startup, shutdown, and storage

`/etc/init.d/asv.sh` is the service entry point. Its `start` action calls
`/searobot/start`. That script performs the following operations:

1. Writes a TS-7800 hardware register with `/usr/local/bin/peekpoke`. The script
   establishes the address/value, but the exact electrical purpose of that
   initial write has not been independently confirmed.
2. Selects a data directory. It starts with `/var/tmp/data` and prefers supported
   removable storage when found. The device checks, in order, are USB
   `/dev/sda1`, qualifying SD partitions `/dev/tssdcarda1` or
   `/dev/tssdcardb1`, then `/dev/hda1`. Associated mount points are
   `/mnt/cf_usb`, `/mnt/usd`, `/mnt/sd`, and `/mnt/cf`.
3. Checks or mounts the selected volume where needed and chooses its `data/`
   directory. The script also contains filesystem repair, recovery-file
   removal, and fallback-data movement operations on that path.
4. Reads uncommented `COMM.cfg` entries and starts missing local `bc` processes.
   If a `LOGFILE` column is supplied, it places that device log under the
   selected data directory.
5. Starts `chktime` for the GPS link, after a one-second delay.
6. Starts `LLC` if absent, after a three-second delay, then starts `asv` if
   absent after another three-second delay. The selected data directory is
   passed as an argument to `asv`.

The service's `stop` action calls the stop script and then `health_on`.
`restart` stops the processes, waits, and calls the start script again.
`reload` calls a helper that terminates `asv` and invokes `start`; it is not
merely an in-memory configuration refresh. Existing `bc` and `LLC` processes
are not deliberately stopped by that helper. This distinction matters if a
future change affects serial settings or low-level behavior.

The active `COMM.cfg` contains no `LOGFILE` arguments. Therefore its optional
`bc` device-file logging is not configured by those saved entries. This does
not mean the supervisory program produces no onboard files: it receives a log
directory and contains separate saving/logging paths. The completeness and
cadence of its onboard disk logs have not been independently measured.

## Configured ports and devices

These are the uncommented entries in the saved `COMM.cfg`. Device names are
shown as written in that file; they refer to onboard serial device nodes.

| ID | TCP port | Serial device | Baud | Purpose and verification |
| --- | ---: | --- | ---: | --- |
| `BCU` | 8001 | None | — | Primary operator/control bus; live role verified. The ID is not the battery-device link. |
| `LLC` | 8002 | None | — | Low-level command and telemetry bus; live output verified. |
| `HCU` | 8005 | None | — | Configured auxiliary bus. Its active client and exact function were not verified. |
| `GPS` | 8200 | `ttts0` | 19200 | GPS serial bridge; NMEA GGA/VTG/ZDA observed. |
| `THR` | 8201 | `ttts1` | 115200 | Thruster serial bridge; command text observed. |
| `ORI` | 8204 | `ttyUSB0` | 115200 | Orientus IMU bridge; binary traffic observed. |
| `BMS` | 8205 | `ttyS1` | 9600 | Battery-management bridge; binary traffic observed. |
| `PIC` | 8208 | `ttts8` | 115200 | PIC/RC bridge; `PSEAJ` observed at approximately 10 Hz. |
| `OP2` | 8003 | None | — | Secondary operator bus; live role previously verified. |

Commented entries describe an optional depth link on 8202, an alternate sensor
on 8204, and an alternate BMS serial device. The start script ignores those
commented entries. Their presence does not establish that those alternatives
are currently connected or running.

Baud is the serial transport speed, not the measurement or message frequency.
For example, 19200 baud does not mean 19200 GPS samples per second.

## Files found and their purposes

The verified backup contains all of `/searobot` plus `/etc/init.d/asv.sh`,
32 entries including directories and symlinks. The groups below cover every
entry. Files elsewhere on the operating system were not exhaustively
inventoried by this backup.

### Executables, aliases, and directories

| Onboard path | Purpose and status |
| --- | --- |
| `/searobot/` | Installation directory for the SeaRobotics programs, configuration, helpers, and mission files. |
| `/searobot/tses/` | Directory containing the installed main controller program versions. |
| `/searobot/tso/` | Directory containing the bus, time, and hardware-test utilities. The directory name itself is not a verified hardware specification. |
| `/searobot/asv` → `tses/asv121` | Active supervisory-program alias and its target. The start script runs the alias. |
| `/searobot/LLC` → `tses/XYCAT4` | Active low-level-program alias and its target. The start script runs the alias. |
| `/searobot/tses/asv119a` | Additional supervisory executable, not selected by the active `asv` symlink. Compatibility and rollback suitability were not tested. |
| `/searobot/tses/XYCAT2` | Additional low-level executable, not selected by `LLC`; compatibility was not tested. |
| `/searobot/tses/XYCAT3` | Additional low-level executable, not selected by `LLC`; compatibility was not tested. |
| `/searobot/bc` → `tso/bc28` | TCP bus and optional serial bridge utility. Started once per applicable communications entry. |
| `/searobot/chktime` → `tso/chktime` | Reads GPS time and checks/sets system time. Its embedded usage and calls to `settimeofday` and `hwclock --systohc` establish this role. |
| `/searobot/ts78-test` → `tso/ts78-test` | Board diagnostic utility. Its usage includes LED operations, ADC/temperature reads, and nonvolatile-memory operations. It is not started by the ASV start script. |

Both active main binaries are **32-bit ARM ELF executables**, statically linked,
with debug information and symbols present. They contain compiled machine
instructions. They are not Python scripts or text configuration files. The
ELF minimum-Linux metadata reported by `file` is not the running kernel version.

`XYCAT4` debug information names `XYCAT.c` and the original build directory
`/home/hldewar/sw-devel/asv/VLow`. This establishes a source/build reference,
not the presence of that source on the vessel. The source project was not
found in the searches already performed.

### Configuration and mission files

| Onboard path | What it contains and what can be concluded |
| --- | --- |
| `/searobot/COMM.cfg` | Link IDs, local/remote hosts, TCP ports, optional serial device and baud, and optional device log-file names. Directly read by the start script; also referenced by `asv121`. This is the connection map. |
| `/searobot/STRINGS.ini` | Lists of NMEA/proprietary sentence identifiers, including GPS, attitude, battery, status, faults, RC, and thruster reports. `asv121` references this file and has send/save selection tables. It concerns sentence selection; it does not contain an explicit numeric logging-rate setting. Exact handling of all blank lines/list sections has not been fully documented. |
| `/searobot/init.sea` | Startup parameter records beginning `PSEAX`, `PSEAY`, `PSEAZ`, and `PSEAK`. The saved records include model/sensor identifiers and numeric parameters. The meaning and units of every positional field have not been verified; a value such as the final `1.0` must not simply be assumed to mean a logging interval. |
| `/searobot/ADC.cfg` | Named analog-channel scale/offset pairs for supply current/voltage, battery voltage, and motor-temperature channels. `XYCAT4` contains an `adc_cfg_read` function and references this file. These are calibration values, not a sample-rate list. |
| `/searobot/THRUSTER.ini` | Thruster initialization text referenced by `XYCAT4`'s thruster initialization path. The saved content is one line beginning `#`, containing controller query-like tokens and `8\r`. Its device-specific interpretation has not been fully verified. |
| `/searobot/SPEED.cfg` | Two-column values from `10 → 0.7` through `90 → 8.1`; referenced by `asv121`, which also contains `Speed_Controller` and a speed table. This supports a speed/thrust lookup role, but the units and complete calibration meaning remain unverified. It is not a telemetry-frequency configuration. |
| `/searobot/FAULTS.ini` | Two lines resembling a fault-code list and corresponding classifications. The exact mapping and whether this installed build reads the file were not established. Do not assume editing it will change active fault behavior. |
| `/searobot/mission.sea` | Saved mission records. The backup has four lines with `OIWPL` and `PSEAR` identifiers. Presence of a saved mission does not establish that it is currently executing. |
| `/searobot/mission.bak` | Additional mission copy with three lines and the same record types. `asv121` contains both the main and backup mission-file names; exact replacement/recovery behavior was not tested. |

### Service and maintenance scripts

| Onboard path | Purpose established from its contents |
| --- | --- |
| `/etc/init.d/asv.sh` | Service entry point for start, stop, restart, reload, and status. Dispatches to the helpers below. |
| `/searobot/start` | Sets up storage, communications buses, GPS time checking, low-level controller, and supervisor. Also contains hardware-register and filesystem operations described above. |
| `/searobot/stop` | Stops processes named `asv`, `LLC`, `chktime`, and `bc`, with forced termination fallback. |
| `/searobot/reload` | Terminates `asv`, waits, then calls `start`. It can restart supervision; it does not simply reread an INI file. |
| `/searobot/status` | Lists matching processes with `ps`; it does not validate navigation correctness or device measurement freshness. |
| `/searobot/health_on` | Sets bit 22 in the register at `0xe8000008` using `peekpoke`. The name suggests a health signal, but its external electrical meaning was not independently verified. |
| `/searobot/health_off` | Clears bit 22 in that same register. These are hardware writes, not logging-rate settings. |

`/usr/local/bin/peekpoke` is an external utility referenced by the scripts,
not a file contained in the `/searobot` recovery archive.

## Thrust and differential command rates

The [20 Hz application update](CONTROL_RATE_UPDATE_2026-12-02.md) changes the
joystick default and SDK repeating targets to 20 Hz. The onboard candidate is
prepared but remains unapplied, so the software sender rate must be separated
from the supervisor's existing approximately 5 Hz forwarding rate.

The [December 2 command-rate investigation](CONTROL_COMMAND_RATE_INVESTIGATION_2026-12-02.md)
adds evidence that the low-level thrust routine itself has a nominal 20 Hz
schedule, and evaluates 10/20 Hz supervisory forwarding candidates offline.
No candidate was installed; the November 24 measured rates below remain the
last verified onboard rates in this record.

The Python SDK's `set_thruster_mode(thrust, thrust_diff)` sends one command
per successful call. It does not start a background repeating sender. A user
program calling it ten times per second requests ten transmissions per second;
calling it once requests one transmission. The actual call rate depends on
the program loop and synchronous request/processing overhead. Control leases
and expiry behavior are handled separately.

The joystick workspace has its own scheduled sender with
`MANUAL_CONTROL_PERIOD = 0.05`, nominally 20 Hz. Each command carries both
thrust and differential thrust. This is a laptop send schedule, not a verified
20 Hz motor-target update rate.

Further offline inspection of the saved supervisor identified the normal
low-level command forwarding gate:

- At `asv121` addresses `0xb4ac`–`0xb4d0`, five times the elapsed tick count is
  compared against `miTicks_per_sec`. The program skips forwarding unless
  `5 * elapsed_ticks > ticks_per_second`, a nominal 0.2-second interval with
  additional clock quantization and execution delay.
- It updates the previous-send timestamp at `0xb4f0`–`0xb4fc`, fills the
  outgoing `PSEAC` thrust and differential fields from the current controller
  values, then calls `write_buffer` at `0xb618`.
- That call uses the socket at `comm_tbl + 0x3f9c`. Debug information gives
  `COMM_LLC = 15`, a `COMM_INFO` size of `0x43c`, and socket member `sd` at
  offset `0x18`: `15 * 0x43c + 0x18 = 0x3f9c`. The saved table's entry 15
  is also explicitly named `LLC`. The destination is therefore the low-level
  connection configured on port 8002, despite the timer variable's historical
  name `prevticksPIC`.
- The earlier passive recording independently contains 49 `PSEAC` messages
  on port 8002 in approximately ten seconds, with a median interval of
  `0.209932` seconds, approximately 4.76 Hz. This is consistent with the
  nominal 5 Hz gate. It was not a controlled test of a 50 Hz joystick stream.

For the current normal operator-to-supervisor-to-LLC path, this establishes a
roughly **5 Hz forwarding ceiling for routine thrust/differential updates**.
The code uses current target values for that scheduled publication; it does
not establish that every intermediate laptop command is applied at the motors.
Special command, initialization, and stop paths must not be assumed to have
the same timing as routine target forwarding.

This is a software-path limit in the installed supervisor, not a manufacturer's
maximum motor-control specification. The December 2 inspection identified
`Control_Thrust` under the low-level nominal 20 Hz scheduler, but did not
measure physical actuator application or response. The maximum input parsing
rate and the maximum supported rate after a validated firmware/configuration
change remain unverified. No command was sent and no onboard program was
changed to investigate this gate.

| Stage | Current rate or limit established |
| --- | --- |
| Joystick target transmission from Mission Control | Now nominal 20 Hz, 50 ms period; previously 50 Hz. |
| Python SDK target transmission | One per successful call; caller loop and request overhead determine the rate. |
| SDK `stream()`, `hold()`, and `move()` | Repeating targets now default to 20 Hz; one-shot calls remain immediate. |
| Supervisor forwarding of routine thrust/differential to LLC | Nominal 5 Hz; approximately 4.8 Hz in the passive recording. |
| Low-level thrust processing | Nominal 20 Hz scheduler identified in the saved binary; achieved rates require validation. |
| Physical motor target application/response | Not independently measured. |

The [HYPACK SeaRobotics command table](https://amp.xylem.com/m/62451c2079c632b6/original/2026-HYPACK-Common-Drivers.pdf#page=401)
documents the `PSEAC` command fields; that table does not specify a maximum
command update rate for this installed controller.

## Why different feeds have different rates

There are several independent stages:

1. **Device production or polling:** GPS, IMU, BMS, RC, and thruster interfaces
   produce measurements or respond to requests at their own rates.
2. **Low-level reporting:** `XYCAT4` generates selected `PSEA*`/`PTQM*` messages
   on the low-level bus. Its output rate can differ from device acquisition.
3. **Supervisory publication:** `asv121` merges current values and publishes an
   operator batch approximately once per second on the operator buses.
4. **Client recording:** a client either periodically saves the latest state,
   or records incoming messages/bytes as they arrive.

| Feed | Measured publication behavior on this vessel |
| --- | --- |
| GPS 8200: `GPGGA`, `GPVTG` | Approximately 10 Hz each. GPS had no valid fix during the earlier indoor check; transmission rate does not establish position quality. |
| GPS 8200: `GPZDA` | Approximately 1 Hz. Not every GPS sentence uses the same output rate. |
| Low-level 8002: `PSEAA` attitude | Approximately 10 Hz. |
| Low-level 8002: `PSEAB`, `PSEAD`, `PSEAE`, `PSEAF` | Approximately 2 Hz each: battery, control status, system status, and low-level faults. |
| Low-level 8002: `PSEAJ`, `PTQM0`, `PTQM1` | Approximately 2 Hz each: RC report and two thruster reports. |
| Direct PIC/RC 8208: `PSEAJ` | Approximately 10 Hz, before the slower low-level and operator reporting paths. |
| Operator 8001/8003 | Approximately 0.99 Hz, with typical intervals around 1.01 seconds. |
| IMU 8204 and BMS 8205 | Binary traffic captured. A validated device-measurement rate was not established from TCP chunk counts. |
| Thruster bus 8201 | Raw device/command traffic captured. This does not establish a periodic sensor measurement rate. |

TCP reads are arbitrary byte chunks: one read can contain part of a message or
multiple messages. Reads per second and bytes per second are not interchangeable
with valid sensor samples per second. Faster repeated status publication also
does not prove a faster underlying battery or hardware measurement.

The receive-only verification captured 101 low-level attitude messages, 101 GPS
GGA messages, 101 GPS VTG messages, and 101 direct RC messages in roughly ten
seconds, alongside 20 of each low-level status message. JSONL and MCAP contained
the same 1,917 events; the verification recorded zero commands sent.
That event total includes raw byte chunks and decoded message events; it is
not a count of distinct sensor measurements.

### Timing found in the binaries

In the saved `asv121`, the disassembly at `0xb6ec`–`0xb70c` compares elapsed
ticks to one full second before entering the outgoing batch work. That is
consistent with the independently measured operator cadence. Connecting a
faster reader to that bus does not remove this gate.

In `XYCAT4`, the transmit-slot logic advances on an approximately 20 Hz
schedule, with ten rotating slots. The output selection at
`0xda18`–`0xda50` reads the `Mode` buffer. Its saved initializer is
`LBDJFESs`: the first character selects control mode, while the remaining
characters select status/report types. Seven occupied slots and three unused
slots in a ten-slot cycle are consistent with the observed 2 Hz reports.
Attitude has an additional approximately 0.1-second check at
`0xd9e4`–`0xda14`, consistent with its 10 Hz output.

**A runtime override remains an open investigation.** The low-level command
parser has a path at `0x8b54`–`0x8b74` that writes only the first `Mode`
character for a single-character field, or copies up to 15 characters for a
longer field. This suggests that a command could alter the report roster
without replacing the executable. It does not establish a documented or safe
rate-setting command: propagation through the supervisor, allowed operating
conditions, mode effects, buffer handling, and interaction with the ten slots
still need validation. No such command was sent or tested on the boat.

Therefore, the default schedule is compiled into the executable, but it would
be inaccurate to conclude that every aspect of the schedule is immutable at
runtime. No maximum supported higher status rate has yet been verified. See
the accompanying [telemetry update record](CONTROLLER_TELEMETRY_UPDATE_2026-11-24.md)
for the unchanged deployment state and recovery details.

## Where the FIU reference and laptop software fit

The FIU repository supplies Python client and sensor-server reference code;
it does not contain the matching `XYCAT4`/`asv121` C source or an established
replacement firmware package in the revision inspected. Finding a Flask sensor
server in that repository is not evidence that it is installed or running on
this TS-7800. Its deployment host must be verified separately.

The current Mission Control configuration distinguishes these network roles:

| Address | Configured role | Evidence limit |
| --- | --- | --- |
| `192.168.0.50` | SeaRobotics control computer and the TCP buses documented above. | Controller feeds were measured directly. |
| `192.168.0.200/24` | Laptop's Surveyor network address. | Ground-station configuration, separate from onboard firmware. |
| `192.168.0.20:5001` and `:5002` | Camera MJPEG server and lidar HTTP server defaults. | Application/reference endpoints; this document does not establish their current host hardware or running-service state. |
| `192.168.0.68:5000` | EXO2 HTTP server default. | Application/reference endpoint; current deployment and measurement rate require separate verification. |

In that reference, `Surveyor(record_rate=1.0)` starts an HDF5 snapshot logger.
The interval is `1 / record_rate`; the loop writes a snapshot and then sleeps
for the interval, so acquisition/write work adds overhead. The controller
receive thread independently updates the latest state. Lidar and EXO2 are
requested through clients, and camera frames are maintained separately.
Intermediate state updates can be lost from a snapshot recording even while
the receive thread is keeping up.

The lidar server refreshes its cached scan with a 50 ms delay, and the camera
client uses a 15 ms delay between frame reads. These are software-loop delays,
not guaranteed complete-scan or hardware-frame rates. The EXO2 client requests
data through HTTP; device response and measurement timing still apply. There
is no shared hard 1 Hz cap across those clients and servers.

The supplied `/Users/user/Documents/asvois/` directory is a separate Windows
operator installation. Its executable, UI resource, INI file, magnetic-model
data, sound file, and shutdown helper are not the onboard controller source.
Its shutdown helper contains connection credentials; those are intentionally
not reproduced here.

Mission Control now has additional receive-only workers for low-level control,
GPS, thruster, IMU, battery, and RC buses. Those workers record incoming bytes
and additionally decode supported NMEA messages, without a deliberate
downsampling interval. They do not change onboard device or publication rates.
They also do not replace the normal operator connection's control-authority
and freshness checks. The implementation is described in the Surveyor
[README](README.md) and [recording checklist](RECORDING_CHECKLIST.md).

## Backup, identity, and source references

The saved installation is identified by backup `20261124T212113Z`.

| Item | Location or digest |
| --- | --- |
| Onboard recovery directory | `/mnt/cf_usb/controller-backups/20261124T212113Z/` |
| Local recovery directory | `/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/` |
| Archive | `onboard/searobot-before.tar.gz` within the local directory above |
| Archive SHA-256 | `d08a2b534ed6c24e42a18228e600d3454328d97ae2463f026b0c83f52a00dd9b` |
| Active `XYCAT4` SHA-256 | `0686570cb32712c90c0467c0eacc21e0c3636770c9a0b4968c7b85086b736dd7` |
| Active `asv121` SHA-256 | `2c21069cf6029acfa9231465804f362a958807abef0838e26878baa7a96ecfe1` |

The copied archive was verified against its onboard checksum, its active-file
checksums and symlinks were checked, and the tracked active files were rechecked
onboard without changes. The backup is not a full operating-system or disk
image. The ignored `logs/` directory is not automatically included in Git.

Local evidence:

- [Backup verification and complete entry list](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/backup-verification.json).
- [Saved communications configuration](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/original/searobot/COMM.cfg).
- [Saved service entry point](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/original/etc/init.d/asv.sh).
- [Saved startup parameters](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/original/searobot/init.sea).
- [Saved sentence-selection lists](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/original/searobot/STRINGS.ini).
- [Source/build inspection evidence](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/source-check.txt).
- [Saved binary identity, Mode initializer, and timing/parser excerpts](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/analysis/architecture-binary-evidence.txt).
- [Routine thrust command forwarding gate and destination evidence](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/analysis/command-rate-evidence.txt).
- [Live feed and recording verification](/Users/user/Documents/mission-control/logs/surveyor/native_verification_20261124_5a52b8bd/verification.json).

FIU reference sources, pinned to commit
`8341aa68fe5ef63cbaea087f219353e0d5129426`:

- [Surveyor constructor, receive loop, and recording setup](https://github.com/FIU-MoRA-Lab/searobotics_surveyor/blob/8341aa68fe5ef63cbaea087f219353e0d5129426/surveyor_lib/surveyor.py).
- [HDF5 snapshot logger](https://github.com/FIU-MoRA-Lab/searobotics_surveyor/blob/8341aa68fe5ef63cbaea087f219353e0d5129426/surveyor_lib/helpers/hdf5_logger.py).
- [Lidar server](https://github.com/FIU-MoRA-Lab/searobotics_surveyor/blob/8341aa68fe5ef63cbaea087f219353e0d5129426/surveyor_lib/servers/lidar_server.py).
- [Camera client](https://github.com/FIU-MoRA-Lab/searobotics_surveyor/blob/8341aa68fe5ef63cbaea087f219353e0d5129426/surveyor_lib/clients/camera_client.py).
- [EXO2 client](https://github.com/FIU-MoRA-Lab/searobotics_surveyor/blob/8341aa68fe5ef63cbaea087f219353e0d5129426/surveyor_lib/clients/exo2_client.py).
