import marimo

__generated_with = "0.25.1"
app = marimo.App(width="wide")


@app.cell
def _():
    from collections import Counter
    from pathlib import Path

    import marimo as mo
    import polars as pl
    from boats.bluerobotics.backend.analysis.rrd import load_rrd
    from boats.surveyor.backend.searobotics.telemetry import FIELD_SPECS, decode_sentence
    from recording_helpers import discover_recordings, recording_date

    default_root = Path(__file__).resolve().parents[1] / "logs" / "surveyor"
    return Counter, FIELD_SPECS, Path, decode_sentence, default_root, discover_recordings, load_rrd, mo, pl, recording_date


@app.cell
def _(default_root, mo):
    log_folder = mo.ui.text(
        value=str(default_root), label="Logs folder", full_width=True,
    ).form(submit_button_label="Load folder")
    mo.vstack([
        mo.md(
            "# Surveyor RRD calendar browser\n"
            "Enter a folder path and click **Load folder** to scan it and its "
            "subfolders for RRD recordings. Relative paths start from the "
            "project directory; `~` expands to your home folder.\n\n"
            "Choose a date, a recording, and an NMEA sentence type to inspect "
            "decoded fields as a Polars table. Raw NMEA text remains in the "
            "JSON/MCAP event archive. Updated RRDs in `batches_successful` "
            "appear first; dates use the batch acquisition time (UTC).\n\n"
            "Run with `uv run --extra analysis marimo edit "
            "notebooks/rrd_calendar_browser.py`."
        ),
        log_folder,
    ])
    return (log_folder,)


@app.cell
def _(Counter, Path, default_root, discover_recordings, log_folder, mo, recording_date):
    folder_path = log_folder.value if log_folder.value is not None else str(default_root)
    mo.stop(not folder_path.strip(), mo.md("Enter a logs folder path."))
    root = Path(folder_path.strip()).expanduser()
    if not root.is_absolute():
        root = default_root.parents[1] / root
    root = root.resolve()
    mo.stop(not root.is_dir(), mo.md(f"Logs folder does not exist or is not a directory: `{root}`."))
    files = discover_recordings(root, suffixes=(".rrd",))
    if not files:
        mo.stop(True, mo.md(f"No RRD recordings found under `{root}`."))

    dates_by_path = {str(path): recording_date(path) for path in files}
    counts = Counter(dates_by_path.values())
    dates = sorted(counts)
    return counts, dates, dates_by_path, files, root


@app.cell
def _(dates, mo):
    selected_date = mo.ui.date(
        start=dates[0], stop=dates[-1], value=dates[-1], label="Recording date"
    )
    selected_date
    return (selected_date,)


@app.cell
def _(counts, mo, selected_date):
    recording_count = counts.get(str(selected_date.value), 0)
    mo.md(f"{recording_count} RRD recording(s) on this date")
    return


@app.cell
def _(dates_by_path, files, mo, root, selected_date):
    day = str(selected_date.value)
    matching_files = [path for path in files if dates_by_path[str(path)] == day]
    recording_options = {
        str(path.relative_to(root)): str(path) for path in matching_files
    }
    recording = mo.ui.dropdown(
        options=recording_options,
        value=next(iter(recording_options)),
        label="Recording",
    ) if recording_options else None
    recording if recording is not None else mo.md("No RRD recordings exist for this date.")
    return (recording,)


@app.cell
def _(load_rrd, mo, recording):
    if recording is not None:
        run = load_rrd(recording.value)
        status = mo.md(
            f"### `{recording.value}`\n\n"
            f"Recording ID: `{run.recording_id}` · "
            f"{run.catalog.height:,} decoded fields · "
            f"timelines: {', '.join(run.timelines) or 'none'}"
        )
    else:
        run = None
        status = mo.md("No RRD recording is available for this date.")
    status
    return (run,)


@app.cell
def _(mo, pl, run):
    if run is not None and run.catalog.height:
        catalog_frame = run.catalog.sort(pl.col("path"))
        catalog = mo.ui.table(catalog_frame, selection=None, page_size=50)
    else:
        catalog = mo.md("No decoded RRD fields are available in this recording.")
    catalog
    return


@app.cell
def _(mo, run):
    if run is not None:
        sentence_types = {
            path.split("/")[2]
            for path in run.fields
            if path.startswith("/surveyor/") and len(path.split("/")) >= 4
            and path.split("/")[2].isupper()
        }
        # Older RRDs stored the NMEA text under /records. Parse that legacy
        # stream in-memory with the same decoder so the calendar can still
        # browse those runs without putting raw sentences in the table.
        sentence_types.update(
            path.split("/")[3]
            for path in run.metadata
            if path.startswith("/records/surveyor/") and len(path.split("/")) >= 4
        )
        sentence_types = sorted(sentence_types)
    else:
        sentence_types = []
    if sentence_types:
        preferred = "PSEAB" if "PSEAB" in sentence_types else sentence_types[0]
        sentence_type = mo.ui.dropdown(
            options={kind: kind for kind in sentence_types},
            value=preferred,
            label="NMEA sentence type",
        )
    else:
        sentence_type = None
    sentence_type if sentence_type is not None else mo.md("No decoded NMEA fields in this recording.")
    return (sentence_type,)


@app.cell
def _(FIELD_SPECS, mo, pl, run, sentence_type):
    if run is not None and sentence_type is not None:
        prefix = f"/surveyor/{sentence_type.value}/"
        field_catalog = run.catalog.filter(
            pl.col("path").str.starts_with(prefix)
        ).sort("path")
        if field_catalog.is_empty():
            field_catalog = pl.DataFrame([
                {
                    "path": prefix + name,
                    "field": name,
                    "type": value_type,
                    "unit": unit,
                    "description": description,
                    "samples": 0,
                    "nulls": 0,
                }
                for name, (description, unit, value_type)
                in FIELD_SPECS.get(sentence_type.value, {}).items()
            ])
        details = mo.ui.table(
            field_catalog.select("field", "type", "unit", "description", "samples", "nulls"),
            selection=None,
            page_size=50,
        )
    else:
        field_catalog = None
        details = mo.md("")
    details
    return (field_catalog,)


@app.cell
def _(decode_sentence, field_catalog, mo, pl, run, sentence_type):
    if run is not None and field_catalog is not None and field_catalog.height:
        timeline = "receive_time" if "receive_time" in run.timelines else run.timelines[0]
        time_column = timeline + "_ns"
        frames = []
        for field_path, field_name in field_catalog.select("path", "field").iter_rows():
            if field_path not in run.fields:
                continue
            samples = run.samples(field_path, timeline=timeline)
            if samples.height:
                frames.append(samples.select(
                    pl.col(time_column), pl.col("value").alias(field_name)
                ))
        if frames:
            table = frames[0]
            for frame in frames[1:]:
                table = table.join(frame, on=time_column, how="full", coalesce=True)
            origin_ns = run.origins.get(timeline, table[time_column].min())
            table = table.sort(time_column).with_columns(
                pl.from_epoch(pl.col(time_column), time_unit="ns")
                .dt.replace_time_zone("UTC")
                .alias("timestamp_utc"),
                ((pl.col(time_column) - origin_ns) / 1_000_000_000)
                .alias("elapsed_s"),
            ).select("timestamp_utc", "elapsed_s", *[
                name for name in table.columns if name != time_column
            ])
            output = mo.vstack([
                mo.md(
                    f"### Decoded `{sentence_type.value}` messages · "
                    f"{table.height:,} rows · UTC timestamps"
                ),
                mo.ui.table(table, selection=None, page_size=100),
            ])
        else:
            # Legacy compatibility: before the typed RRD schema was added,
            # raw sentence text was recorded at /records/surveyor/{kind}.
            legacy = run.metadata.get(f"/records/surveyor/{sentence_type.value}")
            records = []
            if legacy is not None:
                text_columns = [name for name in legacy.columns if name not in {"row_id", time_column} and not name.endswith("_ns")]
                text_column = text_columns[0] if text_columns else None
                if text_column:
                    for row in legacy.iter_rows(named=True):
                        try:
                            message = decode_sentence(row[text_column])
                        except (ValueError, TypeError):
                            continue
                        records.append({time_column: row.get(time_column), **message.values})
            if records:
                table = pl.DataFrame(records, infer_schema_length=None).sort(time_column)
                origin_ns = run.origins.get(timeline, table[time_column].min())
                table = table.with_columns(
                    pl.from_epoch(pl.col(time_column), time_unit="ns")
                    .dt.replace_time_zone("UTC").alias("timestamp_utc"),
                    ((pl.col(time_column) - origin_ns) / 1_000_000_000)
                    .alias("elapsed_s"),
                ).select("timestamp_utc", "elapsed_s", *[
                    name for name in table.columns if name != time_column
                ])
                output = mo.vstack([
                    mo.md(
                        f"### Decoded `{sentence_type.value}` messages · "
                        f"{table.height:,} rows · parsed from legacy RRD archive"
                    ),
                    mo.ui.table(table, selection=None, page_size=100),
                ])
            else:
                table = None
                output = mo.md("This sentence type has no sampled fields in the recording.")
    else:
        table = None
        output = mo.md("Select a recording with decoded NMEA fields.")
    output
    return (table,)


if __name__ == "__main__":
    app.run()
