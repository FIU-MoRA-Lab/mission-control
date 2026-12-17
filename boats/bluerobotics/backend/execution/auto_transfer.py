"""Verified AUTO waypoint transfers. Upload work stays outside the command loop."""
from dataclasses import asdict
import math
import threading
import time
from .maneuvers import heading_error, heading_steering
from boats.bluerobotics.backend.mapping.constraints import xy, waypoint


class AutoTransfer:
    def __init__(self, service, destination, speed, arrival, heading):
        self.service,self.destination = service,destination
        self.speed,self.arrival,self.heading = speed,arrival,heading
        self.phase = "uploading" if service.adapter.mode == "live" else "travel"
        self.error = None
        self.cancelled = threading.Event()
    def start(self):
        if self.phase == "uploading":
            self.worker = threading.Thread(target=self._upload,name="sdk-auto-upload",daemon=True)
            self.service.auto_workers.append(self.worker)
            self.worker.start()

    def _valid(self):
        return not self.cancelled.is_set() and self.service.navigator is self and self.service.owner is not None

    def _upload(self):
        s,c = self.service,self.service.vehicle
        saved_points,saved_speed = None,None
        try:
            with s.command_lock:
                if not self._valid(): return
                saved_points, saved_speed = c.prepare_transfer_mission(asdict(self.destination), self.speed)
                c.is_uploading_mission = True
            if not c.upload_mission(): raise ValueError("AUTO transfer mission upload failed")
            with s.command_lock:
                if not self._valid(): return
                if not c.connected or not c.confirmed_armed: raise ValueError("Vehicle lost link or disarmed before AUTO transfer")
                s.adapter.neutral()
                c.select_mission_item(1)
                self.phase = "requesting_auto"
                if not c.set_mode("AUTO"): raise ValueError("AUTO mode request failed")
                self.phase = "confirming_auto"
                self.mode_deadline = time.monotonic()+8
        except Exception as exc:
            self.error = str(exc)
        finally:
            with s.command_lock:
                if saved_points is not None:
                    c.restore_mission(saved_points, saved_speed)
                c.is_uploading_mission = False
                c.mission_uploaded = False  # The autopilot now holds the transfer mission.

    def step(self, dt):
        s,a = self.service,self.service.adapter
        if self.error: raise ValueError(self.error)
        position,heading,speed = a.state()
        distance = math.hypot(*xy(self.destination,position))
        if self.phase == "uploading": return False
        if self.phase == "confirming_auto":
            if s.vehicle.confirmed_mode == "AUTO": self.phase = "travel"
            elif time.monotonic() >= self.mode_deadline: raise ValueError("Vehicle did not confirm AUTO mode")
            return False
        if self.phase == "travel":
            if a.mode == "live" and s.vehicle.confirmed_mode != "AUTO": raise ValueError("AUTO transfer interrupted by mode change")
            if distance > self.arrival:
                if a.mode == "simulation":
                    dx,dy = xy(self.destination,position)
                    step = min(distance,self.speed*dt)
                    a.position = waypoint((dx/distance*step,dy/distance*step),position)
                    a.heading = math.degrees(math.atan2(dx,dy))%360
                    a.speed = self.speed
                return False
            if a.mode == "live":
                if not s.vehicle.set_mode("MANUAL"): raise ValueError("Could not restore MANUAL after AUTO transfer")
                self.phase = "confirming_manual"
                self.mode_deadline = time.monotonic()+8
                return False
            self.phase = "align"
        if self.phase == "confirming_manual":
            if s.vehicle.confirmed_mode == "MANUAL": self.phase = "align"
            elif time.monotonic() >= self.mode_deadline: raise ValueError("Vehicle did not confirm MANUAL after AUTO transfer")
            return False
        if self.phase == "align":
            if self.heading is not None:
                error = heading_error(self.heading, a.state()[1])
                if abs(error)>3:
                    turn = heading_steering(error)
                    a.apply({"kind":"thrusters","left":turn,"right":-turn},dt)
                    s.owner.update(left=turn,right=-turn,throttle=0.0,requested_throttle=0.0,steering=turn)
                    return False
            a.neutral()
            return True
        return False

    def cancel(self):
        self.cancelled.set()
        if self.service.adapter.mode == "live" and self.phase in {"requesting_auto", "confirming_auto", "travel", "confirming_manual"}:
            self.phase = "stopping"
            self.stop_started = time.monotonic()
            self.next_stop_send = 0.0
            self.stop_escalated = False
            self.neutral_sent = False
            return True
        return False

    def poll_stop(self, now):
        """Stopping outlives ownership; only fresh vehicle telemetry completes it."""
        c = self.service.vehicle
        heartbeat = c.last_heartbeat_at
        if now >= self.next_stop_send:
            self.next_stop_send = now + 0.25
            try:
                c.set_mode("MANUAL")
                self.service.adapter.neutral()
                self.neutral_sent = True
            except Exception as exc:
                self.neutral_sent = False
                self.error = f"Stop transmission failed: {exc}"
        if (self.neutral_sent and heartbeat is not None and heartbeat >= self.stop_started
                and c.check_vehicle_link(now)
                and (c.confirmed_mode == "MANUAL" or not c.confirmed_armed)):
            return True
        if now - self.stop_started >= 8 and not self.stop_escalated:
            self.stop_escalated = True
            c.emergency_stop()
            c.set_status_msg("[SAFETY] AUTO stop unconfirmed; kill switch latched, still retrying", error=True)
        return False
