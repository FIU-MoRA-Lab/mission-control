# Live motion. Check the boat and clear the area before running.
from backend.sdk import MissionControl

with MissionControl.connect(mode="live") as mc:
    with mc.record("short-run") as run:
        with mc.control() as drive:
            result = drive.hold(1, throttle=0.1, steering=0)
            print(result["motion_status"])
    print("Recording folder", run.directory)
