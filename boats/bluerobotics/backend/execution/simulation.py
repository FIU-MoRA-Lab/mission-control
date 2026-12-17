"""Kinematic actuator used only by simulated executions; no hardware access."""
import math
from boats.bluerobotics.backend.mapping.constraints import waypoint


class SimulationActuator:
    mode = "simulation"

    def __init__(self, position, heading):
        self.position, self.heading, self.speed = position, heading, 0.0
        self.navigation = False
        self.testing_without_gps = False

    def state(self):
        return self.position, self.heading, self.speed

    def apply(self, target, dt):
        if target["kind"] == "axes":
            throttle, steering = target["throttle"], target["steering"]
        else:
            throttle = (target["left"] + target["right"]) / 2
            steering = (target["left"] - target["right"]) / 2
        self.speed = throttle * 2
        self.heading = (self.heading + steering * 120 * dt) % 360
        angle = math.radians(self.heading)
        self.position = waypoint((math.sin(angle)*self.speed*dt, math.cos(angle)*self.speed*dt), self.position)

    def neutral(self):
        self.speed = 0.0
