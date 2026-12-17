"""Motor bench-test procedure owned by experiments, using SDK operations.

Choose the motor, input percentage and duration here. The backend still owns
command acknowledgement, finite timing and stop handling through motor_test control.
"""
from boats.bluerobotics.backend.models import number


def run_motor_test(mc, side, *, throttle_pct, duration_s):
    """Run an isolated Rover bench test using DO_MOTOR_TEST, not mixed axes.

    Requires a live --no-gps backend. Selects MANUAL, confirms disarming,
    then asks the firmware to arm/test only motor 3 (left) or 4 (right).
    Percentage must be a nonzero whole number in [-100, 100]; duration is
    positive and at most 30 seconds. Firmware times the test even if this
    client/backend disappears, and disarms when it ends. Rover temporarily
    suspends its GCS/throttle/crash failsafes during native motor tests;
    the backend still monitors the link and handles stop/kill/cancellation.
    Confirms disarming on exit. Does not change saved firmware parameters.
    """
    if side not in ("left", "right"):
        raise ValueError("Thruster side must be 'left' or 'right'")
    percent = number(throttle_pct, -100, 100, "motor test percentage")
    duration = number(duration_s, 0, 30, "motor test duration")
    if not percent or percent != round(percent):
        raise ValueError("Motor test percentage must be a nonzero whole number")
    if not duration:
        raise ValueError("Motor test duration must be positive")
    if mc.default_mode != "live" or not mc.testing_without_gps:
        raise ValueError("Isolated motor tests require live --no-gps lab mode")
    mc.set_manual()
    mc.disarm()
    try:
        with mc.control(kind="motor_test") as control:
            control.pulse(duration, left=percent / 100 if side == "left" else 0,
                          right=percent / 100 if side == "right" else 0)
    except BaseException as failure:
        try:
            mc.disarm()
        except BaseException as cleanup:
            raise BaseExceptionGroup("Motor test and disarm both failed", [failure, cleanup]) from None
        raise
    else:
        mc.disarm()

