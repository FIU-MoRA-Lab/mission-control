# Heading and speed sample

Start Mission Control for Surveyor with commands enabled, then run:

```sh
uv run python -m boats.surveyor.experiments.template.heading_speed
```

The script calls only the public SDK: connect, acquire control, and two
`control.move(...)` commands. The first holds magnetic heading 90° at 25% thrust
for 10 seconds; the second holds magnetic heading 270° at 1 knot for 10 seconds.
The SDK handles command streaming, the control lease, and standby after each move.

The intended setup is near the west end of the northern lake corridor
(25.75832, -80.37384), pointing along the open water. Adjust magnetic headings
and durations for the actual setup. These are timed commands; the sample does
not navigate to GPS endpoints, validate lake geometry, or guarantee a return
to the starting position.
