"""Smoothly raise forward input to 100%, then lower it to neutral by time."""
from boats.bluerobotics.experiments.motion_timed._common import RAMP_UP_S, RAMP_DOWN_S, total_seconds


def run(mc, *, seconds=None):
    total = total_seconds(mc, seconds, RAMP_UP_S + RAMP_DOWN_S)
    up = RAMP_UP_S if seconds is None else total / 2
    with mc.armed_manual():
        with mc.control() as control:
            control.play([
                (0, {"throttle": 0, "steering": 0}),
                (up, {"throttle": 1, "steering": 0}),
                (total, {"throttle": 0, "steering": 0}),
            ])


EXPERIMENTS = {"timed-acceleration": run}
