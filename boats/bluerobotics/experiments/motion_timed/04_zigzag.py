"""Alternate left/right steering; each backend-timed leg ends at neutral."""
from boats.bluerobotics.experiments.motion_timed._common import (
    ZIGZAG_LEG_S, ZIGZAG_THROTTLE, ZIGZAG_STEERING, total_seconds,
)


def run(mc, *, seconds=None):
    total = total_seconds(mc, seconds, 4 * ZIGZAG_LEG_S)
    with mc.armed_manual():
        with mc.control() as control:
            for direction in (-1, 1, -1, 1):
                control.pulse(
                    total / 4,
                    throttle=ZIGZAG_THROTTLE,
                    steering=direction * ZIGZAG_STEERING,
                )


EXPERIMENTS = {"timed-zigzag": run}
