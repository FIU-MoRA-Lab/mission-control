def run(mc, *, seconds=2):
    from boats.bluerobotics.backend.sdk import Waypoint
    start = Waypoint(25.7581, -80.37365) if mc.default_mode == "simulation" else None
    with mc.armed_manual():
        with mc.control(start=start) as control:
            control.pulse(seconds, throttle=0.2, steering=0)
