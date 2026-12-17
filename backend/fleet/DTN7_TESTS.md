# DTN7 Mac/Pi test results

Measured December 15, 2026 on the actual Apple Silicon Mac and ARM64 Pi over
Ethernet with the existing encrypted SSH data tunnel. These results use DTN7,
not the earlier Zenoh implementation. Source build: v0.21.0,
`4d1f6e034034639e09404cc54450b5b2bf153eac`, `store_sled` enabled.

## Native retention and recovery

1. Disconnected the data tunnel while keeping SSH management available.
2. Appended 1,000 synthetic eight-float readings on the Pi.
3. Confirmed all local API handoffs completed and recorded DTN7's retained bundle IDs.
4. Restarted the Pi fleet service while offline. All recorded native bundle IDs survived.
5. Paused only the Python sender with SIGSTOP, leaving its DTN7 child running.
6. Restored the tunnel. All 1,000 readings arrived while Python remained paused.
7. Resumed Python; all 1,000 destination archive acknowledgements returned.

The retained queue included nine bundles (sensor batches plus health traffic).
All sample identities and payload hashes matched. This proves forwarding from
DTN7's persisted queue rather than replay from the Python archive. It tests a
service restart, not a power cut or storage-device failure.

Raw recovery evidence: [dtn7-recovery.json](../../state/fleet/dtn7-recovery.json).

## Rate ramp

Finite configured JSONL producers emitted eight synthetic floating-point channels
through the installed SensorManager and FULL-synchronous SQLite archive. Producers
used 12-second targets, with backpressure sometimes extending a blocked final write.
Configuration: batches up to 128 readings / 50 ms, local API injection budget 1 MiB/s.
DTN7 bundles batch multiple readings; these figures are **readings/second**, not
bundles/second. Every row had exact source/destination counts, matching payload
hashes and all destination archive acknowledgements.

| Requested Hz | Readings | Emitted Hz | Completed delivery Hz | Catch-up seconds | All matched |
| --- | --- | --- | --- | --- | --- |
| 500.0 | 6000 | 500 | 359 | 4.7 | yes |
| 1000.0 | 9830 | 677 | 408 | 9.6 | yes |
| 2000.0 | 9558 | 723 | 495 | 6.1 | yes |
| 5000.0 | 9600 | 752 | 442 | 9.0 | yes |
| unpaced | 9654 | 732 | 482 | 6.8 | yes |

Completed delivery is count divided by the observed first-to-last arrival window,
including post-capture catch-up. Short runs and polling make this approximate;
it is not a continuous-link capacity or physical sensor refresh specification.
The emitted rate includes producer backpressure. Requests above available capacity
did not achieve their requested frequency. The best observed completed rate was
about 495 readings/s; high-rate capture reached about 752 readings/s.

Raw ramp results: [dtn7-rates.json](../../state/fleet/dtn7-rates.json).

## Outage during higher-rate capture

A separate 30-second producer emitted **15,000 readings at 500 Hz**. The data
tunnel was stopped for a configured 10-second interval; no new readings reached
the Mac during the disconnected measurement. The Pi accumulated **4,345 additional
readings** between the two offline source snapshots. Those snapshots cover less
than the full outage because the test first waits for in-flight traffic to stop.

All 15,000 readings arrived with matching hashes and 15,000 archive acknowledgements.
The observed arrival window was 50.1 seconds, including the outage and catch-up:
about 299 readings/s over that whole window. Reported catch-up beyond the producer's
elapsed interval was 20.1 seconds; timing begins at first observed arrival, not at
producer launch, so this is an approximate interval comparison.

Raw results: [dtn7-rate-outage.json](../../state/fleet/dtn7-rate-outage.json).

## Relay and failure-boundary checks

The native three-node integration test on the Mac passes source → relay → shore,
with the source stopped and the relay restarted before meeting shore. A 150 kB
incompressible payload forces application fragmentation beneath DTN7's transfer
limit. The relay carries native bundles while its application journal stays empty.
Acknowledgements return when the source rejoins, with no duplicated archive rows.
This is a local three-node test; only the Mac and Pi were physical test computers.

Unit checks cover CRC32C corruption detection, retaining a native bundle when an
archive transaction fails, idempotent delivery, and installer preservation of the
persistent DTN7 store across releases. The fleet/sensor unit suite has 36 passing
checks, plus the passing native three-node integration test.

Normal Pi CPU-temperature/uptime sensing is restored after finite benchmarks.
The existing earlier archive remains intact. See [README](README.md) for use and
[REFERENCE](REFERENCE.md) for clock, bandwidth, storage and deployment details.
