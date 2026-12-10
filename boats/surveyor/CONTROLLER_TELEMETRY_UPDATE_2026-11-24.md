# Surveyor controller telemetry update record — November 24, 2026

## Result

**Backup completed and verified. Controller firmware update not applied.**

The request was to preserve the current settings, increase onboard controller
message rates, and document the previous and new settings. The preservation and
investigation work is complete. A compatible controller source project or
firmware update was not found on the vessel, in the supplied ASVOIS directory,
or in the public sources checked below. There is no verified new firmware or
new rate setting to install. The active controller remains on its original
software and original rates.

This record distinguishes measured current behavior from a proposed future
change. It must not be interpreted as a successful firmware deployment.

The subsequent [onboard architecture investigation](ONBOARD_COMPUTER_ARCHITECTURE.md)
identified a possible runtime report-roster override in the low-level command
parser. It has not been validated or used on the vessel. The absence of source
does not establish that replacing firmware is the only possible way to change
the low-level reporting rate. No verified new rate setting has been applied.

## Previous state, proposed change, and actual state

Controller host: `192.168.0.50`. Hardware/OS identified by the controller:
`ts7800`, ARMv5 Linux `2.6.21-ts`.

| Message/feed | Previous measured rate | Proposed target for a verified update | Actual rate after this attempt |
| --- | --- | --- | --- |
| Battery, `PSEAB`, low-level port 8002 | Approximately 2 Hz | Increase above 2 Hz; 10 Hz is a candidate for vendor validation, not a confirmed supported setting | Unchanged, approximately 2 Hz |
| Control status, `PSEAD`, port 8002 | Approximately 2 Hz | Same candidate target; preserve control authority and watchdog behavior | Unchanged, approximately 2 Hz |
| System status, `PSEAE`, port 8002 | Approximately 2 Hz | Same candidate target | Unchanged, approximately 2 Hz |
| Low-level faults, `PSEAF`, port 8002 | Approximately 2 Hz | Same candidate target; verify fault transitions as well as repeated reports | Unchanged, approximately 2 Hz |
| Attitude, `PSEAA`, port 8002 | Approximately 10 Hz | Retain at least the current rate | Unchanged, approximately 10 Hz |
| Operator telemetry, ports 8001/8003 | Approximately 0.99 Hz; median interval approximately 1.01 s | Separate supervisory forwarding change would be needed for faster operator-port reporting | Unchanged |
| Direct GPS GGA/VTG, port 8200 | Approximately 10 Hz | Retain current receiver output | Unchanged |
| Direct RC, port 8208 | Approximately 10 Hz | Retain current output | Unchanged |

These are message publication rates. In particular, faster battery message
publication would not by itself prove that battery measurements are acquired
more frequently. Sensor polling and measurement age would need verification.

The native recording changes made earlier in this chat already preserve these
existing faster feeds in JSONL, MCAP, and RRD. They do not change onboard rates.
The measured recording is at
`logs/surveyor/native_verification_20261124_5a52b8bd/`, including
`verification.json`: 101 PSEAA messages and 20 each of PSEAB/PSEAD/PSEAE/PSEAF
in approximately ten seconds, with 1,917 matching JSONL/MCAP events.

## Installed software and timing evidence

| Active path | Target saved in the backup | MD5 of original target |
| --- | --- | --- |
| `/searobot/LLC` | Symlink to `tses/XYCAT4` | `343fc3c2912b9a63844ce660d2162658` |
| `/searobot/asv` | Symlink to `tses/asv121` | `8e318c8e137f0b4a9531bacb044ea523` |

Read-only inspection found a timed low-level loop and a ten-slot transmit
sequence in `XYCAT4`. The sequence dispatch at `0xda18`–`0xda50` calls
`Send_NMEA` using the report roster in the `Mode` buffer and advances/resets
the slot counter. The compiled initializer is `LBDJFESs`. A subsequently
inspected command-parser path can copy a longer field into that buffer;
whether it can safely change the roster through the operational command path
remains unverified. Live output confirms approximately 2 Hz for the status messages above.
PSEAA also has a separate approximately 0.1-second send check at
`0xd9e4`–`0xda14`.

In `asv121`, the operator publishing gate at `0xb6ec`–`0xb70c` compares elapsed
ticks against one full second before processing the outgoing batch. The
inspected `PSEAY` handler does not modify that gate. No documented runtime rate
setting was identified for the requested status-message change.

Debug information in `XYCAT4` identifies `XYCAT.c` and the original build
directory `/home/hldewar/sw-devel/asv/VLow`. The corresponding project source
was not found by the onboard searches. The presence of GCC and Make on the
vessel does not supply that missing project or establish build compatibility.

## Saved settings and recovery files

Backup identifier: `20261124T212113Z` (November 24, 2026, 4:21:13 PM EST).
The onboard archive was completed at approximately 21:22 UTC.

Onboard backup directory:

`/mnt/cf_usb/controller-backups/20261124T212113Z/`

Local backup directory:

`/Users/user/Documents/mission-control/logs/surveyor/controller_update_20261124T212113Z/`

The local `onboard/` subdirectory contains:

- `searobot-before.tar.gz`: all of `/searobot`, including installed binaries,
  configuration, startup helpers, and symlinks, plus `/etc/init.d/asv.sh`.
- `archive-files.txt`: inventory of the 32 archive entries.
- `active-files-before.md5`: checksums of the two active binary targets,
  `COMM.cfg`, `STRINGS.ini`, `init.sea`, and the service startup script.
- `archive.md5`: original onboard archive checksum.

Additional local evidence includes `backup-verification.json`,
`backup-inspection.txt`, `source-check.txt`, `public-repository-search.json`,
and `asvois-inspection.json`. The `original/` directory contains copies of
the onboard `COMM.cfg`, `STRINGS.ini`, `init.sea`, `/etc/init.d/asv.sh`, and the
local ASVOIS INI file. Credentials from `usv_shutdown.bat` were not copied into
the report or recovery archive.

Archive digests:

| Digest | Value |
| --- | --- |
| MD5, matched to the onboard manifest | `1157f888803e1002c60a22883e99c4fe` |
| SHA-256, calculated from the local copy | `d08a2b534ed6c24e42a18228e600d3454328d97ae2463f026b0c83f52a00dd9b` |

Original configuration digests:

| File | MD5 |
| --- | --- |
| `/searobot/COMM.cfg` | `662534bed05bd57af14dfd44bc64860e` |
| `/searobot/STRINGS.ini` | `346ae6a3039b155a8e31caca58efae70` |
| `/searobot/init.sea` | `34694823b953c25cb9c3f4d51ad24a89` |
| `/etc/init.d/asv.sh` | `7eafc8c3f7d8ed11a81eb3b90b73ab8f` |

Verification performed:

1. Created the archive on onboard USB storage and listed its contents.
2. Copied the archive and manifests to the laptop using SCP.
3. Matched the copied archive's MD5 against the onboard manifest.
4. Opened the archive locally and matched all six tracked files against their
   original-file checksums.
5. Verified the active symlink targets in the archive.
6. Re-read the active onboard file checksums after backup; all six remained
   unchanged.

The backups are local recovery artifacts under the repository's ignored
`logs/` directory; they are not included in a Git commit automatically.

## Source and update-package search

The supplied `/Users/user/Documents/asvois/` directory contains the Windows
operator executable, its UI resource and INI file, magnetic-model data, a sound
file, and the existing shutdown script. It contains no `XYCAT.c`, controller
project source, or matching ARM firmware update package. Generic occurrences
of “firmware” and “update” in runtime-library strings are not evidence of a
controller updater.

Public searches on November 24, 2026 covered the exact installed binary names,
`XYCAT.c`, ASVOIS, HYCAT firmware downloads, SeaRobotics controller source, and
the known Surveyor repositories. No matching deployable update was located.
This is a search result, not a claim that SeaRobotics cannot supply one.

| Source checked | Result |
| --- | --- |
| [FIU Surveyor repository](https://github.com/FIU-MoRA-Lab/searobotics_surveyor), commit `8341aa68fe5ef63cbaea087f219353e0d5129426` | Complete 46-file inventory checked; Python client/sensor software and shared libraries; no controller C source or matching firmware candidate |
| [Original Surveyor repository](https://github.com/Xioeng/surveyor_asv), commit `4824e86676650fb9c0d7b0b1d44dd63a6266b55c` | Complete 18-file inventory checked; Python client software; no controller C source or matching firmware candidate |
| Referenced `FIU-MoRA-Lab/searobotics_surveyor_automation` | GitHub API returned HTTP 404; contents could not be inspected |
| [SeaRobotics Surveyor/HYCAT product information](https://searobotics.com/products/autonomous-surface-vehicles/sr-surveyor-class/) | Product and sensor information; no matching controller source/update download located |
| [SeaRobotics ASV training information](https://searobotics.com/news/asv-training-in-action-uncrewed-vehicles-still-need-trained-crews/) | Manufacturer describes its autonomy software and OIS interface as proprietary |

## What is required to complete the update

There are two possible routes, neither completed:

1. Validate the possible runtime report-roster override, including command
   forwarding, operating-mode effects, slot limits, and hardware timing. No
   command has been sent to test this lead, and no maximum higher status rate
   has been established.
2. If a firmware change is required, obtain a compatible SeaRobotics source
   project and build instructions or a verified vendor build. It must match
   this TS-7800 HYCAT and its `XYCAT4` hardware configuration.

Either route requires a reviewable change, validation against the saved
configuration, controlled testing, and source-labelled rate and recording
checks. Verification must distinguish message publication from sensor
measurement freshness and confirm correct status/fault transitions and
uninterrupted control-link monitoring. Control-loop and watchdog behavior must
be preserved. The existing recovery copy remains available. No arbitrary
replacement firmware, unverified executable patch, or report-roster command
was deployed.

[SeaRobotics contact information](https://searobotics.com/contact/) is the
manufacturer route for obtaining the matching source/build or an update.
No message or support request was sent on the user's behalf.

## Recovery procedure

No rollback is required for this attempt because the active binaries,
configuration, and symlinks were not changed, and no service was restarted.
The only onboard writes were the new backup directory and its recovery files.

If a future validated deployment needs to be rolled back:

1. Enter vessel maintenance conditions and stop the ASV service before replacing
   active executables. Keep an independent recovery connection available.
2. Verify `searobot-before.tar.gz` against `archive.md5` before restoration.
3. Restore only the required original binary/configuration entries from the
   archive. For this software, the original executable entries are
   `searobot/tses/XYCAT4` and `searobot/tses/asv121`; preserve the `searobot/LLC`
   and `searobot/asv` symlink targets recorded above. Restore the saved
   configuration/startup script only if those files were changed by the
   deployment. Do not restore the entire archive over new mission/log files.
4. Match restored files to `active-files-before.md5`, restart the ASV service,
   and verify standby/control authority, fault reporting, and the original
   publication rates before returning to operation.

No comments were added to application or controller code files during this
backup/update attempt.
