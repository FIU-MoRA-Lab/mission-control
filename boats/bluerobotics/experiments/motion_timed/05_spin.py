"""Request clockwise steering and zero forward input for a fixed duration."""
from boats.bluerobotics.experiments.motion_timed._common import total_seconds, SPIN_S, SPIN_STEERING


def run(mc, *, seconds=None):
    total = total_seconds(mc, seconds, SPIN_S)
    with mc.armed_manual():
        with mc.control() as control:
            control.pulse(total, throttle=0, steering=SPIN_STEERING)


EXPERIMENTS = {"timed-spin": run}
