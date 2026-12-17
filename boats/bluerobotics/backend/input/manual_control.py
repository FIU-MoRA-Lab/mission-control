"""Manual axes, neutral handling, and the fixed-rate command stream."""
import threading
import time

INPUT_LEASE_S = 0.4

MAX_MANUAL_INPUT = 1000

class ManualControlState:
    """Manual axes and MAVLink streaming policy, independent of any UI toolkit."""

    def __init__(self, controller):
        self.controller = controller
        self.throttle = 0
        self.yaw = 0
        self.input_source = "NO JOYSTICK"
        self.neutral_ticks = 0
        self.suspended = False
        self._lock = threading.Lock()
        self._sample_at = None
        self._motion_sent = False

    def suspend(self, active):
        """Allow one programmatic owner to replace the joystick output stream."""
        with self._lock:
            if self.suspended == active:
                return
            self.suspended = active
            if active:
                self._motion_sent = False
            self.throttle = self.yaw = 0
            self.neutral_ticks = 0

    @staticmethod
    def _clamp(value):
        return max(-MAX_MANUAL_INPUT, min(MAX_MANUAL_INPUT, int(value)))

    def set_axes(self, throttle, yaw, source, *, sampled_at=None):
        throttle, yaw = self._clamp(throttle), self._clamp(yaw)
        with self._lock:
            self.throttle = throttle
            self.yaw = yaw
            self._sample_at = time.monotonic() if sampled_at is None else sampled_at
            self.input_source = source
            self.neutral_ticks = 5

    def send_tick(self):
        if not self.controller.running or self.controller.mode_str != "MANUAL":
            return
        with self._lock:
            if self.suspended:
                return
            if self._sample_at is not None and time.monotonic() - self._sample_at >= INPUT_LEASE_S:
                self.throttle = self.yaw = 0
                self._sample_at = None
                self.neutral_ticks = 5
                if hasattr(self, "active"):
                    self.active = False
            throttle, yaw = self.throttle, self.yaw
            if throttle or yaw:
                self.neutral_ticks = 5
            elif self.neutral_ticks > 0:
                self.neutral_ticks -= 1
            else:
                return
            # Serialize with zero()/set_axes(): a superseded sample must never
            # be sent after another thread has neutralized it.
            if throttle or yaw:
                self._motion_sent = True
            sent = self.controller.send_manual_control(throttle, yaw)
            if sent is True and not (throttle or yaw):
                self._motion_sent = False
            if sent is False and self._motion_sent:
                self.throttle = self.yaw = 0
                self._sample_at = None
                self.neutral_ticks = 5
                if hasattr(self, "active"):
                    self.active = False
                if throttle or yaw:
                    if self.controller.send_manual_control(0, 0) is True:
                        self._motion_sent = False
                self.controller.emergency_stop()

    def zero(self, source=None, send_neutral=True):
        with self._lock:
            self.throttle = self.yaw = 0
            self._sample_at = None
            if source is not None:
                self.input_source = source
            self.neutral_ticks = 5 if send_neutral else 0


class ManualControlStreamer(threading.Thread):
    """Keep manual MAVLink output at 20 Hz without depending on UI frame rate."""

    def __init__(self, manual, interval=0.05):
        super().__init__(name="bluerobotics-manual-stream", daemon=True)
        self.manual = manual
        self.interval = interval
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                self.manual.send_tick()
            except Exception as exc:
                self.manual.zero()
                self.manual.controller.emergency_stop()
                self.manual.controller.set_status_msg(f"[SAFETY] Manual stream failed: {exc}", error=True)
            self._stop_event.wait(self.interval)
