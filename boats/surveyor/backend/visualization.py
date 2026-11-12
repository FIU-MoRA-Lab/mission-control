"""Surveyor fields and durable event/geo/camera streams in the common workspace."""
import json
import math
from pathlib import Path
import threading
import time

import numpy as np
import rerun as rr
from mcap.writer import Writer

from backend.paths import partial_path, publish_file
from boats.heron.visualization.blueprint import blueprint
from boats.heron.visualization.viewer_stream import ViewerStream


PRESETS = {
    "fields": ("Individual fields", []),
    "controls": ("Surveyor controls", [
        ("Thrust · %", ["/input/joystick/requested_throttle", "/surveyor/commands/sent_thrust_pct", "/surveyor/PSEAD/thrust_pct"]),
        ("Differential thrust · %", ["/input/joystick/requested_difference", "/surveyor/commands/sent_difference_pct", "/surveyor/PSEAD/thrust_difference_pct"]),
    ]),
    "navigation": ("Navigation", [("Position · degrees", ["/surveyor/GPGGA/latitude_deg", "/surveyor/GPGGA/longitude_deg", "/surveyor/GNGGA/latitude_deg", "/surveyor/GNGGA/longitude_deg"])]),
    "attitude": ("Attitude", [("Attitude · degrees", [f"/surveyor/PSEAA/{name}" for name in ("pitch_deg", "roll_deg", "heading_magnetic_deg")])]),
    "sensors": ("Sensors", []),
    "states": ("Vehicle & mission state", []),
    "activity": ("Activity", []),
}
UNITS = {"thrust_pct": "%", "thrust_difference_pct": "%", "requested_throttle":"%", "requested_difference":"%", "latitude_deg": "°", "longitude_deg": "°"}


def descriptor(path, value, group):
    name = path.rsplit("/", 1)[-1]
    dtype = "bool" if isinstance(value, bool) else "number" if isinstance(value, (int, float)) else "text"
    unit = UNITS.get(name, "%" if name.endswith("_pct") else "°/s" if name.endswith("_deg_s") else "°" if name.endswith("_deg") else "°C" if name.endswith("_c") else "g" if name.endswith("_g") else "m" if name.endswith("_m") else "")
    return dict(id=path, path=path, label=name.replace("_", " "), unit=unit, group=group,
                category="01 · Surveyor telemetry" if path.startswith("/surveyor/") else "02 · Sensors",
                source=path, kind="telemetry", data_type=dtype, available=True,
                default=name in {"thrust_pct", "thrust_difference_pct", "heading_magnetic_deg"}, tags=["surveyor", group], description="Surveyor reported value; ground-station acquisition time.")


def chart_presets(catalog):
    available = {field["id"] for field in catalog}
    defaults = [field["id"] for field in catalog if field.get("default")]
    result = []
    for key, (label, groups) in PRESETS.items():
        paths = {path for _, members in groups for path in members}
        selected = sorted(paths & available) if groups else [field["id"] for field in catalog if
            (key == "sensors" and field["id"].startswith("/sensors/")) or
            (key in {"states", "activity"} and field.get("data_type") in {"bool", "state", "text"})]
        if key == "fields": selected = defaults
        result.append(dict(id=key, label=label, visible_fields=selected))
    return result


class SurveyorVisualization:
    def __init__(self, recorder, tiles, url):
        self.recorder, self.tiles, self.url = recorder, tiles, url
        self.basemap = tiles.metadata()
        self.lock = threading.RLock()
        self.stream = ViewerStream(Path(recorder.output_path).with_suffix(".rrd"), url)
        self.mcap_path = Path(recorder.output_path).with_suffix(".mcap")
        self.mcap_file = partial_path(self.mcap_path).open("xb")
        self.writer = Writer(self.mcap_file)
        self.writer.start(profile="surveyor", library="mission-control")
        self.schema = self.writer.register_schema(name="surveyor.event.v1", encoding="jsonschema", data=b'{"type":"object"}')
        self.channels = {}
        from .searobotics.telemetry import ATTITUDE_FIELDS
        self.fields = {path: descriptor(path, value, kind) | {"available": False}
                       for kind, names in {"PSEAA": ATTITUDE_FIELDS,
                                           "PSEAD": ("control_mode", "command_heading_magnetic_deg", "thrust_pct", "thrust_difference_pct"),
                                           "GPGGA": ("latitude_deg", "longitude_deg", "gps_fix_quality"),
                                           "GNGGA": ("latitude_deg", "longitude_deg", "gps_fix_quality")}.items()
                       for name in names for path, value in [(f"/surveyor/{kind}/{name}", "" if name == "control_mode" else 0)]}
        for path in ("/input/joystick/requested_throttle", "/input/joystick/requested_difference", "/surveyor/commands/sent_thrust_pct", "/surveyor/commands/sent_difference_pct"):
            self.fields[path]=descriptor(path,0,"Controls") | {"available":False}
        self.started_ns = time.time_ns()
        self.last_gps = None
        self.last_gps_ns = None
        self.last_route = None
        self.track = []
        self.block = 0
        self.closed = False
        self._catalog_cache = tuple(dict(field) for field in self.fields.values())
        self._catalog_changed = False
        self._last_values = {}
        # A source-derived catalog is populated by actual received events.
        catalog=list(self.fields.values())
        self.stream.send_blueprint(blueprint(catalog=catalog, visible_fields=chart_presets(catalog)[1]["visible_fields"], preset="controls", presets=PRESETS))
        from boats.heron.backend.camera import placeholder
        self.stream.log("camera/image", rr.EncodedImage(contents=placeholder("Waiting for Surveyor camera"), media_type="image/jpeg"), static=True)
        recorder.subscribe(self.event)

    def geometry(self, lake):
        with self.lock:
            for index, feature in enumerate(lake.get("features", [])):
                geometry=feature["geometry"]
                if geometry["type"]=="Polygon":
                    rings=[[[point[1],point[0]] for point in ring] for ring in geometry["coordinates"]]
                    self.stream.log(f"geo/lake/{index}",rr.GeoLineStrings(lat_lon=rings,colors=[80,210,230]),static=True)
                elif geometry["type"]=="Point":
                    lon,lat=geometry["coordinates"][:2]
                    self.stream.log(f"geo/lake/{index}",rr.GeoPoints(lat_lon=[lat,lon],colors=[255,154,96]),static=True)

    def _time(self, stamp):
        self.stream.reset_time()
        self.stream.set_time("mission", duration=np.timedelta64(stamp-self.started_ns, "ns"))
        self.stream.set_time("receive_time", timestamp=np.datetime64(stamp, "ns"))

    def _value(self, path, value, group):
        if value is None or isinstance(value, (dict, list)): return
        if isinstance(value, (int, float)) and not isinstance(value, bool) and not math.isfinite(value): return
        new = descriptor(path, value, group)
        previous = self.fields.get(path)
        if previous is None or previous.get("data_type") != new["data_type"] or not previous.get("available"):
            self.fields[path] = new
            self._catalog_changed = True
        # Constant state/text lanes do not need 20 identical rows each second.
        if isinstance(value, (bool,str)) and path in self._last_values and self._last_values[path] == value: return
        self._last_values[path] = value
        if isinstance(value, bool):
            self.stream.log(path, rr.StateChange(state=["true" if value else "false"]))
        elif isinstance(value, (int, float)):
            self.stream.log(path, rr.Scalars(value))
        else:
            self.stream.log(path, rr.AnyValues(value=str(value)))

    def event(self, event):
        with self.lock:
            if self.closed: return
            topic = "/surveyor/" + event["event"]
            if topic not in self.channels:
                self.channels[topic] = self.writer.register_channel(topic=topic, message_encoding="json", schema_id=self.schema)
            stamp = event["timestamp_ns"]
            self.writer.add_message(channel_id=self.channels[topic], log_time=stamp, publish_time=stamp, data=json.dumps(event, allow_nan=False).encode())
            data = event["data"]
            stamp = data.get("received_ns", data.get("acquired_ns", stamp))
            self._time(stamp)
            if event["event"] == "telemetry":
                kind = data["sentence_type"]
                for name, value in data["values"].items(): self._value(f"/surveyor/{kind}/{name}", value, kind)
                self.stream.log(f"/records/surveyor/{kind}", rr.TextLog(data["raw"]))
                values = data["values"]
                if kind in {"GPGGA", "GNGGA"} and values.get("gps_fix_quality"):
                    self.last_gps = [values["latitude_deg"], values["longitude_deg"]]
                    self.last_gps_ns = stamp
                    self.stream.log("geo/vehicle", rr.GeoPoints(lat_lon=[self.last_gps], colors=[255,45,55], radii=rr.Radius.ui_points(7)))
                    if len(self.track) == 128: self.track = [self.track[-1]]; self.block += 1
                    self.track.append(self.last_gps)
                    if len(self.track) > 1: self.stream.log(f"geo/track/{self.block}", rr.GeoLineStrings(lat_lon=[self.track], colors=[100,190,250]))
                elif kind in {"GPGGA", "GNGGA"}:
                    if self.last_gps is not None: self.stream.log("geo/vehicle",rr.Clear(recursive=True))
                    self.last_gps=None; self.last_gps_ns=None; self.track=[]; self.block+=1
            elif event["event"] == "sensor_sample":
                name = data["sensor"]
                sample = data["data"]
                for key, value in sample.items(): self._value(f"/sensors/{name}/{key}", value, name)
                if name=="lidar":
                    distances=[value for value in sample.get("distances_m",[]) if value is not None]
                    for key,value in (("min_distance_m",min(distances) if distances else None),("max_distance_m",max(distances) if distances else None)):
                        self._value(f"/sensors/{name}/{key}",value,name)
                for index, item in enumerate(sample.get("readings", [])):
                    path = f"/sensors/{name}/{item['code']}_{index}"
                    self._value(path, item.get("value"), name)
                    if path in self.fields:
                        metadata=dict(label=item.get("name", str(item["code"])), unit=item.get("unit") or "")
                        if any(self.fields[path].get(key)!=value for key,value in metadata.items()):
                            self.fields[path].update(metadata); self._catalog_changed=True
                        if self.last_gps and self.last_gps_ns is not None and 0<=stamp-self.last_gps_ns<3_000_000_000:
                            map_path=f"/geo/readings/{name}/{item['code']}_{index}"
                            self.stream.log(map_path,rr.GeoPoints(lat_lon=[self.last_gps],colors=[100,220,160]))
                            if self.fields[path].get("map_path") != map_path:
                                self.fields[path]["map_path"]=map_path; self._catalog_changed=True
                if self.last_gps and self.last_gps_ns is not None and 0 <= stamp-self.last_gps_ns < 3_000_000_000:
                    for key, value in sample.items():
                        if isinstance(value, (int,float)) and not isinstance(value,bool) and math.isfinite(value):
                            path=f"/geo/readings/{name}/{key}"
                            self.stream.log(path, rr.GeoPoints(lat_lon=[self.last_gps], colors=[100,220,160]))
                            field=self.fields[f"/sensors/{name}/{key}"]
                            if field.get("map_path") != path: field["map_path"]=path; self._catalog_changed=True
            elif event["event"] == "joystick":
                for name,value in data.items(): self._value(f"/input/joystick/{name}",value,"Joystick")
            elif event["event"] in {"command_requested","command_transmitted","command_failed"}:
                # Full command IDs/timestamps remain in JSONL/MCAP. Plot native
                # percentages instead of producing hundreds of timestamp/ID rows.
                body=data.get("body", "")
                parts=body.split(",")
                stage="sent" if event["event"]=="command_transmitted" else "requested"
                if len(parts)>=5 and parts[:2]==["PSEAC","T"]:
                    self._value(f"/surveyor/commands/{stage}_thrust_pct",int(parts[3]),"Commands")
                    self._value(f"/surveyor/commands/{stage}_difference_pct",int(parts[4]),"Commands")
                self._value(f"/surveyor/commands/{stage}_body",body,"Commands")
            elif event["event"] == "sensor_camera_frame":
                path = (Path(self.recorder.output_path).parent / data["path"]).resolve()
                if path.is_relative_to(Path(self.recorder.output_path).parent.resolve()) and path.is_file() and path.stat().st_size <= 2_000_000:
                    self.camera(path.read_bytes(), data.get("acquired_ns", stamp))
            elif event["event"] != "api_command":
                self.stream.log("events/messages", rr.TextLog(f"{event['event']}: {json.dumps(data, ensure_ascii=False)}"))
            if self._catalog_changed:
                self._catalog_cache=tuple(dict(field) for field in self.fields.values())
                self._catalog_changed=False

    def snapshot(self, state, route):
        with self.lock:
            self._time(time.time_ns())
            if not state.get("gps_ready") and self.last_gps is not None:
                self.stream.log("geo/vehicle", rr.Clear(recursive=True))
                if self.last_gps is not None:
                    self.last_gps = None; self.last_gps_ns=None; self.track = []; self.block += 1
            if route == self.last_route: return
            self.last_route = [dict(point) for point in route]
            self.stream.log("geo/route", rr.Clear(recursive=True))
            if route:
                points = [[point["lat"], point["lon"]] for point in route]
                self.stream.log("geo/route/waypoints", rr.GeoPoints(lat_lon=points, colors=[255,215,65]))
                if len(points)>1: self.stream.log("geo/route/path", rr.GeoLineStrings(lat_lon=[points], colors=[255,215,65]))

    def camera(self, jpeg, stamp):
        with self.lock:
            self._time(stamp)
            self.stream.log("camera/image", rr.EncodedImage(contents=jpeg, media_type="image/jpeg"))

    def catalog(self):
        # Immutable snapshots are published by the recorder thread. HTTP/control
        # must never wait for a Rerun send, disk flush or replay-layout update.
        return [dict(field) for field in self._catalog_cache]

    def configure(self, catalog, fields, preset="fields", info=None):
        if preset not in PRESETS or not isinstance(fields, list) or not set(fields) <= {field["id"] for field in catalog}:
            raise ValueError("Choose Surveyor plot fields and a supported preset")
        layout = blueprint(catalog=catalog, visible_fields=fields, preset=preset, presets=PRESETS)
        with self.lock:
            if info:
                stream = rr.RecordingStream(info["application_id"], recording_id=info["recording_id"])
                try:
                    stream.connect_grpc(self.url); stream.send_blueprint(layout); stream.flush(timeout_sec=5)
                finally: stream.disconnect()
            else: self.stream.send_blueprint(layout)

    def close(self):
        with self.lock:
            if self.closed: return
            self.closed = True
            try:
                self.stream.log("surveyor/catalog",rr.AnyValues(catalog_json=json.dumps(list(self.fields.values()))),static=True)
                self.writer.finish(); self.mcap_file.close()
                if not self.recorder.error: publish_file(partial_path(self.mcap_path), self.mcap_path)
            finally: self.stream.disconnect()


def open_rrd(filename, *, destination, url=None):
    """Replay original chunks/timelines with Surveyor's own catalog and layout."""
    from rerun.chunk import RrdReader
    import pyarrow as pa
    reader=RrdReader(filename)
    stores=reader.recordings()
    if not stores: raise ValueError("The RRD contains no data recording")
    stream=rr.RecordingStream("mission-control-surveyor-replay")
    destination=Path(destination)
    destination.parent.mkdir(parents=True,exist_ok=True)
    sinks=[rr.FileSink(str(destination),write_footer=True)]
    if url: sinks.append(rr.GrpcSink(url))
    stream.set_sinks(*sinks)
    catalog={}; rows=0; pending=[]; metadata_catalog=None
    try:
        for chunk in reader.stream(store=stores[0]):
            rows+=chunk.num_rows
            path=chunk.entity_path
            if path=="/surveyor/catalog":
                batch=chunk.to_record_batch()
                for index,field in enumerate(batch.schema):
                    if (field.metadata or {}).get(b"rerun:component")==b"catalog_json":
                        for values in batch.column(index).to_pylist():
                            if values: metadata_catalog=json.loads(values[-1])
            if path.startswith(("/surveyor/","/sensors/","/input/")):
                schema=chunk.to_record_batch().schema
                dtype=None
                for field in schema:
                    meta=field.metadata or {}
                    if meta.get(b"rerun:component_type")==b"rerun.components.Scalar": dtype="number"
                    elif meta.get(b"rerun:archetype")==b"rerun.archetypes.StateChange": dtype="state"
                    elif meta.get(b"rerun:component")==b"value" and pa.types.is_list(field.type) and pa.types.is_string(field.type.value_type): dtype="text"
                if dtype:
                    value=0 if dtype=="number" else ""
                    catalog[path]=descriptor(path,value,"Recorded Surveyor fields") | {"data_type":dtype}
            pending.append(chunk)
            if len(pending)>=128: stream.send_chunks(pending); pending=[]
        if pending: stream.send_chunks(pending)
        if metadata_catalog:
            for field in metadata_catalog:
                if field.get("path") in catalog: catalog[field["path"]].update(field)
        fields=list(catalog.values())
        selected=[field["id"] for field in fields if field["default"]]
        stream.send_blueprint(blueprint(catalog=fields,visible_fields=selected,presets=PRESETS))
        stream.flush(timeout_sec=60)
        return dict(filename=Path(filename).name,format="rrd",messageCount=rows,streams=len(fields),
                    application_id=stream.get_application_id(),recording_id=stream.get_recording_id(),
                    field_catalog=fields,chart_presets=chart_presets(fields),visible_fields=selected,rerun_path=str(destination))
    finally: stream.disconnect()
