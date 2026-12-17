"""Hardware actuation through standard ArduRover MAVLink inputs."""
import math
import time
from pymavlink import mavutil
from boats.bluerobotics.backend.models import Waypoint

class LiveActuator:
    def __init__(self, vehicle, position, heading):
        self.vehicle = vehicle
        self.mode = "live"
        self.position,self.heading,self.speed = position,heading,0.0
        self.navigation = False
        self.testing_without_gps = False

    def state(self):
        self.check_live()
        c = self.vehicle
        if self.testing_without_gps:
            values = [float(v) if isinstance(v,(int,float)) and math.isfinite(v) else 0.0 for v in (c.lat,c.lon,c.heading,c.groundspeed)]
            return Waypoint(values[0],values[1]),values[2],values[3]
        return Waypoint(c.lat,c.lon),c.heading,c.groundspeed

    def check_live(self):
        c = self.vehicle
        now = time.monotonic()
        if not c.connected or c._last_vehicle_heartbeat is None or not c.check_vehicle_link(now):
            raise ValueError("Live control requires a fresh vehicle heartbeat")
        allowed_modes = {"MANUAL", "AUTO"} if self.navigation else {"MANUAL"}
        if not c._confirmed_armed or c._confirmed_mode not in allowed_modes:
            raise ValueError(f"Live control requires confirmed MANUAL/armed state (mode={c._confirmed_mode}, armed={c._confirmed_armed})")
        from .input_calibration import steering_type
        if steering_type(c._control_parameters, now) != 0:
            raise ValueError("SDK control requires PILOT_STEER_TYPE=0")
        if self.testing_without_gps:
            return
        if c.fix_type < 3 or now - c._last_fix_at > 3:
            raise ValueError("GPS fix lost or stale")
        if now-getattr(c,"_last_position_at",0) > 1 or now-getattr(c,"_last_heading_at",0) > 1:
            raise ValueError("Live position or heading is stale")
        if not all(math.isfinite(v) for v in (c.lat,c.lon,c.heading,c.groundspeed)):
            raise ValueError("Invalid vehicle state")

    def apply(self, target, dt):
        kind = target["kind"]
        if kind == "axes":
            throttle,steering = target["throttle"],target["steering"]
        else:
            throttle = (target["left"]+target["right"])/2
            steering = (target["left"]-target["right"])/2
        self.check_live()
        # Raw standard Rover throttle/steering input. Reverse steering is
        # compensated for PILOT_STEER_TYPE=0; no RC calibration is read/applied.
        roll = -steering if throttle < 0 else steering
        self._send_raw(throttle, roll)

    def _send_raw(self, throttle, steering):
        throttle_input = round(max(-1, min(1, throttle))*1000)
        steering_input = round(max(-1, min(1, steering))*1000)
        c = self.vehicle
        with c._mav_send_lock:
            if c.emergency_stopped and (throttle_input or steering_input):
                raise ValueError("Kill switch is engaged")
            if not c.running and (throttle_input or steering_input):
                raise ValueError("Ground station is shutting down")
            # ArduRover consumes MANUAL_CONTROL.y (steering) and .z (throttle).
            c.transport.send("manual_control", c.master.target_system,
                             0, steering_input, throttle_input, 0, 0)
        c.last_manual_send = dict(time=time.monotonic(), source="SDK", sent=True,
                                 error="", throttle=throttle_input, yaw=steering_input,
                                 chan1_raw=None, chan3_raw=None)

    def neutral(self):
        self._send_raw(0, 0)
        self.speed = 0.0


class SingleMotorActuator(LiveActuator):
    def __init__(self, *args):
        super().__init__(*args)
        self.started_at = None
        self.motor = None
        self.armed_seen = False
        self.deadline = 0

    def check_live(self):
        c = self.vehicle
        if (c.autopilot_type != mavutil.mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA
                or c.vehicle_type not in {mavutil.mavlink.MAV_TYPE_GROUND_ROVER,
                                          mavutil.mavlink.MAV_TYPE_SURFACE_BOAT}):
            raise ValueError("Isolated motor tests require an ArduRover vehicle")
        if not c.connected or c._last_vehicle_heartbeat is None or not c.check_vehicle_link():
            raise ValueError("Motor test requires a fresh vehicle heartbeat")
        if c._confirmed_mode != "MANUAL":
            raise ValueError("Motor test requires confirmed MANUAL mode")
        if self.started_at is not None:
            ack = c._motor_test_ack
            if ack and ack[1] >= self.started_at:
                if ack[0] != mavutil.mavlink.MAV_RESULT_ACCEPTED:
                    raise ValueError(f"Vehicle rejected motor test (result {ack[0]})")
            elif time.monotonic() - self.started_at > 2:
                raise ValueError("Vehicle did not acknowledge motor test")
            if c._confirmed_armed:
                self.armed_seen = True
            elif self.armed_seen and time.monotonic() < self.deadline:
                raise ValueError("Motor test was disarmed")

    def start(self, target, duration):
        self.check_live()
        c = self.vehicle
        if c._confirmed_armed:
            raise ValueError("Disarm before starting an isolated motor test")
        if self.started_at is not None:
            raise ValueError("Use a new scope for each isolated motor test")
        left, right = target["left"], target["right"]
        if bool(left) == bool(right):
            raise ValueError("An isolated motor test needs exactly one nonzero thruster")
        # Rover motor-test order is NOT the servo channel number: 3=left, 4=right.
        self.motor = 3 if left else 4
        percent = (left or right) * 100
        if not math.isclose(percent, round(percent), rel_tol=0, abs_tol=1e-9):
            raise ValueError("Motor test percentage must be a whole number")
        if not 0 < duration <= 30:
            raise ValueError("Motor test duration must be positive and at most 30 seconds")
        self._command(round(percent), duration)

    def _command(self, percent, duration):
        c = self.vehicle
        with c._mav_send_lock:
            if duration and (c.emergency_stopped or not c.running):
                raise ValueError("Motor test blocked by kill switch or shutdown")
            if duration:
                self.started_at = time.monotonic()
                self.deadline = self.started_at + duration
            c.transport.send("command_long", c.master.target_system,
                             c.autopilot_component or 1,
                             mavutil.mavlink.MAV_CMD_DO_MOTOR_TEST, 0,
                             self.motor, 0, percent, duration, 0, 0, 0)

    def apply(self, target, dt):
        # The firmware owns the finite test. Never refresh it or send mixed axes.
        if not target["left"] and not target["right"]:
            if self.started_at is not None:
                ack = self.vehicle._motor_test_ack
                if not ack or ack[1] < self.started_at:
                    raise ValueError("Vehicle did not acknowledge motor test")
            self.neutral()
        else:
            self.check_live()

    def neutral(self):
        if self.started_at is not None:
            # A zero timeout stops Rover's motor-test mode (which also disarms).
            # Clear only after a successful write so a failed send can be retried.
            # After natural expiry, another DO_MOTOR_TEST could start a NEW
            # test and briefly rearm. Let the onboard timeout finish instead.
            if time.monotonic() < self.deadline:
                self._command(0, 0)
            self.started_at = None
        super().neutral()
