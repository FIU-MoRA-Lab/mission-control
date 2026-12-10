"""Read-only loaders shared by the Heron and Surveyor marimo notebooks."""
import json
from datetime import datetime, timezone
from pathlib import Path
import re

import polars as pl


def discover_recordings(root, *, suffixes=(".rrd", ".jsonl", ".mcap")):
    """Prefer the updated Surveyor batch copy, then RRDs and recent files."""
    root = Path(root)
    return sorted(
        (path for path in root.rglob("*")
         if path.is_file() and path.suffix in suffixes),
        key=lambda path: (
            "batches_successful" not in path.relative_to(root).parts,
            suffixes.index(path.suffix),
            -path.stat().st_mtime_ns,
            str(path),
        ),
    )


def recording_date(path):
    """Use acquisition time for renamed batches rather than their copy date."""
    path = Path(path)
    try:
        manifest = json.loads((path.parent / "manifest.json").read_text())
        started_ns = manifest.get("started_ns")
        if isinstance(started_ns, int) and started_ns > 0:
            return datetime.fromtimestamp(started_ns / 1e9, timezone.utc).date().isoformat()
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    for parent in path.parents:
        match = re.match(r"(\d{8})(?:_|$)", parent.name)
        if match:
            try:
                return datetime.strptime(match.group(1), "%Y%m%d").date().isoformat()
            except ValueError:
                pass
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).date().isoformat()


def _flatten(payload):
    row = {key: value for key, value in payload.items() if key != "data"}
    data = payload.get("data")
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "values" and isinstance(value, dict):
                row.update({f"value.{name}": item for name, item in value.items()})
            else:
                row[f"data.{key}"] = value
    return row


def load_recording(filename):
    """Return a tabular view and optional per-field RRD data without writing files."""
    path = Path(filename)
    if path.suffix == ".jsonl":
        rows = []
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict):
                    rows.append(_flatten(payload))
        return pl.from_dicts(rows, infer_schema_length=None, strict=False) if rows else pl.DataFrame(), None

    if path.suffix == ".mcap":
        from mcap.reader import make_reader

        rows = []
        with path.open("rb") as stream:
            reader = make_reader(stream, validate_crcs=True)
            for _, channel, message in reader.iter_messages():
                try:
                    payload = json.loads(message.data)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    payload = {"raw_bytes": len(message.data)}
                row = {"log_time_ns": message.log_time, "publish_time_ns": message.publish_time,
                       "topic": channel.topic, "message_encoding": channel.message_encoding}
                if isinstance(payload, dict):
                    row.update(_flatten(payload))
                else:
                    row["payload"] = payload
                rows.append(row)
        return pl.from_dicts(rows, infer_schema_length=None, strict=False) if rows else pl.DataFrame(), None

    if path.suffix == ".rrd":
        from boats.bluerobotics.backend.analysis.rrd import load_rrd

        run = load_rrd(path)
        return run.catalog, run

    raise ValueError(f"Unsupported recording format: {path.suffix}")
