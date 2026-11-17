import marimo

__generated_with = "0.25.1"
app = marimo.App(width="wide")


@app.cell
def _():
    from pathlib import Path
    import marimo as mo
    import polars as pl
    from recording_helpers import discover_recordings, load_recording

    root = Path(__file__).resolve().parents[1] / "logs" / "surveyor"
    files = discover_recordings(root)
    if not files:
        mo.stop(True, mo.md(f"No Surveyor recordings found under `{root}`."))
    return files, load_recording, mo, pl, root


@app.cell
def _(files, mo, root):
    options = {f"{p.relative_to(root)} · {p.suffix[1:].upper()}": str(p) for p in files}
    recording = mo.ui.dropdown(
        options=options,
        value=next(iter(options)), label="Surveyor recording",
    )
    mo.vstack([
        mo.md("# Surveyor recording analysis\n\n"
              "Updated RRDs in `batches_successful` appear first, followed by "
              "the other recordings. The batch copy includes explicitly retained failed runs."),
        recording,
    ])
    return (recording,)


@app.cell
def _(load_recording, recording):
    frame, rrd = load_recording(recording.value)
    return frame, rrd


@app.cell
def _(frame, mo, pl, recording, rrd):
    if rrd is None:
        event_counts = frame.group_by("event").len().sort("len", descending=True) if "event" in frame.columns else None
        telemetry_counts = (
            frame.filter(pl.col("event") == "telemetry")
            .group_by("data.sentence_type").len().sort("len", descending=True)
            if {"event", "data.sentence_type"} <= set(frame.columns) else None
        )
        fields = sorted(column.removeprefix("value.") for column in frame.columns if column.startswith("value."))
        _output = mo.vstack([
            mo.md(f"## `{recording.value}`\n\n**{frame.height:,} rows** · **{len(frame.columns)} columns**"),
            mo.md("### Events"),
            mo.ui.table(event_counts, selection=None, page_size=25) if event_counts is not None else mo.md("No event column."),
            mo.md("### Telemetry sentence types"),
            mo.ui.table(telemetry_counts, selection=None, page_size=25) if telemetry_counts is not None else mo.md("No telemetry rows in this recording."),
            mo.md("### Named decoded fields\n\n" + (", ".join(f"`{name}`" for name in fields) if fields else "No named decoded fields in this recording.")),
        ])
    else:
        _output = mo.vstack([
            mo.md(f"## `{recording.value}`\n\n**{rrd.catalog.height:,} fields** · recording `{rrd.recording_id}` · timelines: {', '.join(rrd.timelines)}"),
            mo.md("### Available fields"),
            mo.ui.table(rrd.catalog, selection=None, page_size=50),
        ])
    _output
    return


@app.cell
def _(mo, rrd):
    if rrd is not None:
        field_paths = rrd.catalog["path"].to_list()
        field = mo.ui.dropdown(options=field_paths, value=field_paths[0] if field_paths else None, label="RRD field")
        timeline = mo.ui.dropdown(options=list(rrd.timelines), value="mission" if "mission" in rrd.timelines else (rrd.timelines[0] if rrd.timelines else None), label="Timeline")
        _output = mo.hstack([field, timeline])
    else:
        field = None
        timeline = None
        _output = mo.md("### Tabular rows")
    _output
    return field, timeline


@app.cell
def _(frame, mo, rrd):
    if rrd is not None:
        search = None
        event_filter = None
        _output = mo.md("### RRD samples")
    else:
        search = mo.ui.text(value="", label="Search all columns")
        event_options = sorted(frame["event"].drop_nulls().unique().to_list()) if "event" in frame.columns else []
        event_filter = mo.ui.dropdown(options=["All", *event_options], value="All", label="Filter by event")
        _output = mo.hstack([event_filter, search])
    _output
    return event_filter, search


@app.cell
def _(event_filter, field, frame, mo, pl, rrd, search, timeline):
    if rrd is not None:
        if field.value and timeline.value:
            samples = rrd.samples(field.value, timeline=timeline.value)
            _output = mo.ui.table(samples, selection=None, page_size=50)
        else:
            _output = mo.md("This RRD has no selectable timeline samples.")
    else:
        query = search.value.strip().lower()
        rows = frame
        if event_filter.value != "All" and "event" in rows.columns:
            rows = rows.filter(pl.col("event") == event_filter.value)
        if query and rows.width:
            text = pl.concat_str([pl.col(c).cast(pl.String).fill_null("") for c in rows.columns], separator=" ")
            rows = rows.filter(text.str.to_lowercase().str.contains(query, literal=True))
        _output = mo.ui.table(rows, selection=None, page_size=50)
    _output
    return


if __name__ == "__main__":
    app.run()
