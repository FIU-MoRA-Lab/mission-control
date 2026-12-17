"""Increase thrust to the route midpoint, then decrease it to the endpoint."""

from boats.bluerobotics.experiments.motion._paths import acceleration_path
from boats.bluerobotics.experiments.motion._common import START, END, START_HEADING_DEG, TRANSIT_SPEED_MPS


def run(mc):
    with mc.armed_manual():
        mc.navigate(START, speed_mps=TRANSIT_SPEED_MPS, heading_deg=START_HEADING_DEG)
        path = acceleration_path(START, END)
        mc.run("acceleration-to-end", path).wait_until_finished()
        mc.navigate(START, speed_mps=TRANSIT_SPEED_MPS, heading_deg=START_HEADING_DEG)
