"""Application dispatch for the existing SDK wire operations.

Basic vehicle actions, parameter reads and route editing are composed here;
the execution engine owns only timed controls, navigation and scoped recordings.
"""
from dataclasses import asdict
import json
from uuid import uuid4
from boats.bluerobotics.paths import data_directory
from boats.bluerobotics.backend.models import Waypoint
from boats.bluerobotics.backend.execution.path_command import PathCommand
from boats.bluerobotics.backend.vehicle.actuation import LiveActuator
from boats.bluerobotics.backend.execution.run_store import save_json


class CommandRouter:
    def __init__(self, *, execution, vehicle, missions, ownership, execution_mode):
        self.execution = execution
        self.vehicle = vehicle
        self.missions = missions
        self.ownership = ownership
        self.execution_mode = execution_mode
        self._route_file = None
        self._routes = None

    def routes(self):
        if self._routes is None:
            self._route_file = data_directory()/"routes.json"
            self._routes = json.loads(self._route_file.read_text()) if self._route_file.exists() else {}
        return self._routes

    def command(self, operation, data):
        if operation == "vehicle_action":
            action = data.get("command")
            if action not in {"set_manual", "arm", "disarm"}:
                raise ValueError("Choose set_manual, arm or disarm")
            if self.execution_mode() == "simulation":
                raise ValueError("Live vehicle actions are unavailable in simulation")
            if self.execution.stopping and action != "disarm":
                raise ValueError("Wait for confirmed AUTO stop before enabling controls")
            c = self.vehicle
            if not c.has_connection or c.last_heartbeat_at is None or not c.check_vehicle_link():
                raise ValueError("Vehicle action requires a fresh vehicle connection")
            if c.emergency_stopped and action != "disarm":
                raise ValueError("Kill switch is engaged; reset it before driving")
            self.execution.takeover("SDK vehicle action: " + action)
            self.ownership.pause(send_neutral=False)
            if action == "arm" and c.confirmed_mode != "MANUAL":
                raise ValueError("Select and confirm MANUAL before arming")
            try:
                LiveActuator(c,Waypoint(0,0),0).neutral()
            except Exception as exc:
                c.emergency_stop()
                raise ValueError(f"Vehicle action aborted: neutral transmission failed: {exc}") from exc
            sent = c.set_mode("MANUAL") if action == "set_manual" else c.set_arm(action == "arm")
            if not sent:
                raise ValueError("Vehicle action could not be sent: " + action)
            return {"sent":True}
        if operation == "acquire": return self.execution.acquire(data)
        if operation == "set": return self.execution.set_target(data)
        if operation == "play": return self.execution.play(data)
        if operation == "pulse": return self.execution.pulse(data)
        if operation in {"move", "turn_to", "go_to"}: return self.execution.movement(operation, data)
        if operation == "control_stop": return self.execution.stop_movement(data)
        if operation == "navigate": return self.execution.navigate(data)
        if operation == "follow": return self.execution.follow(data)
        if operation == "release": return self.execution.release(data.get("id"))
        if operation == "execute": return self.execution.execute(data)
        if operation == "status":
            return self.execution.recording_status(data.get("id"))
        if operation == "runs":
            return {"runs":self.execution.list_runs()}
        if operation == "record_begin": return self.execution.begin_recording(data)
        if operation == "record_end":
            if not self.execution.manifest or data.get("id") != self.execution.manifest["id"]: raise ValueError("Unknown recording")
            return self.execution.end_recording(data.get("status","completed"),data.get("reason","Recording closed"))
        if operation == "validate": return self.execution.area().validate(PathCommand.from_dict(data["plan"]))
        if operation == "area": return {"name":"lake","revision":self.execution.area().revision,"geometry":self.execution.area().geojson}
        if operation == "route_get":
            name = data.get("name")
            if name is None: return {"waypoints":self.missions.waypoints_snapshot()}
            if name not in self.routes(): raise ValueError("Unknown saved route")
            return self.routes()[name]
        if operation == "route_list": return {"names":sorted(self.routes())}
        if operation in {"route_save","route_set"}:
            if self.execution.busy or self.vehicle.quit_is_armed or self.vehicle.mission_started:
                raise ValueError("Route editing requires idle, disarmed state")
            points = data.get("waypoints",self.missions.waypoints_snapshot())
            points = [asdict(Waypoint.from_dict(p)) for p in points]
            if not 1 <= len(points) <= 257: raise ValueError("Choose 1–257 points")
            if operation == "route_save":
                name = data["name"]
                if not isinstance(name,str) or not name.strip() or len(name)>100: raise ValueError("Choose a route name")
                value = dict(name=name,revision=uuid4().hex,waypoints=points)
                self.routes()[name] = value
                save_json(self._route_file,self.routes())
                return value
            c = self.vehicle
            if c.is_uploading_mission or c.is_starting_mission: raise ValueError("Wait for mission upload/start")
            self.missions.replace_waypoints(points)
            return {"waypoints":points}
        raise ValueError("Unknown SDK operation")
