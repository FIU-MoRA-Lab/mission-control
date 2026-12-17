"""Pure route tracking and steering. No clock, threads, I/O, or MAVLink."""
from dataclasses import dataclass
import math
from boats.bluerobotics.backend.mapping.constraints import xy, projection
from .maneuvers import heading_error, heading_steering


@dataclass(frozen=True)
class Guidance:
    leg: int
    progress: float
    tracking_error_m: float
    requested_throttle: float
    throttle: float
    steering: float
    completed: bool = False


class RouteFollower:
    def __init__(self, plan):
        self.plan = plan
        self.leg = 0
        self.launched = False

    def step(self, position, heading_deg):
        plan = self.plan
        # Only advance through successive endpoints; never select a nearest leg.
        while True:
            leg = plan.legs[self.leg]
            p, end = xy(position, leg.start), xy(leg.end, leg.start)
            progress, error = projection(p, (0,0), end)
            distance = math.dist(p, end)
            # Internal knots define the input profile: an arrival-radius shortcut
            # would start the next ramp before the requested midpoint peak.
            reached = (distance <= plan.arrival_radius_m if self.leg == len(plan.legs)-1
                       else progress >= 1 or distance <= 0.01)
            if not reached:
                break
            if self.leg == len(plan.legs)-1:
                return Guidance(self.leg, 1, error, 0, 0, 0, True)
            self.leg += 1
        length = math.hypot(*end)
        lookahead = min(1, progress + 2.0 / length)
        target = end[0]*lookahead-p[0], end[1]*lookahead-p[1]
        desired = math.degrees(math.atan2(target[0],target[1]))
        steering = heading_steering(heading_error(desired, heading_deg))
        requested = leg.throttle.evaluate(progress)
        if requested >= plan.launch_throttle:
            self.launched = True
        throttle = max(requested,plan.launch_throttle) if not self.launched and self.leg == 0 else requested
        return Guidance(self.leg, progress, error, requested, throttle, steering)
