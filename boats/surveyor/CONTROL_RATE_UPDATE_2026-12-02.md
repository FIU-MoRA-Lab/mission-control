# Surveyor 20 Hz control-input update — December 2, 2026

## State of the update

The laptop source now uses a shared **20 Hz default** for joystick commands
and SDK repeating targets. The SDK supports changing targets through
`stream()`, and its existing `hold()` and `move()` helpers now repeat targets
at 20 Hz by default. Single `set()` and native mode calls remain immediate
one-command operations.

The onboard supervisor is **still on its original nominal 5 Hz forwarding
gate**. A build-specific 20 Hz executable candidate was prepared locally but
has not been installed, started, or tested on the vessel. The user clarified
that everything remains plugged in and explicitly requested **local controller
code changes only, with no onboard changes**. The candidate is retained only
as an offline reference; deployment is outside this request.

The source update must not be presented as verified 20 Hz delivery all the
way to the motors. An already-running laptop backend must be restarted to
load the new source. No application or onboard service was restarted during
this work.

## Previous and new behavior

| Component | Previous behavior | Updated source / prepared behavior | Deployment state |
| --- | --- | --- | --- |
| Joystick sender | Nominal 50 Hz, 20 ms period. | Nominal 20 Hz, 50 ms period. Uses the newest HID sample and skips missed deadlines. | Source updated and simulated scheduler checked. |
| SDK `hold()` / `move()` | Send a target once, then renew the lease without retransmitting it. | Repeat the native target at 20 Hz by default; request standby on completion/interruption. | Source updated; unit and loopback HTTP checks passed. |
| SDK changing targets | Caller implements its own repeated calls and timing. | `stream(targets, rate_hz=20.0)` schedules successive `set()` mappings. | Added and checked. |
| SDK `set()` / `set_thruster_mode()` | One immediate command per successful call. | Same immediate one-command behavior. | Preserved. |
| Onboard `asv121` forwarding | Nominal 5 Hz; earlier passive capture approximately 4.8 Hz. | Candidate permits forwarding when `20 * elapsed_ticks >= ticks_per_second`. | Candidate prepared locally; onboard unchanged. |
| Onboard `XYCAT4` thrust schedule | Nominal 20 Hz in inspected code. | Same schedule and executable. | Unchanged. |
| GPS, status publication, and logger settings | Separate rates described in the architecture document. | Same settings. | Unchanged by this control-input update. |

## Application files

- `backend/control_timing.py` defines the shared `DEFAULT_CONTROL_RATE_HZ = 20.0`
  and a 50 ms period, and validates requested SDK rates.
- `backend/bridge/workspace.py` uses that period for the joystick sender.
- `backend/sdk/client.py` adds synchronous `stream()` and shared target pacing
  for `hold()` / `move()`. Targets are sampled after the scheduling wait;
  missed ticks do not create a catch-up queue. No background sender keeps a
  stalled caller alive.
- `backend/sdk/__init__.py` exports the default rate for callers.
- The existing ownership checks, motion lease, stale
  telemetry checks, and native command encoding remain in the command path.

The optional SDK `rate_hz` controls requested laptop transmission cadence,
not a promise that the onboard software or motors support that rate. It must
be finite and positive, and its period must be shorter than the control
lease. Actual rates can be lower when work takes longer than a period.

Example of a held target with the new default:

```python
from boats.surveyor.backend.sdk import MissionControl

with MissionControl.connect() as mc:
    with mc.control(label="20 Hz input") as control:
        control.hold(3, thrust_pct=20, thrust_diff_pct=0)
```

Example of changing targets at the same default rate:

```python
with MissionControl.connect() as mc:
    with mc.control(label="20 Hz sequence") as control:
        control.stream(
            {"thrust_pct": thrust, "thrust_diff_pct": -5}
            for thrust in (10, 20, 30, 20, 10)
        )
```

Both examples request standby when the operation ends. The normal command
authorization, fresh telemetry, and control-ownership requirements apply.

## Live read-only verification

A successful SSH inspection on December 2 verified:

- Controller: `192.168.0.50`, TS-7800, Linux `2.6.21-ts`, ARMv5.
- `getconf CLK_TCK`: **100**.
- `/searobot/asv` still points to `tses/asv121`.
- `/searobot/LLC` still points to `tses/XYCAT4`.
- Both executables, `COMM.cfg`, and `init.sea` match the original tracked
  checksums from the November 24 recovery copy.
- The supervisor, low-level controller, communications bridges, and GPS time
  helper were running. The supervisor's data directory was `/mnt/cf_usb/data`.

The remote commands only read system identity, process state, symlinks, clock
settings, uptime, and checksums. No motor command, filesystem write, service
restart, or power operation was requested on the vessel. Connection
credentials are not included in the evidence or this document.

## Prepared onboard candidate

Local directory:

`/Users/user/Documents/mission-control/logs/surveyor/control_20hz_update_20261202/`

The candidate is derived from the checksum-verified `asv121` backup. It
changes two ARM instructions, at `0xb4cc` and `0xb4d0`; four bytes differ
inside that eight-byte region. File size and the rest of the executable are
unchanged. The original skip destination is retained. The original
`XYCAT4` executable, calibration/configuration files, and shared timebase are
not part of this candidate change.

This is a custom binary candidate, not a vendor build. The earlier offline
[investigation](CONTROL_COMMAND_RATE_INVESTIGATION_2026-12-02.md) describes
the instruction and timing checks and their limits. The live clock value of
100 ticks per second agrees with a 50 ms candidate forwarding interval;
achieved timing still requires validation on the vessel.

| File identity | Digest |
| --- | --- |
| Original `asv121` MD5, matched live | `8e318c8e137f0b4a9531bacb044ea523` |
| Original SHA-256 | `2c21069cf6029acfa9231465804f362a958807abef0838e26878baa7a96ecfe1` |
| Candidate MD5 | `6bd7c7bf0f965d143e224d5c390d4423` |
| Candidate SHA-256 | `75e22c03abaee468049c9f9c7a9bcc2a6f677286684fbcf309d3d3599314984f` |

The candidate has no execute permission on the laptop and has not been copied
to the controller. The original backup remains at the locations recorded in
the [backup/update record](CONTROLLER_TELEMETRY_UPDATE_2026-11-24.md).

## Input-delay diagnosis from the latest recording

The December 2 recording at
`logs/surveyor/20261202_180346_437388_f9df89de/events.jsonl` contains
341 transmitted commands and 87 observed controller-bus `PSEAC` messages.
Analysis on the ground-station timestamps found:

| Stage | Observed timing |
| --- | --- |
| Laptop command transmission | Median interval 54.25 ms |
| Backend command request to socket-write completion | Median 0.163 ms; maximum 0.621 ms |
| Controller-bus `PSEAC` forwarding | Median interval 209.88 ms |
| Controller-bus `PSEAD` feedback | Median interval 499.91 ms |

The supervisor's forwarding gate is a concrete shared bottleneck for joystick
and programmatic commands. Its phase can add nearly 210 ms before a changed
target is forwarded. The inspected low-level thrust routine has a separate
nominal 50 ms processing interval. Those are scheduling contributions, not
measured end-to-end motor latency or guaranteed upper bounds; network delays,
direction-change dwell, and mechanical response are additional factors.
Reported thrust can also appear late because its feedback is published only
about every 500 ms on the controller bus. Socket-write completion establishes
local transmission, not onboard acceptance or motor actuation.

## Proposed onboard deployment scope and rollback

**Proposal only: no installation, restart, or hardware validation has been
performed. Documenting this procedure does not authorize deployment.**

The proposed change replaces only the selected supervisory executable.
`/searobot/asv` currently selects `tses/asv121`; the candidate described above
changes two instructions in its routine forwarding timer, allowing forwarding
when `20 * elapsed_ticks >= ticks_per_second` instead of the original
`5 * elapsed_ticks > ticks_per_second`. At the previously verified 100 ticks
per second, that changes the earliest timing eligibility from 210 ms to 50 ms.
Actual forwarding frequency and motor response remain to be established.

The candidate is a build-specific binary patch, not a vendor-supported source
build. Its SHA-256, file size, original instruction words, and confinement of
the four differing bytes to the two-instruction region were reverified locally.
These checks do not validate whole-program behavior or hardware operation.

The intended deployment sequence is:

1. Confirm explicit authorization for onboard changes and that propulsion is
   physically unable to produce thrust during installation and bench tests.
2. Recheck the live executable identity, active symlink, startup arguments,
   configuration, and process state. Stop if the original build differs from
   the verified backup. Preserve the live original and record the rollback
   target before switching anything.
3. Transfer the candidate alongside the original, verify its checksum on the
   vessel, and preserve the original executable and configuration. Stop the
   supervisor through a reviewed process transition, select the candidate, and
   restart it with the existing arguments and configuration. Do not overwrite
   the original executable while it is running.
4. Verify which executable is running, connectivity and control authority.
   Compare known changing targets on the normal Primary operator path with
   port-8002 forwarding and port-8201 thruster output. Check achieved intervals,
   target values, sustained load, mode transitions, standby/stop, stale or lost
   input, disconnect/reconnect, and direction-change handling. Constant zero
   commands alone cannot verify changing-target application because unchanged
   serial outputs can be suppressed.
5. If startup, timing, target handling, or control safeguards fail validation,
   stop the candidate, restore the original selection, restart with the saved
   arguments, and verify original identity and behavior before resuming use.
   Retain before/after logs and record the actual deployment or rollback state.

This is a deployment outline, not an executable service runbook. The saved
`/etc/init.d/asv.sh` starts and stops the broader ASV stack through helper
scripts; a generic service restart must not be assumed to restart only the
supervisor. Review the live helpers and their dependencies before selecting a
process transition.

The planned change does not modify `XYCAT4`, thruster calibration, serial baud
rates, GPS settings, shared clock settings, or existing direction-change dwell
logic. It also does not increase `PSEAD` feedback publication frequency. The
faster gate includes mode-specific outgoing commands, so validation must cover
more than joystick traffic. Higher forwarding frequency alone is not evidence
that all targets are applied individually or that motors respond at 20 Hz.

The original/candidate identities, recovery archive, and existing local evidence
are recorded above and in the
[backup and recovery record](CONTROLLER_TELEMETRY_UPDATE_2026-11-24.md).

## Checks completed and remaining

- **12 SDK tests passed:** default 50 ms target pacing, sampling input at send
  deadlines, slow-call behavior, native NMEA over local HTTP, invalid input,
  interruption, no target retry, and preserving the original error if standby
  cleanup also fails.
- **5 targeted joystick checks passed:** 50 ms scheduling, centered/connected
  joystick requirement, stale UI stop, scoped control release, and continued
  control during a renderer stall. The simulated fixture now explicitly
  enables recording, which the control path requires.
- Ownership/watchdog regression checks: **12 passed, 1 failed**. The failure
  expects global stop to be latched by ordinary thruster power-off. The same
  assertion fails on unchanged Git `HEAD`; it is not introduced by this rate
  update. No unrelated power behavior was changed.
- Original local executable copies still match the verified backup; the
  candidate disassembly and exact byte differences were checked separately.

Onboard installation and bench validation are not part of this update, per
the user's explicit instruction. Any future deployment would need an isolated
test setup, preservation of the verified original executable, active-build
verification, and a controlled service transition. Its validation would compare
known Primary-port inputs against port-8002 forwarding and inspect thruster-bus
output separately, while preserving operator authority, lost-input stop,
disconnect handling, and direction-change behavior. The earlier investigation
describes why unchanged zero targets alone cannot establish the application
rate of changing motor targets.

Saved local evidence:

- [Live pre-change inspection](/Users/user/Documents/mission-control/logs/surveyor/control_20hz_update_20261202/live-build-before.txt).
- [Original/candidate manifest and unchanged onboard status](/Users/user/Documents/mission-control/logs/surveyor/control_20hz_update_20261202/manifest.json).
- [Candidate disassembly](/Users/user/Documents/mission-control/logs/surveyor/control_20hz_update_20261202/candidate-disassembly.txt).

No comments were added to application code for this update. Existing SDK
convenience methods and other in-progress changes in the workspace were
retained.

## Follow-up: paused recording blocked mode selection

The UI reported `Could not record Surveyor command request` when selecting
modes or enabling the joystick with recording paused. The recorder deliberately
returns false when it skips an event while paused, and the command path had
treated that as a recording failure. The earlier fixture's explicit recording
enable did not exercise this production case.

The initial fix allowed paused or saved recording without resuming it. The
user subsequently clarified that recording must be optional and independent
of control even when recording fails. The final policy below supersedes the
initial recording-failure interlock.

Validation: **23 tests passed** across paused/saved UI mode and joystick control,
20 Hz scheduling, SDK targets over loopback HTTP, recording queue failures,
experiment-batch admission, interruption, and standby cleanup. Tests used fake
boat transports; no onboard command or file change was made. Restart the local
Mission Control backend to load this source fix.

## Final policy: recording is independent of control

At the user's request, recording state and recording failures no longer govern
command admission, ownership acquisition/renewal, watchdog expiry, or mission
creation/execution. Commands and telemetry make best-effort logging calls.
Recorder exceptions are captured as `recording_error` rather than propagated
into the control path. A recorder open failure no longer prevents the
controller receive worker from starting. Joystick event logging uses the
same protected path as command and telemetry logging.

Pausing, saving, disabling, or failing a recording does not stop the boat or
prevent control. Recording errors remain visible. Explicit recording and
experiment-recording requests can report their own failures; they do not
disable control afterward. Existing control-authority checks, fresh telemetry,
GPS requirements, input leases, disconnect handling, and explicit stop/reset
behavior remain in force.

Regression checks cover recording off/paused/saved, queue overflow, exceptions
during active joystick input, recorder startup failure, ownership and heartbeat
renewal, continued mission upload/execution, and SDK streaming over local HTTP.
No boat commands or onboard changes were made for this policy update.
