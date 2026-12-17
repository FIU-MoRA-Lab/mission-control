"""Confirmed input and operating-area fixtures for simulated vehicles."""
import time
from types import SimpleNamespace


def input_parameters(now=None, *, steer=0, low=1000, high=2000):
    now = time.monotonic() if now is None else now
    values = {'PILOT_STEER_TYPE': (steer, now), 'RCMAP_ROLL': (1, now), 'RCMAP_THROTTLE': (3, now)}
    for channel in (1, 3):
        values.update({f'RC{channel}_{field}': (value, now) for field, value in
                       {'MIN': low, 'TRIM': 1500, 'MAX': high, 'REVERSED': 0}.items()})
    return values


def mission_geometry():
    return SimpleNamespace(lake_geojson=lambda: {
        'type': 'FeatureCollection', 'padding_m': 2, 'features': [{
            'properties': {'role': 'shoreline'},
            'geometry': {'type': 'Polygon', 'coordinates': [[
                [-80.4, 25.7], [-80.3, 25.7], [-80.3, 25.8], [-80.4, 25.8], [-80.4, 25.7]]]},
        }],
    })
