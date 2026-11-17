import marimo

__generated_with = "0.23.0"
app = marimo.App(width="wide")


@app.cell
def _():
    from pathlib import Path
    import marimo as mo
    import polars as pl
    from recording_helpers import load_recording

    root = Path(__file__).resolve().parents[1] / "logs" / "heron"
    files = sorted(
        (p for p in root.rglob("*") if p.suffix in {".jsonl", ".mcap", ".rrd"} and not p.name.endswith(".part")),
        key=lambda p: (p.suffix != ".jsonl", -p.stat().st_size, str(p)),
    )
    if not files:
        mo.stop(True, mo.md(f"No Heron recordings found under `{root}`."))
    return files, load_recording, mo, pl


@app.cell
def _(files, mo):
    options = {f"{p.parent.name}/{p.name} · {p.suffix[1:].upper()}": str(p) for p in files}
    recording = mo.ui.dropdown(
        options=options,
        value=next(iter(options)), label="Heron recording",
    )
    recording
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
        output = mo.vstack([
            mo.md(f"## `{recording.value}`\n\n**{frame.height:,} rows** · **{len(frame.columns)} columns**"),
            mo.md("### Events"),
            mo.ui.table(event_counts, selection=None, page_size=25) if event_counts is not None else mo.md("No event column."),
            mo.md("### Telemetry sentence types"),
            mo.ui.table(telemetry_counts, selection=None, page_size=25) if telemetry_counts is not None else mo.md("No telemetry rows in this recording."),
            mo.md("### Named decoded fields\n\n" + (", ".join(f"`{name}`" for name in fields) if fields else "No named decoded fields in this recording.")),
        ])
    else:
        output = mo.vstack([
            mo.md(f"## `{recording.value}`\n\n**{rrd.catalog.height:,} fields** · recording `{rrd.recording_id}` · timelines: {', '.join(rrd.timelines)}"),
            mo.md("### Available fields"),
            mo.ui.table(rrd.catalog, selection=None, page_size=50),
        ])
    output
    return


@app.cell
def _(mo, rrd):
    if rrd is not None:
        timelines = list(rrd.timelines)
        field = mo.ui.dropdown(options=rrd.catalog["path"].to_list(), label="RRD field")
        timeline = mo.ui.dropdown(
            options=timelines,
            value="mission" if "mission" in timelines else (timelines[0] if timelines else None),
            label="Timeline",
        )
        output = mo.hstack([field, timeline])
    else:
        field = None
        timeline = None
        output = mo.md("### Tabular rows")
    output
    return field, timeline


@app.cell
def _(frame, mo, rrd):
    if rrd is not None:
        search = None
        event_filter = None
        output = mo.md("### RRD samples")
    else:
        search = mo.ui.text(value="", label="Search all columns")
        event_options = sorted(frame["event"].drop_nulls().unique().to_list()) if "event" in frame.columns else []
        event_filter = mo.ui.dropdown(options=["All", *event_options], value="All", label="Filter by event")
        output = mo.hstack([event_filter, search])
    output
    return event_filter, search


@app.cell
def _(event_filter, field, frame, mo, pl, rrd, search, timeline):
    if rrd is not None:
        if field.value and timeline.value:
            samples = rrd.samples(field.value, timeline=timeline.value)
            output = mo.ui.table(samples, selection=None, page_size=50)
        else:
            output = mo.md("This RRD has no selectable timeline samples.")
    else:
        query = search.value.strip().lower()
        rows = frame
        if event_filter.value != "All" and "event" in rows.columns:
            rows = rows.filter(pl.col("event") == event_filter.value)
        if query and rows.width:
            text = pl.concat_str([pl.col(c).cast(pl.String).fill_null("") for c in rows.columns], separator=" ")
            rows = rows.filter(text.str.to_lowercase().str.contains(query, literal=True))
        output = mo.ui.table(rows, selection=None, page_size=50)
    output
    return


if __name__ == "__main__":
    app.run()
