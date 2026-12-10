"""Request equal forward input for a fixed duration, without heading feedback."""
from functools import partial
from boats.bluerobotics.experiments.motion_timed._common import total_seconds, STRAIGHT_S


def straight(mc, thrust, *, seconds=None):
    total = total_seconds(mc, seconds, STRAIGHT_S)
    with mc.armed_manual():
        with mc.control() as control:
            control.pulse(total, throttle=thrust, steering=0)


EXPERIMENTS = {
    "timed-straight-25": partial(straight, thrust=0.25),
    "timed-straight-50": partial(straight, thrust=0.50),
    "timed-straight-75": partial(straight, thrust=0.75),
    "timed-straight-100": partial(straight, thrust=1.00),
}
