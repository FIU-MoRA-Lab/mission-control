# Mac–Pi rate tests

Measured December 15, 2026 on the installed Mac/Pi services over encrypted SSH
and Ethernet. Test messages contain eight explicitly synthetic float channels,
an index, metadata, and source boot-clock timestamps. The real Pi CPU monitor's
1 Hz setting is independent of message throughput.

## Measured limits

One synchronous disk commit per sample leveled off around 165–174 samples/s.
After batching and I/O tuning, the normal configured-producer path measured:

| Requested samples/s | Actual emitted samples/s | Average full delivery samples/s | Samples verified | Tail after production |
| --- | --- | --- | --- | --- |
| 500 | 425 | 379 | 6,475 | 1.8 s |
| 1000 | 767 | 323 | 12,986 | 23.3 s |
| 2000 | 814 | 442 | 13,890 | 14.3 s |

All samples in these completed rows matched source payload hashes and received
final storage receipts. Delivery averages include queue draining and polling
error. Higher requested rates built backlog; the burst figures do not establish
a long-running real-time ceiling. An attempted final unpaced run was interrupted
when the USB adapter disappeared and is excluded from these rate results.

## Higher-rate outage test

A configured 300 Hz producer emitted all **12,000 samples in 40 seconds**. The
data tunnel was stopped for about 10 seconds while acquisition continued. The
Pi committed **3,234 samples during the measured disconnected interval**. All
12,000 samples reached the Mac with matching payloads and final receipts.

The delivery window was 56.9 seconds, including the outage; transfer continued
for about 16.9 seconds after production ended. This verifies buffered recovery,
not continuous 300 Hz delivery during disconnection. The adapter interruption
was recovered and the normal sensor list was restored after testing.

## Active Ethernet profile

- Ingestion batches: up to 128 samples or 50 ms, flushed on timeout, EOF, or clean shutdown.
- SQLite commits remain FULL synchronous; acceptance follows commit. Pending batches wait in memory before commit.
- Bounded 32 MiB SQLite cache and roughly 32 MiB WAL checkpoint threshold.
- Transfer pages: up to 512 records / 256 KiB; 250 ms peer inventories.
- Archive payload pacing: 1 MiB/s per node, excluding control and network overhead.
- Finite test producers removed; the real CPU monitor is restored.

The original 16 KiB/s inventory is backed up at
`state/fleet/fleet-low-bandwidth.json`. Ethernet settings are not radio throughput
recommendations. Storage and receipt traffic constrained the measured pipeline;
no thermal throttling was observed during monitoring.

Raw results in this checkout:

- [All rate results](../../state/fleet/rate-test-report.json)
- [Configured-producer ramp](../../state/fleet/rates-configured-service.json)
- [300 Hz outage test](../../state/fleet/rates-endurance.json)
- [Final sample/receipt integrity check](../../state/fleet/rate-final-integrity.json)
