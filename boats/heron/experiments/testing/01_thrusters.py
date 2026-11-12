"""Isolated right-thruster bench test at 99%, for 60 seconds total.

Uses two 30-second Rover motor tests, avoiding steering/throttle mixing.
Requires --mode live --no-gps. Each test starts and finishes disarmed,
so there is a disarm/restart gap between the two pulses.
"""


def run(mc):
    for pulse in range(1, 3):
        print(f"right thruster: 99% for 30 seconds (pulse {pulse}/2; 60 seconds total)", flush=True)
        mc.test_thruster("right", throttle_pct=99, duration_s=30)
