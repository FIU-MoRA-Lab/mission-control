# Surveyor control-command rate investigation — December 2, 2026

The subsequent [20 Hz implementation record](CONTROL_RATE_UPDATE_2026-12-02.md)
documents the completed application source changes and a generated local
onboard candidate. This document records the earlier investigation, before
that candidate was generated. No onboard candidate has been installed.

## Finding and deployment state

There is a concrete software path to investigate increasing thrust and
differential-thrust delivery from the existing nominal 5 Hz to **10 Hz or
20 Hz**: change the supervisor's routine `PSEAC` forwarding condition while
keeping the low-level controller's existing nominal 20 Hz schedule.

These are proposed rates for validation, not verified supported settings.
The inspection found no dedicated rate setting for this gate in the saved
configuration files. A runtime telemetry-roster override investigated earlier
belongs to the low-level reporting path and does not change this supervisory
command gate.

**No onboard command was sent, no SSH connection was made, and no firmware or
configuration was installed during this December 2 investigation.** No modified
controller executable was generated. The assembly artifacts described below
are small offline instruction experiments, not installable firmware.

All binary findings refer to the verified November 24 recovery copies of
`asv121` and `XYCAT4`. The running vessel's files and state were not rechecked
on December 2. Any eventual deployment must first establish that the active
build still matches the inspected one.

## The relevant stages

| Stage | Behavior established | What changing it achieves |
| --- | --- | --- |
| Mission Control joystick sender | Nominal 50 Hz, one combined thrust/differential target every 20 ms. | It already supplies targets faster than the identified onboard forwarding and processing schedules. |
| Python SDK | One command per successful `set_thruster_mode(thrust, thrust_diff)` call; no automatic repeating sender. | A user loop controls transmission frequency, subject to request overhead. This does not remove the onboard gate. |
| `asv121` supervisory forwarding | Nominal 5 Hz; the previous passive capture saw approximately 4.8 Hz on port 8002. | This is the first identified place to change for faster normal target delivery. |
| `XYCAT4` thrust processing | `Control_Thrust` is called under a nominal 20 Hz scheduler. | This provides an existing processing cadence against which 10/20 Hz forwarding candidates can be evaluated. |
| Thruster serial output | Commands are written when the calculated target changes, or after a refresh interval; direction-change handling can hold output at zero. | An unchanged target need not generate a serial write on every 20 Hz processing opportunity. |
| Physical motor response | Not independently characterized by this investigation. | A higher packet or processing rate does not establish a corresponding mechanical response rate. |

Normal command flow remains:

```mermaid
flowchart LR
    Input["Joystick sender: nominal 50 Hz\nPython: caller's frequency"]
    Primary["Primary operator TCP bus 8001"]
    ASV["asv121\nCurrent forwarding: nominal 5 Hz\nCandidates: 10 Hz / 20 Hz"]
    LLC["LLC / XYCAT4 on bus 8002\nThrust processing: nominal 20 Hz"]
    THR["Thruster serial bridge 8201\nChanged targets or refresh"]
    Input --> Primary --> ASV --> LLC --> THR
```

## Where the 5 Hz limit comes from

The existing reconstruction is documented in
[Onboard computer architecture](ONBOARD_COMPUTER_ARCHITECTURE.md#thrust-and-differential-command-rates).
The key instructions are in `asv121`:

- `0xb4ac`–`0xb4bc`: obtain current ticks, subtract the previous forwarding
  tick count, and form the elapsed interval.
- `0xb4c0`: multiply that elapsed interval by five.
- `0xb4cc`–`0xb4d0`: compare it with ticks per second and skip the normal
  forwarding block unless `5 * elapsed_ticks > ticks_per_second`.
- `0xb4f0`–`0xb4fc`: update the previous-send timestamp after the existing
  mode-specific checks.
- `0xb548`–`0xb618`: construct the current thrust/differential fields and
  write the routine command to `comm_tbl[COMM_LLC].sd`, port 8002 in the
  saved `COMM.cfg`.

The source-line information maps the gate to the original `asv.c`, line 2920,
under `/home/hldewar/sw-devel/asv/VCtrlr/`. That is build metadata, not a
source file found locally. The factor five is encoded in an instruction; it
is not read from a dedicated frequency variable at this gate.

The earlier recording contained 49 low-level-bus `PSEAC` messages over roughly
ten seconds, with a median interval of `0.209932` seconds. That is consistent
with the strict comparison, clock quantization, and nominal 5 Hz scheduling.
It was a passive observation, not a controlled test with a known 50 Hz
input sequence.

## New finding: the low-level thrust routine has a 20 Hz schedule

The `XYCAT4` instructions at `0xd2a0`–`0xd2bc` use the previous scheduler
timestamp, identified in debug information as `pticks20`. They form
`20 * elapsed_ticks` and skip the scheduled body while that value is smaller
than ticks per second. The timestamp is updated when the body runs.

`Control_Thrust` is called at `0xd6e4` inside that scheduled body. This extends
the earlier finding about the telemetry slots: the 20 Hz scheduler also
covers the thrust-control function, rather than only message publication.

This is a nominal software processing rate. Device traffic, scheduling,
execution delays, and the surrounding conditions can reduce achieved rates.
It is not a hard real-time guarantee or the manufacturer's maximum motor
specification.

The routine itself contains additional output logic:

- A direction-change/dwell path appears at `0xc440`–`0xc494`. Its debug data
  names include `i_move_prev`, `i_dwell_ticks`, and `miThr_dwell_ticks`.
  Those guards are material to propulsion behavior and are outside the
  proposed supervisory gate change.
- At `0xc4b0`–`0xc4bc`, a changed command proceeds toward output immediately
  within the scheduled routine.
- An unchanged command passes a separate time comparison at
  `0xc4c0`–`0xc4dc`; the comparison is consistent with refreshing after more
  than half a second rather than writing every cycle.
- The serial-output call is at `0xc518`.

Both main programs configure a 5,000 microsecond `select` timeout in their
saved code. This is an I/O wait timeout, not a guaranteed 200 Hz execution or
command-application rate. Readable traffic can wake the programs sooner.

The identified low-level schedule makes 20 Hz a sensible upper candidate
before considering a change to the low-level scheduler itself. It does not
establish that every 20 Hz upstream update will be separately applied, or
that 20 Hz is a hardware maximum. Changing the low-level schedule would
require a broader review of its other scheduled tasks and control behavior.

## Candidate change and offline verification

The preferred implementation route is a matching source build or verified
vendor build that adjusts the supervisory forwarding condition. Conceptually,
the normal timing conditions would be:

| Variant | Condition permitting the scheduled forwarding block |
| --- | --- |
| Current | `5 * elapsed_ticks > ticks_per_second` |
| Candidate 10 Hz | `10 * elapsed_ticks >= ticks_per_second` |
| Candidate 20 Hz | `20 * elapsed_ticks >= ticks_per_second` |

These are reconstructed timing conditions, not a complete source patch. The
existing mode checks, target limits, command construction, error handling,
and authority/failsafe paths must still be retained and validated.

There is also a technically narrow binary-change candidate for this exact
build. Keeping the existing multiplication by five, the comparison can use
the scaled value with an additional left shift of one or two. A changed
conditional branch then skips while the interval is too short. That affects
the two instructions at `0xb4cc` and `0xb4d0`; the branch destination remains
`0xb6ec`, and instruction sizes do not change.

This is an engineering candidate, not a claim that arbitrary binary editing
is safe. The gate is shared by routine outgoing commands and includes
mode-specific behavior, so its effects are broader than joystick traffic
alone. Missing source, operating-mode interactions, sustained load, timing
wraparound, and hardware behavior still require review. The offline checks do
not cover all those cases.

The offline work performed on December 2 was:

1. Assembled small ARMv5TE instruction snippets for the current comparison
   and both candidate comparisons with Clang.
2. Disassembled them independently with `objdump`.
3. Matched the current snippet's two instruction words exactly to the saved
   `asv121` instructions.
4. Verified that both candidate branches retain the original skip destination
   when projected to the original addresses.
5. Checked the encoded comparison/branch arithmetic for **8,880 cases** across
   tick rates 100, 128, 250, and 1,000, with elapsed intervals from zero through
   two seconds. The bounded checks matched each intended condition.
6. Rechecked that the original executable copies were unchanged.

This was not whole-program emulation or a hardware test. No controller
executable was patched. The source build needed for the preferred route is
still missing.

Clock quantization is relevant. The following is an arithmetic example at
100 ticks per second, not a fresh measurement of the vessel's clock:

| Variant | Earliest eligible tick count | Ideal arithmetic interval | Ideal arithmetic ceiling |
| --- | ---: | ---: | ---: |
| Current strict 5 Hz condition | 21 | 210 ms | Approximately 4.76 Hz |
| Candidate 10 Hz condition | 10 | 100 ms | 10 Hz |
| Candidate 20 Hz condition | 5 | 50 ms | 20 Hz |

Real rates can be lower. Simply scaling a strict comparison while ignoring
the clock boundary can miss the requested rate, which is why the comparison
semantics were checked explicitly.

## Approaches that do not resolve this control-input limit

| Approach | Finding |
| --- | --- |
| Increase the laptop's joystick rate above 50 Hz | Does not remove the supervisor's 5 Hz forwarding gate or the low-level 20 Hz processing schedule. |
| Increase `record_rate` in the FIU HDF5 logger | Changes recording snapshots, not command forwarding. |
| Edit `STRINGS.ini` or add more report types to the low-level `Mode` roster | Concerns telemetry selection, not this command timer. |
| Change serial baud rates in `COMM.cfg` | Changes transport configuration; the fixed supervisor timing condition remains. |
| Alter the shared ticks-per-second value | Changes the timebase used by multiple unrelated paths. This is not a dedicated command-rate control and would invalidate assumptions about timing elsewhere. |
| Send directly to port 8002 while the supervisor keeps running | Bypasses the normal operator/supervisory path and competes with its repeated target writes. No direct-control bypass was implemented or tested. |

## What remains before an operational update

The next validation target is **10 Hz forwarding**, followed by **20 Hz** if
the first stage behaves correctly. That staged choice is an engineering test
proposal based on the inspected schedules, not a vendor rate recommendation.

An eventual test must use the normal Primary operator path and an appropriate
bench setup with propulsion unable to produce thrust. It needs to establish
the live build identity, compare known input target changes against port-8002
forwarded commands, and inspect thruster-bus output separately. Constant zero
targets can verify the forwarding interval but cannot prove the application
rate of changing motor targets, because unchanged-output suppression exists.

Checks also need to cover stale/lost input, control authority changes,
disconnect/reconnect, neutral/stop behavior, relevant mode transitions, and
the existing direction-change handling. Motor response is a separate
validation after software timing and isolation checks.

The earlier [backup and recovery record](CONTROLLER_TELEMETRY_UPDATE_2026-11-24.md)
contains the original binaries, configuration, active symlink targets, and
checksums. No rollback was needed for this investigation because no onboard
deployment occurred.

## Saved evidence

Local evidence directory:

`/Users/user/Documents/mission-control/logs/surveyor/control_rate_investigation_20261202/`

- [Verification results and build identities](/Users/user/Documents/mission-control/logs/surveyor/control_rate_investigation_20261202/verification.json).
- [Low-level scheduler, thrust-output, and supervisory gate excerpts](/Users/user/Documents/mission-control/logs/surveyor/control_rate_investigation_20261202/binary-evidence.txt).
- [Instruction experiment disassembly](/Users/user/Documents/mission-control/logs/surveyor/control_rate_investigation_20261202/gate-experiment-disassembly.txt).
- [Earlier full forwarding-gate/destination evidence](/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/analysis/command-rate-evidence.txt).
- [Earlier passive rate recording](/Users/user/Documents/mission-control/logs/surveyor/native_verification_20261124_5a52b8bd/verification.json).

The directory also contains `gate-experiment.s` and `gate-experiment.o`, the
small assembly experiment and its object file. They are not a replacement for
`asv121` or `XYCAT4`. Evidence under ignored `logs/` is not automatically
included in Git.

Additional public searches for `prevticksPIC`, SeaRobotics `asv121` source,
and SeaRobotics command-rate information across GitHub and the manufacturer/
HYPACK domains returned no results for those specific queries on December 2.
This does not establish that a compatible source project or vendor update
cannot be obtained. No support message was sent on the user's behalf.
