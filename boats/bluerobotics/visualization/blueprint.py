"""Checkbox-driven field visibility, with simultaneous charts and explicit map layers."""
import uuid
import rerun.blueprint as rrb
from backend.mapping.blueprint import map_view, stable
from boats.bluerobotics.visualization.schema import default_fields, field_catalog
from boats.bluerobotics.visualization.presets import PRESETS, canonical_path
import rerun as rr
from boats.bluerobotics.visualization.labels import field_name, field_unit


def blueprint(*, catalog=None, visible_fields=None, preset="fields", presets=None):
    presets = PRESETS if presets is None else presets
    if preset not in presets:
        raise ValueError("Choose a chart preset")
    catalog = field_catalog({}) if catalog is None else catalog
    selected = set(default_fields(catalog) if visible_fields is None else visible_fields)
    enabled = [field for field in catalog if field["id"] in selected]
    map_contents = ["/geo/vehicle/**", "/geo/track/**", "/geo/lake/**", "/geo/route/**"]
    map_contents.extend(f"{field['map_path']}/**" for field in enabled if field.get("map_path"))
    views = []
    grouped = set()
    for title, paths in presets[preset][1]:
        members = [field for field in enabled if canonical_path(field) in paths and field.get("data_type") not in {"bool", "state"}]
        if not members:
            continue
        grouped.update(field["id"] for field in members)
        overrides = {}
        for field in members:
            label = field_name(field)
            path = canonical_path(field)
            if path.startswith("/diagnostics/controls/"):
                stage, axis = path.rsplit("/", 1)[-1].split("_", 1)
                label = {"requested": "Controller request", "sent": "Sent to boat", "received": "Reported by boat"}.get(stage, stage)
            elif "SERVO_OUTPUT_RAW" in path and field["label"].split(".")[-1] in {"servo1_raw", "servo3_raw"}:
                output = field["label"].split(".")[-1].removeprefix("servo").removesuffix("_raw")
                label = f"Output {output} · command"
            elif field.get("direction"):
                direction = {"sent": "To boat", "received": "From boat"}.get(field["direction"], field["direction"])
                label = f"{direction} · {label}"
            colors = ([100, 190, 250], [255, 180, 70], [100, 220, 160], [210, 130, 250], [255, 100, 120], [240, 220, 100], [140, 220, 240], [230, 150, 200])
            overrides[field["path"]] = rr.SeriesLines(names=label, colors=colors[paths.index(canonical_path(field)) % len(colors)], interpolation_mode="StepAfter")
        views.append(stable(rrb.TimeSeriesView(origin="/", contents=[field["path"] for field in members], name=title,
                                               overrides=overrides), "preset/" + title))
    for field in enabled:
        if field["id"] in grouped:
            continue
        if field.get("data_type") in {"bool", "state"}:
            continue
        if preset in {"states", "activity"} and field.get("data_type") in {"bool", "text"}:
            continue
        title = field_name(field) + (f" · {field_unit(field)}" if field_unit(field) else "")
        overrides = {} if field.get("data_type") == "text" else {
            field["path"]: rr.SeriesLines(names=field_name(field))
        }
        view_class = rrb.DataframeView if field.get("data_type") == "text" else rrb.TimeSeriesView
        views.append(stable(view_class(origin="/", contents=[field["path"]], name=title, **({"overrides": overrides} if overrides else {})), field["id"]))
    camera_view = stable(rrb.Spatial2DView(origin="/camera", contents=["/camera/image"],
                                          name="Camera", background=[18, 24, 32]), "camera")
    map_and_camera = rrb.Horizontal(map_view(map_contents), camera_view, column_shares=[1, 1])
    map_and_camera.id = uuid.uuid5(uuid.NAMESPACE_URL, "mission-control/map-and-camera")
    activity = stable(rrb.StateTimelineView(origin="/", contents=["/state_changes/**"], name="Activity & state changes"), "activity-state-timeline")
    boolean_paths = [field["path"] for field in enabled if field.get("data_type") in {"bool", "state"}]
    if boolean_paths and preset != "state_changes":
        views.append(stable(rrb.StateTimelineView(origin="/", contents=boolean_paths, name="Boolean & categorical states"), "booleans"))
    # Presets group related signals; other selected fields retain individual charts.
    charts = [rrb.Horizontal(*views[i:i+3]) for i in range(0, len(views), 3)]
    parts = [map_and_camera, *charts, activity]
    shares = [4, *([2] * len(charts)), 2]
    if preset == "state_changes":
        parts.insert(1, stable(rrb.StateTimelineView(origin="/", contents=["/state_changes/**", *boolean_paths], name="State changes"), "state-timeline"))
        shares.insert(1, 4)
    if preset in {"states", "activity"}:
        parts.append(stable(rrb.TextLogView(origin="/events/errors", name="Warnings & errors"), "errors"))
        shares.append(1.5)
        message_paths = [field["path"] for field in enabled if field.get("data_type") in {"bool", "text"}]
        if message_paths:
            parts.append(stable(rrb.DataframeView(origin="/", contents=message_paths, name="Boolean & text message data"), "message-data"))
            shares.append(1.5)
    return rrb.Blueprint(rrb.Vertical(*parts, row_shares=shares),
                         collapse_panels=True, auto_views=False, auto_layout=False)
