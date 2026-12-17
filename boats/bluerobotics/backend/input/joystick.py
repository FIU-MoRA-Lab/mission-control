"""Platform input adapters for manual waypoint teleoperation."""

from __future__ import annotations

import threading
import queue
import sys
import time
from boats.bluerobotics.backend.input.calibration import StickCalibration
from .manual_control import INPUT_LEASE_S

try:
    import hid
    _HID_AVAILABLE = True
except ImportError:
    _HID_AVAILABLE = False


class JoystickSample(tuple):
    """Tuple-compatible input with its monotonic acquisition time preserved."""
    def __new__(cls, axes, acquired_at=None):
        sample = super().__new__(cls, axes)
        sample.acquired_at = time.monotonic() if acquired_at is None else acquired_at
        return sample


class JoystickReader(threading.Thread):
    """Read all stick axes live; sample left-stick throttle and right-stick steering for control."""

    def __init__(self, output_queue, live_callback=None):
        super().__init__(name="bluerobotics-gamepad", daemon=True)
        self.output_queue = output_queue
        self.live_callback = live_callback
        self.running = True
        self.error = ""
        self.calibration = StickCalibration()

    def _publish(self, axes, *, acquired_at=None):
        """Keep the latest axis state instead of queuing stale movements."""
        axes = JoystickSample(axes, acquired_at)
        if self.live_callback:
            self.live_callback(*axes)
        try:
            self.output_queue.put_nowait(axes)
        except queue.Full:
            try:
                self.output_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.output_queue.put_nowait(axes)
            except queue.Full:
                pass

    @staticmethod
    def normalize_position(raw, invert=False):
        """Physical stick position before calibration, -1..1; Y is up."""
        if raw < 0 or raw > 255:
            value = raw / (32768 if raw < 0 else 32767)
        else:
            delta = raw - 128
            value = delta / (128 if delta < 0 else 127)
        value = max(-1.0, min(1.0, value))
        return -value if invert else value

    @staticmethod
    def decode_positions(data):
        return {
            name: JoystickReader.normalize_position(data[index], invert=index in (1, 3))
            for index, name in enumerate(("left_x", "left_y", "right_x", "right_y"))
        }

    def run(self):
        while self.running:
            try:
                if (sys.platform != "darwin" or not self._run_macos_gamepad()) and self.running:
                    self._run_hid()
            except Exception as exc:
                self.error = f"Joystick read failed: {exc}"
                self._publish((0, 0, "NO JOYSTICK"))
            # Discover controllers connected after startup, and recover after
            # unplugging one. Never carry calibration between physical devices.
            if self.running:
                self.calibration = StickCalibration()
                for _ in range(10):
                    if not self.running:
                        break
                    time.sleep(0.05)

    def _run_macos_gamepad(self):
        from boats.bluerobotics.backend.input.macos_gamepad import MacOSGameController

        gamepad = MacOSGameController()
        try:
            if not gamepad.open():
                return False
            self.error = ""
            self._publish((0, 0, f"GAMEPAD · {gamepad.name}"))
            last_control_sample = 0.0
            while self.running:
                positions = gamepad.read_positions()
                self.calibration.expire()
                corrected = self.calibration.update(positions)
                throttle, yaw = (int(max(-1.0, min(1.0, corrected[name])) * 1000)
                                 for name in ("left_y", "right_x"))
                if self.calibration.snapshot()["pending"]:
                    throttle = yaw = 0
                sample = (throttle, yaw, "GAMEPAD", positions, list(positions.values()), time.time_ns())
                if self.live_callback:
                    self.live_callback(*sample)
                if time.monotonic() - last_control_sample >= 0.05:
                    self._publish(sample)
                    last_control_sample = time.monotonic()
                time.sleep(0.008)
            return True
        except Exception as exc:
            self.error = f"Game controller read failed: {exc}"
            self._publish((0, 0, "NO JOYSTICK"))
            self.calibration = StickCalibration()
            return False
        finally:
            gamepad.close()

    def _run_hid(self):
        if not _HID_AVAILABLE:
            self.error = "Joystick HID library unavailable; run uv sync and restart"
            self._publish((0, 0, "NO JOYSTICK"))
            return
        gamepad = None
        try:
            from boats.bluerobotics.backend.input.hid_gamepad import HIDGamepad

            decoder = None
            failures = []
            for device_info in hid.enumerate():
                if device_info.get("usage_page") != 1 or device_info.get("usage") not in {4, 5, 8}:
                    continue
                candidate = hid.device()
                try:
                    candidate.open_path(device_info["path"])
                    decoder = HIDGamepad(candidate.get_report_descriptor())
                    candidate.set_nonblocking(0)
                except Exception as exc:
                    failures.append(str(exc))
                    candidate.close()
                    continue
                gamepad = candidate
                break
            if gamepad is None:
                self.error = "No joystick detected" if not failures else f"Joystick unavailable: {'; '.join(failures)}"
                self._publish((0, 0, "NO JOYSTICK"))
                return

            self.error = ""
            name = device_info.get("product_string") or "Joystick"
            self._publish((0, 0, f"GAMEPAD · {name}"))

            axes = {"throttle": 0, "yaw": 0}
            positions = dict.fromkeys(("left_x", "left_y", "right_x", "right_y"), 0.0)
            raw_axes = []
            have_positions = False
            last_report_at = None

            last_control_sample = 0.0
            while self.running:
                # Read each report as it arrives instead of accumulating a 20 Hz backlog.
                data = gamepad.read(max(64, decoder.report_size), 8)
                self.calibration.expire()
                decoded = decoder.decode(data)
                if decoded is not None:
                    last_report_at = time.monotonic()
                    positions, raw_axes = decoded
                    have_positions = True
                    corrected = self.calibration.update(positions)
                    axes["throttle"] = int(max(-1.0, min(1.0, corrected["left_y"])) * 1000)
                    axes["yaw"] = int(max(-1.0, min(1.0, corrected["right_x"])) * 1000)
                if not have_positions:
                    continue
                if time.monotonic() - last_report_at >= INPUT_LEASE_S:
                    have_positions = False
                    self.error = "Joystick reports stopped for 400 ms"
                    self._publish((0, 0, "NO JOYSTICK"))
                    continue
                self.error = ""
                if self.calibration.snapshot()["pending"]:
                    axes = {"throttle": 0, "yaw": 0}
                sample = (axes["throttle"], axes["yaw"], "GAMEPAD", positions.copy(), raw_axes.copy(), time.time_ns())
                if decoded is not None and self.live_callback:
                    self.live_callback(*sample)
                # Control state/recording keep their 20 Hz cadence, independently of display.
                if time.monotonic() - last_control_sample >= 0.05:
                    self._publish(sample, acquired_at=last_report_at)
                    last_control_sample = time.monotonic()
        except Exception as exc:
            self.error = f"Joystick read failed: {exc}"
            self._publish((0, 0, "NO JOYSTICK"))
            return
        finally:
            if gamepad is not None:
                gamepad.close()


