"""Confirmed, persistent PWM output scaling, independent of the input mixer."""
import hashlib
import json
import math
import threading
import time

from pymavlink import mavutil
from boats.bluerobotics.paths import data_directory
from backend.bridge.validation import number


NAMES = ("MOT_PWM_TYPE",) + tuple(
    f"SERVO{channel}_{field}" for channel in (1, 3)
    for field in ("FUNCTION", "MIN", "TRIM", "MAX", "REVERSED"))


def endpoints(baseline, channel, percent):
    prefix = f"SERVO{channel}_"
    trim = baseline[prefix + "TRIM"]
    return {prefix + field: round(trim + (baseline[prefix + field] - trim) * percent / 100)
            for field in ("MIN", "MAX")}


class ThrusterLimits:
    def __init__(self, controller):
        self.controller = controller
        self.busy = False
        self.worker = None
        self._lock = threading.RLock()
        self._state = dict(ready=False, status="Read vehicle limits before adjusting.", sides={})

    def state(self):
        with self._lock:
            return {**self._state, "ready": self._state["ready"] and self.controller.connected,
                    "busy": self.busy,
                    "connected": self.controller.connected}

    def _check(self):
        c = self.controller
        if not c.running or not c.master or not c.check_vehicle_link():
            raise ValueError("A fresh vehicle link is required")
        if c.autopilot_type != mavutil.mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA:
            raise ValueError("Thruster limits require ArduPilot")
        if c.is_armed or c._confirmed_armed or c.mission_started or c.is_uploading_mission or c.is_starting_mission:
            raise ValueError("Disarm and stop the mission before adjusting thruster limits")

    def start(self, percentages=None):
        if percentages is not None:
            percentages = {side: number(percentages.get(side), 0, 100) for side in ("left", "right")}
            if any(value != round(value) for value in percentages.values()):
                raise ValueError("Thruster limits must be whole percentages")
        with self._lock:
            if self.busy:
                raise ValueError("Wait for the current thruster limit operation")
            self._check()
            self.busy = True
            self._state.update(ready=False, status="Reading vehicle limits…")
            self.worker = threading.Thread(target=self._run, args=(percentages,),
                                           name="thruster-limits", daemon=True)
            self.worker.start()

    def _exchange(self, expected=None):
        """Require fresh PARAM_VALUE echoes; retry missing/lost replies only."""
        c = self.controller
        keys = tuple(expected) if expected is not None else NAMES
        since = time.monotonic()
        deadline, next_send = since + 5, 0
        while time.monotonic() < deadline:
            self._check()
            missing = []
            for key in keys:
                value, received = c._control_parameters.get(key, (None, 0))
                if received < since or (expected is not None and value != expected[key]):
                    missing.append(key)
            if not missing:
                return {key: c._control_parameters[key][0] for key in keys}
            if time.monotonic() >= next_send:
                for key in missing:
                    with c._mav_send_lock:
                        self._check()
                        target = (c.master.target_system, c.autopilot_component or 1, key.encode())
                        if expected is None:
                            c.transport.send("param_request_read", *target, -1)
                        else:
                            c.transport.send("param_set", *target, expected[key],
                                             mavutil.mavlink.MAV_PARAM_TYPE_REAL32)
                next_send = time.monotonic() + .75
            time.sleep(.02)
        raise ValueError("Vehicle did not confirm: " + ", ".join(missing))

    @staticmethod
    def _validate(values):
        if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values.values()):
            raise ValueError("Invalid vehicle output parameters")
        if values["MOT_PWM_TYPE"] != 0:
            raise ValueError("Thruster limits currently support Normal PWM motor outputs only")
        if {values["SERVO1_FUNCTION"], values["SERVO3_FUNCTION"]} != {73, 74}:
            raise ValueError("Outputs 1 and 3 must be configured as Throttle Left and Throttle Right")
        for channel in (1, 3):
            p = f"SERVO{channel}_"
            if not 800 <= values[p+"MIN"] <= values[p+"TRIM"] <= values[p+"MAX"] <= 2200:
                raise ValueError("Invalid output endpoints or neutral")
            if values[p+"REVERSED"] not in (0, 1):
                raise ValueError("Invalid output reversal")

    def _run(self, percentages):
        try:
            current = self._exchange()
            self._validate(current)
            c = self.controller
            identity = f"{c.connection_str}:{c.master.target_system}:{c.autopilot_component or 1}"
            path = data_directory() / ".mission-control" / ("thruster-limits-" + hashlib.sha256(identity.encode()).hexdigest()[:16] + ".json")
            saved = json.loads(path.read_text()) if path.exists() else {"baseline": current, "expected": current}
            baseline = saved["baseline"]
            self._validate(baseline)
            if any(not baseline[f"SERVO{ch}_MIN"] < baseline[f"SERVO{ch}_TRIM"] < baseline[f"SERVO{ch}_MAX"] for ch in (1, 3)):
                raise ValueError("Original output ranges must extend on both sides of neutral")
            # Never silently adopt a previously reduced range as the new 100%.
            for key in NAMES:
                if key.endswith(("_MIN", "_MAX")):
                    allowed = (baseline[key], saved["expected"][key], saved.get("previous", baseline)[key])
                else:
                    allowed = (baseline[key],)
                if current[key] not in allowed:
                    raise ValueError("Vehicle output calibration changed outside Mission Control; restore the saved baseline before using the sliders")
            desired = dict(current)
            if percentages is not None:
                for channel in (1, 3):
                    side = "left" if baseline[f"SERVO{channel}_FUNCTION"] == 73 else "right"
                    desired.update(endpoints(baseline, channel, percentages[side]))
            # Save recovery information before any non-atomic vehicle writes.
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"baseline": baseline, "previous": current, "expected": desired}, indent=2) + "\n")
            temporary.replace(path)
            changed = {key: value for key, value in desired.items() if current[key] != value}
            if changed:
                with self._lock:
                    self._state["status"] = "Applying limits; waiting for vehicle confirmation…"
                self._exchange(changed)
            # Re-read the complete configuration, including mapping and neutral.
            confirmed = self._exchange() if changed else current
            if confirmed != desired:
                raise ValueError("Vehicle output settings changed during confirmation; read limits again")
            sides = {}
            for channel in (1, 3):
                p = f"SERVO{channel}_"
                side = "left" if baseline[p+"FUNCTION"] == 73 else "right"
                matches = [pct for pct in range(101) if endpoints(baseline, channel, pct) ==
                           {p+field: confirmed[p+field] for field in ("MIN", "MAX")}]
                sides[side] = dict(percent=matches[-1] if matches else None, channel=channel,
                                   minimum=confirmed[p+"MIN"], neutral=confirmed[p+"TRIM"], maximum=confirmed[p+"MAX"])
            with self._lock:
                self._state.update(ready=True, sides=sides,
                    confirmed_at=time.time(),
                    status="Vehicle confirmed. Limits are saved on the autopilot.")
            c.set_status_msg("[Thrusters] Output limits confirmed: " + json.dumps(sides))
        except Exception as exc:
            with self._lock:
                self._state.update(ready=False, status=f"{exc}. Read limits again before continuing.")
            self.controller.set_status_msg(f"[Thrusters] {exc}; limits may be partially applied", error=True)
        finally:
            with self._lock:
                self.busy = False
