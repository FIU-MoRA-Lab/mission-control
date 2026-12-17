"""Surveyor commands/data behind the common map, control and recording workspace."""
from dataclasses import replace
import json
from pathlib import Path
import queue
import threading
import time
import uuid

from backend.bridge.validation import coordinates, file_path, number
from boats.bluerobotics.backend.input.joystick import JoystickReader
from boats.bluerobotics.backend.mapping.lake import LakeSafetyGeometry
from ..control_timing import DEFAULT_CONTROL_PERIOD_S
from ..navigation import navigation_state
from ..controller.missions import Route, Waypoint
from ..sensor_service import SensorService
from ..visualization import SurveyorVisualization, chart_presets, descriptor
from .runtime import SurveyorBackend


MANUAL_CONTROL_PERIOD = DEFAULT_CONTROL_PERIOD_S


class SurveyorWorkspace(SurveyorBackend):
    def __init__(self, controller, sensors, tiles, url, *, inputs=True):
        super().__init__(controller, sensors=sensors)
        self.tiles = tiles
        self.geometry = LakeSafetyGeometry()
        self.controller.mission_geometry = self.geometry
        self.visualization = self.recording
        self.visualization.tiles = tiles
        self.visualization.url = url
        self.visualization.basemap = tiles.metadata()
        if url:
            self.visualization.stream.attach(url)
        self.visualization.geometry(self.geometry.lake_geojson())
        self.basemap = self.visualization.basemap
        self._waypoints = []
        self._recovery = None
        self._throttle = 20
        self._ui_id = None
        self._thruster_resume = None
        self._last_ui = 0.0
        self._manual_active = False
        self._auto_start = None
        self._sample = (0, 0, "NO JOYSTICK")
        self._sample_at = 0.0
        self._input_lock = threading.Lock()
        self._queue = queue.Queue(maxsize=1)
        self.gamepad = JoystickReader(self._queue, self._joystick_sample) if inputs else None
        self._stop_ui = threading.Event()
        self._thread_ui = threading.Thread(target=self._loop, name="surveyor-workspace", daemon=True)
        self._thread_visual = threading.Thread(target=self._visual_loop, name="surveyor-visualization", daemon=True)
        self._lake = self.geometry.lake_geojson()
        self._workspace_error = None
        self._catalogs = {}
        self._replay_lock = threading.Lock()
        self._replay = None
        self._last_input_record = 0.0

    def _joystick_sample(self, throttle, yaw, source, positions=None, raw_axes=None, timestamp_ns=None):
        with self._input_lock:
            self._sample = (throttle, yaw, source, positions or {})
            self._sample_at = time.monotonic() if source.startswith("GAMEPAD") else 0

    def joystick_state(self):
        with self._input_lock:
            sample = self._sample
            return dict(sample[3] if len(sample)>3 else {}, connected=time.monotonic()-self._sample_at < .4,
                        error=self.gamepad.error if self.gamepad else "Joystick disabled",
                        calibration=self.gamepad.calibration.snapshot() if self.gamepad else {})

    def start(self):
        super().start(defer_files=True)
        if self.gamepad: self.gamepad.start()
        self._thread_ui.start()
        self._thread_visual.start()
        return self

    def _release_ui(self):
        self._manual_active = False
        self._auto_start = None
        identifier, self._ui_id = self._ui_id, None
        if identifier is not None:
            super().command("release", {"id":identifier})

    def _ui_command(self, action, data=None, *, touch_ui=True):
        if self._ui_id is None:
            self._ui_id = super().command("acquire", {"label":"Native Surveyor UI"})["id"]
        if touch_ui: self._last_ui = time.monotonic()
        try:
            return super().command(action, dict(data or {}, id=self._ui_id))
        except Exception:
            self._release_ui()
            raise

    def _loop(self):
        next_tick = time.monotonic() + MANUAL_CONTROL_PERIOD
        while not self._stop_ui.wait(max(0.0, next_tick - time.monotonic())):
            # Account for work done during this tick instead of adding a full
            # sleep after it. If delayed, use the newest sample and skip missed
            # deadlines rather than bursting old commands to the controller.
            next_tick = time.monotonic() + MANUAL_CONTROL_PERIOD
            try:
                with self._lock:
                    if self._ui_id:
                        if time.monotonic()-self._last_ui >= .75:
                            self._release_ui()
                        elif self._manual_active:
                            with self._input_lock: throttle, yaw, source = self._sample[:3]; age=time.monotonic()-self._sample_at
                            if age >= .4 or not source.startswith("GAMEPAD"):
                                self._release_ui()
                            else:
                                # Heron HID axes are normalized to +/-1000.
                                # Convert to percent, then apply the reference
                                # Keep each Surveyor axis within its full percentage range.
                                self._ui_command("thruster", self.joystick_target(throttle,yaw), touch_ui=False)
                        else:
                            # UI polls alone may refresh only the UI's own capability.
                            super().command("renew", {"id":self._ui_id})
                    if self._auto_start:
                        mission = self.missions.snapshot()
                        if mission and mission["id"] == self._auto_start:
                            if mission["status"] == "uploaded":
                                self._ui_command("mission_start", {"mission_id":self._auto_start}, touch_ui=False)
                                self._auto_start = None
                            elif mission["status"] in {"failed", "cancelled"}: self._auto_start = None
                if self.joystick_state()["connected"] and time.monotonic()-self._last_input_record >= .05:
                    with self._input_lock:
                        self.controller._record("joystick", **self._sample[3], active=self._manual_active,
                                                requested_throttle=self._sample[0]/10, requested_difference=self._sample[1]/10)
                    self._last_input_record=time.monotonic()
            except Exception as exc:
                self._workspace_error = str(exc)
                with self._lock:
                    try: self._release_ui()
                    except Exception: pass

    def _visual_loop(self):
        """Viewer/GPU/network work must never delay control or HTTP snapshots."""
        last_camera = None
        while not self._stop_ui.wait(.1):
            try:
                with self._lock:
                    state = navigation_state(super().state())
                    route = list(self._waypoints)
                self.visualization.snapshot(state, route)
                if self.sensors:
                    try:
                        jpeg, metadata = self.sensors.camera_frame()
                        if metadata["sequence"] != last_camera:
                            self.visualization.camera(jpeg, metadata["acquired_ns"])
                            last_camera = metadata["sequence"]
                    except OSError: pass
            except Exception as exc:
                self._workspace_error = str(exc)

    @staticmethod
    def joystick_target(throttle,difference):
        return dict(thrust=int(max(-100,min(100,throttle/10))),
                    thrust_diff=int(max(-100,min(100,difference/10))))

    def state(self, refresh_ui=True):
        with self._lock:
            state = navigation_state(super().state())
            if refresh_ui: self._last_ui = time.monotonic()
            values = state["values"]
            position_messages = [
                message for kind, message in state["messages"].items()
                if kind in {"GPGGA", "GNGGA", "GPGLL", "GNGLL", "VCGLL"}
                and not message.get("stale")
                and ((kind in {"GPGGA", "GNGGA"} and message["values"].get("gps_fix_quality"))
                     or (kind in {"GPGLL", "GNGLL", "VCGLL"} and message["values"].get("gps_status") == "A"))
                and all(isinstance(message["values"].get(key), (int, float))
                        for key in ("latitude_deg", "longitude_deg"))
            ]
            position = max(position_messages, key=lambda message: message["received_ns"], default=None)
            position_values = position["values"] if position else {}
            attitude = state["messages"].get("PSEAA", {})
            battery = state["messages"].get("PSEAB", {})
            battery_values = battery.get("values", {}) if not battery.get("stale", True) else {}
            remaining = battery_values.get("charge_remaining")
            used = battery_values.get("charge_used")
            # Both charge counters use the same unit, so the ratio needs no
            # capacity constant or conversion of the raw NMEA values.
            battery_pct = (100 * remaining / (remaining + used)
                           if remaining is not None and used is not None
                           and remaining >= 0 and used >= 0 and remaining + used > 0 else None)
            vtg = next((message for kind, message in state["messages"].items()
                        if kind in {"GPVTG", "GNVTG"} and not message.get("stale")), {})
            mission = state.get("mission") or {}
            active_route = (mission.get("route") if mission.get("status") in
                            {"uploading", "starting", "running"} else None)
            status = (self._workspace_error or state["recording_error"] or state["error"] or
                      ("Surveyor connected" if state["connected"] else "Waiting for Surveyor · reconnecting"))
            catalog = self.visualization.catalog()
            joystick = self.joystick_state()
            camera = dict(state["sensors"].get("camera", {}), source=self.sensors.endpoints.camera_url if self.sensors else "")
            speed_kmh = values.get("speed_over_ground_kmh")
            speed_knots = values.get("speed_over_ground_knots")
            speed_mps = (speed_kmh / 3.6 if speed_kmh is not None else
                         speed_knots * 0.514444 if speed_knots is not None else None)
            if not state["gps_ready"] or vtg.get("values", {}).get("gps_mode") == "N":
                speed_mps = None
            public = dict(state, mode=values.get("control_mode") if state["status_fresh"] else "UNKNOWN", arming_supported=False,
                armed=False, emergency_stopped=state["stop_latched"],
                gps_position_available=position is not None,
                lat=position_values.get("latitude_deg"),
                lon=position_values.get("longitude_deg"),
                fix=position_values.get("gps_fix_quality", 1 if position else None),
                heading=values.get("heading_magnetic_deg") if not attitude.get("stale", True) else None,
                speed=speed_mps, battery_v=None, battery_pct=battery_pct,
                satellites=position_values.get("satellites_in_use"),
                simulating=False, demo=False,
                status=status, status_error=bool(self._workspace_error or state["error"] or state["recording_error"]),
                manual=dict(active=self._manual_active, throttle=self._sample[0] if self._manual_active else 0,
                            yaw=self._sample[1] if self._manual_active else 0, source="GAMEPAD" if self._manual_active else "IDLE"),
                joystick=joystick, camera=camera,
                health=dict(heartbeat_age=state["telemetry_age_s"], receive_errors=state["invalid_messages"], recording_error=state["recording_error"]),
                logs=[status], vehicle_confirmed=dict(mode=values.get("control_mode")),
                # Show mission points while editing is locked, then return to the draft.
                waypoints=(
                           [dict(lat=p["latitude"], lon=p["longitude"])
                            for p in active_route["waypoints"]] if active_route else list(self._waypoints)),
                recovery_point=(dict(lat=active_route["recovery_point"]["latitude"],
                                     lon=active_route["recovery_point"]["longitude"])
                                if active_route else self._recovery),
                mission_throttle_pct=active_route["throttle_pct"] if active_route else self._throttle,
                started=mission.get("status") in {"starting","running"}, starting=mission.get("status")=="starting",
                uploading=mission.get("status")=="uploading", close_available=len(self._waypoints)>2,
                clear_available=bool(self._waypoints), padding_enabled=False,
                lake=self._lake, viewer_attached=True,
                session_directory=str(Path(self.controller.recorder.output_path).parent),
                live_recording=str(self.visualization.stream.path), live_recording_id=self.visualization.stream.disk.get_recording_id(),
                recording_active=str(self.visualization.stream.active_path),
                recording_status="saved" if self.controller.recorder._closed or self.controller.recorder._files_saved else ("recording" if self.controller.recorder.recording else "paused"),
                fleet_archive=dict(enabled=self.controller.recorder.fleet_archive is not None,
                                   error=self.visualization.fleet_error or self.controller.recorder.error or ""),
                field_catalog=catalog, chart_presets=chart_presets(catalog))
            owner=state.get("control")
            execution=None
            if mission.get("status") in {"uploading","uploaded","starting","running"}:
                execution=dict(label="Surveyor route · "+mission["status"],mode="live",
                    elapsed_s=max(0,(time.time_ns()-mission.get("created_ns",time.time_ns()))/1e9),
                    fraction=mission.get("waypoints_reached",0)/max(1,mission.get("waypoint_count",1)))
            public["sdk"]=dict(control=dict(status="active",**owner) if owner and owner["label"]!="Native Surveyor UI" else None,execution=execution)
            return public

    def _editable(self):
        mission = self.missions.snapshot() or {}
        if mission.get("status") in {"uploading", "starting", "running"}:
            raise RuntimeError("Stop the active mission before editing the route")

    def command(self, action, data):
        if action == "recording_control":
            operation=data.get("operation")
            recorder=self.controller.recorder
            if operation=="record":
                if recorder._closed or recorder._files_saved:
                    from ..recording import SurveyorRecorder
                    previous_recorder = recorder
                    previous_visualization = self.visualization
                    recorder=SurveyorRecorder(fleet_config=recorder.fleet_config_path,
                        fleet_agent=recorder.fleet_archive.agent if recorder.fleet_archive else None,
                        fleet_destinations=recorder.fleet_archive.destinations if recorder.fleet_archive else None)
                    recorder.open()
                    visualization=SurveyorVisualization(recorder,self.tiles,self.visualization.url)
                    visualization.geometry(self.geometry.lake_geojson())
                    self.controller.recorder=recorder
                    if self.sensors: self.sensors.recorder=recorder
                    self.recording=self.visualization=visualization
                    previous_recorder.close()
                    previous_visualization.close()
                recorder.set_recording(True)
            elif operation=="pause": recorder.set_recording(False)
            elif operation=="save":
                recorder.set_recording(False)
                if recorder.fleet_archive:
                    recorder.save_files()
                    self.visualization.save_files()
                else:
                    self.visualization.close()
                    recorder.close()
            else: raise ValueError("Choose record, pause, or save")
            return {"recording_status":"saved" if recorder._closed or recorder._files_saved else ("recording" if recorder.recording else "paused")}
        if action == "ui_power":
            with self._lock:
                self._workspace_error = None
                if data.get("device") == "thrusters" and data.get("enabled") is False:
                    state = self.controller.snapshot()
                    self._thruster_resume = (self._supported_thruster_resume(state.get("values", {}))
                                             if state.get("status_fresh") else None)
                    # Global disable is available even when another client owns control.
                    self._manual_active = False
                    self._auto_start = None
                    self._ui_id = None
                    return super().command("power", data)
                if data.get("device") == "thrusters" and data.get("enabled") is True:
                    result = self._ui_command("power", data)
                    resume = self._thruster_resume
                    self._thruster_resume = None
                    if resume is not None:
                        self._restore_thruster_mode(resume)
                    return result
                return self._ui_command("power", data)
        if action == "manual_active":
            if data.get("active") is not False: raise ValueError("Enable joystick explicitly")
            with self._lock: self._release_ui()
            return {"ok":True}
        if action in {"ui_mode", "ui_thruster", "ui_heading", "ui_speed", "manual", "calibrate_joystick", "start"}:
            with self._lock:
                self._workspace_error = None
                if action == "calibrate_joystick":
                    self._release_ui()
                    if not self.gamepad: raise ValueError("Joystick is unavailable")
                    self.gamepad.calibration.request(); return {"ok":True}
                if action == "manual":
                    if not self.joystick_state()["connected"]: raise ValueError("Connect a joystick first")
                    with self._input_lock:
                        # Calibrated command values can retain a small offset
                        # even when the physical stick is inside its neutral
                        # deadzone. Use the raw normalized positions for the
                        # arming check when available; otherwise retain the
                        # command-axis check for test/legacy input providers.
                        positions = self._sample[3] if len(self._sample) > 3 else {}
                        if "left_y" in positions and "right_x" in positions:
                            off_center = any(abs(positions[axis]) > 0.12 for axis in ("left_y", "right_x"))
                        else:
                            off_center = any(abs(axis) > 80 for axis in self._sample[:2])
                        if off_center: raise ValueError("Center the joystick before enabling")
                    result = self._ui_command("thruster", {"thrust":0,"thrust_diff":0})
                    self._manual_active=True; return result
                self._manual_active=False
                if action == "start":
                    self._editable()
                    if self._recovery is None: raise ValueError("Set the mission recovery point first")
                    route = Route(tuple(Waypoint(p["lat"],p["lon"]) for p in self._waypoints), Waypoint(self._recovery["lat"],self._recovery["lon"]), self._throttle)
                    result = self._ui_command("route_upload", route.to_dict())
                    self._auto_start = result["mission"]["id"]
                    return result
                if action == "ui_mode":
                    mode = data.get("mode")
                    if mode == "standby":
                        self._release_ui(); return {"ok":True,"command":self.controller.set_standby_mode()}
                    if mode not in {"station_keep","waypoint","hypack","erp","compass_cal"}: raise ValueError("Unsupported Surveyor mode")
                    return self._ui_command(mode)
                return self._ui_command({"ui_thruster":"thruster", "ui_heading":"heading", "ui_speed":"speed"}[action], data)
        if action in {"route_get","route_set","add_waypoint","move_waypoint","remove_waypoint","clear","close_loop","mission_throttle","recovery_point","load","save","export_lake"}:
            with self._lock:
                if action == "route_get":
                    return {"waypoints": list(self._waypoints)}
                self._editable()
                if action == "route_set":
                    points = data.get("waypoints")
                    if not isinstance(points, list) or not 1 <= len(points) <= 256:
                        raise ValueError("Choose 1–256 points")
                    self._waypoints = [dict(lat=p.lat, lon=p.lon) for p in map(Waypoint.from_dict, points)]
                    return {"waypoints": list(self._waypoints)}
                elif action in {"add_waypoint","move_waypoint","recovery_point"}:
                    lat,lon=coordinates(data); point=dict(lat=lat,lon=lon)
                    if action=="add_waypoint":
                        if len(self._waypoints)>=256: raise ValueError("Maximum 256 waypoints")
                        self._waypoints.append(point)
                    elif action=="recovery_point": self._recovery=point
                    else: self._waypoints[self._index(data)]=point
                elif action=="remove_waypoint": self._waypoints.pop(self._index(data))
                elif action=="clear": self._waypoints.clear()
                elif action=="close_loop":
                    if len(self._waypoints)>=256: raise ValueError("Maximum 256 waypoints")
                    if self._waypoints: self._waypoints.append(dict(self._waypoints[0]))
                elif action=="mission_throttle":
                    from ..searobotics.commands import integer
                    self._throttle=integer(data.get("percent"),1,100,"mission thrust")
                elif action=="save": Path(file_path(data)).write_text(json.dumps(dict(boat="surveyor",waypoints=self._waypoints,recovery_point=self._recovery,throttle_pct=self._throttle),indent=2))
                elif action=="load":
                    route=Route.from_file(file_path(data), recovery_point=self._recovery,
                                          throttle_pct=self._throttle, allow_missing_recovery=True)
                    if isinstance(route, Route):
                        points,recovery,throttle=route.waypoints,route.recovery_point,route.throttle_pct
                    else:
                        points,recovery,throttle=route
                    self._waypoints=[dict(lat=p.latitude,lon=p.longitude) for p in points]
                    self._recovery=(dict(lat=recovery.latitude,lon=recovery.longitude)
                                    if recovery else None)
                    self._throttle=throttle
                elif action=="export_lake": Path(file_path(data)).write_text(json.dumps(self.geometry.lake_geojson()))
                return {"ok":True}
        if action=="configure_camera":
            enabled=data.get("enabled")
            if not isinstance(enabled,bool): raise ValueError("Camera enabled must be a boolean")
            old=self.sensors
            endpoints=replace(old.endpoints, camera_url=data.get("source",old.endpoints.camera_url))
            selected=set(old.enabled)
            if enabled: selected.add("camera")
            else: selected.discard("camera")
            old.close()
            self.sensors=SensorService(endpoints,enabled=selected,recorder=self.controller.recorder)
            self.sensors.start()
            return {"ok":True}
        if action in {"load_recording","load_mcap"}: return self._load_recording(file_path(data))
        if action=="recording_catalog":
            info=self._catalog_info(data["application_id"],data["recording_id"],data.get("entities",[]))
            info["entity_count"]=data.get("entity_count")
            self._catalogs[(info["application_id"],info["recording_id"])]=info
            return info
        if action=="configure_plots":
            with self._replay_lock:
                target=(data.get("application_id"),data.get("recording_id"))
                live=("mission-control-live",self.visualization.stream.disk.get_recording_id())
                info=None if target==live or (not any(target) and data.get("source")=="live") else self._catalogs.get(target)
                if info is None and target!=live and data.get("source")!="live": raise ValueError("Choose a loaded recording")
                self.visualization.configure(info["field_catalog"] if info else self.visualization.catalog(), data.get("visible_fields"), data.get("preset","fields"),info)
                return {"ok":True}
        if action in {"stop","reset_stop"}:
            with self._lock:
                self._ui_id=None; self._manual_active=False; self._auto_start=None
                self._thruster_resume=None
                return super().command(action,data)
        return super().command(action,data)

    @staticmethod
    def _supported_thruster_resume(values):
        """Capture only supported direct/closed-loop modes, never autonomous modes."""
        code = values.get("control_mode_code")
        if code == "T":
            return ("thruster", {})
        degrees = values.get("command_heading_magnetic_deg")
        if code == "C":
            thrust = values.get("command_thrust_pct")
            if thrust is not None and degrees is not None and 0 <= thrust <= 100 and 0 <= degrees <= 360:
                return ("heading", {"thrust": int(round(thrust)), "degrees": int(round(degrees))})
        if code == "G":
            speed = values.get("command_speed_knots")
            if speed is not None and degrees is not None and 0 <= speed <= 7.5 and 0 <= degrees <= 360:
                return ("speed", {"speed_knots": speed, "degrees": int(round(degrees))})
        return None

    def _restore_thruster_mode(self, resume):
        mode, data = resume
        if mode == "thruster":
            self._ui_command("thruster", {"thrust": 0, "thrust_diff": 0})
        elif mode == "heading":
            self._ui_command("heading", data)
        elif mode == "speed" and self.controller.snapshot().get("gps_ready"):
            self._ui_command("speed", data)

    def _index(self,data):
        index=data.get("index")
        if isinstance(index,bool) or not isinstance(index,int) or not 0<=index<len(self._waypoints): raise ValueError("Choose a route point")
        return index

    @staticmethod
    def _catalog_info(application,recording,entities):
        if not all(isinstance(value,str) and value for value in (application,recording)): raise ValueError("Choose a recording")
        catalog=[]
        for entity in entities:
            path=entity.get("path")
            if not isinstance(path,str) or not path.startswith(("/surveyor/","/sensors/","/input/")): continue
            value=False if entity.get("data_type")=="bool" else "" if entity.get("data_type") in {"text","state"} else 0
            field=descriptor(path,value,"Recorded Surveyor fields")
            if entity.get("data_type")=="state": field["data_type"]="state"
            catalog.append(field)
        return dict(application_id=application,recording_id=recording,field_catalog=catalog,
                    chart_presets=chart_presets(catalog),visible_fields=[f["id"] for f in catalog if f["default"]])

    def _load_recording(self,filename):
        with self._replay_lock:
            with self._lock: self._release_ui()
            path=Path(filename)
            if path.suffix.lower()==".rrd":
                from ..visualization import open_rrd
                destination=Path(self.controller.recorder.output_path).parent/"replay"/uuid.uuid4().hex/"recording.rrd"
                info=open_rrd(path,url=self.visualization.url,destination=destination)
            elif path.suffix.lower() in {".jsonl",".mcap"}:
                from ..recording import SurveyorRecorder
                output=Path(self.controller.recorder.output_path).parent/"replay"/uuid.uuid4().hex/"events.jsonl"
                replay_recorder=SurveyorRecorder(output)
                adapter=SurveyorVisualization(replay_recorder,self.tiles,self.visualization.url)
                # Replay conversion explicitly produces a durable derived RRD.
                adapter.stream.recording_enabled=lambda: True
                adapter.start_recording()
                adapter.geometry(self.geometry.lake_geojson())
                adapter.recorder.output_path=path # Resolve sampled JPEGs beside the source log.
                count=0
                try:
                    if path.suffix.lower()==".mcap":
                        from mcap.reader import make_reader
                        with path.open("rb") as source:
                            for _,_,message in make_reader(source).iter_messages():
                                event=json.loads(message.data)
                                if event.get("boat")!="surveyor": raise ValueError("Choose a Surveyor recording")
                                if count==0: adapter.started_ns=event["timestamp_ns"]
                                adapter.event(event); count+=1
                    else:
                        with path.open() as source:
                            for line in source:
                                event=json.loads(line)
                                if event.get("boat")!="surveyor": raise ValueError("Choose a Surveyor recording")
                                if count==0: adapter.started_ns=event["timestamp_ns"]
                                adapter.event(event); count+=1
                    catalog=adapter.catalog()
                    adapter.configure(catalog,[f["id"] for f in catalog if f["default"]])
                    info=dict(application_id="mission-control-live",recording_id=adapter.stream.disk.get_recording_id(),
                              field_catalog=catalog,chart_presets=chart_presets(catalog),visible_fields=[f["id"] for f in catalog if f["default"]],
                              filename=path.name,format=path.suffix[1:],messageCount=count,streams=len(adapter.channels),rerun_path=str(adapter.stream.path))
                    adapter.stream.flush(timeout_sec=30)
                finally: adapter.close()
            else: raise ValueError("Choose a Surveyor MCAP, JSONL, or RRD recording")
            self._catalogs[(info["application_id"],info["recording_id"])]=info
            self._replay=info
            return info

    def close(self):
        self._stop_ui.set()
        if self.gamepad:
            self.gamepad.running=False
            if self.gamepad.is_alive(): self.gamepad.join(timeout=2)
        if self._thread_ui.is_alive(): self._thread_ui.join(timeout=3)
        if self._thread_visual.is_alive(): self._thread_visual.join(timeout=3)
        try: super().close()
        finally:
            try: self.visualization.close()
            finally: self.tiles.close()
