# Shared Python infrastructure

| Path | Responsibility |
| --- | --- |
| `launch.py` | `uv run mission-control --boat heron`, explicit `--boat` selection, native build freshness |
| `paths.py` | Checkout root, shared assets, frontend and common file-publication helpers |
| `bridge/http_server.py` | Authenticated loopback HTTP transport; allocated port per backend |
| `bridge/validation.py` | Reusable request validation |
| `mapping/` | Projection, imagery georeferencing, raster tiles and basemap handling |

The shared controller, MAVLink, SDK, recording tools, managed backend and Rerun
adapters are in [`boats/bluerobotics/`](../boats/bluerobotics/README.md). Heron
and BlueBoat have independent settings in `boats/<boat>/settings/`.

```sh
uv run mission-control --boat heron --demo
uv run python -m boats.bluerobotics.backend.bridge --demo
uv run python -m boats.bluerobotics.backend.bridge.standalone --help
```

The managed bridge is the native frontend's child process, not another GUI.
Surveyor retains its own controller and SDK under `boats/surveyor/`. See [architecture](../docs/architecture.md).
