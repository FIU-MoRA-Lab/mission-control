"""Timed SDK move commands for Surveyor on the lake.

Start near the west end of the northern lake corridor (25.75832, -80.37384).
Headings are magnetic; adjust them for the lake before running.
Run: uv run python -m boats.surveyor.experiments.template.heading_speed
"""
from boats.surveyor.backend.sdk import MissionControl


def main():
    with MissionControl.connect() as mc:
        with mc.control(label="Heading and speed sample") as control:
            # Heading mode: 25% thrust for 10 seconds.
            control.move(heading_deg=90, thrust_pct=25, duration_s=10)

            # Speed mode: 1 knot on the opposite heading for 10 seconds.
            control.move(heading_deg=270, speed_knots=1.0, duration_s=10)


if __name__ == "__main__":
    main()
