"""Surveyor command policy and thread-safe telemetry state.

Successful writes mean transmitted, not acknowledged or physically completed.
Reported control mode always comes from PSEAD telemetry, never a sent command.
"""
from copy import deepcopy
import math
import threading
import time
import uuid

from ..searobotics.commands import POWER_DEVICES, heading_body, power_body, speed_body, thruster_body
from ..searobotics.telemetry import decode_sentence
from ..searobotics.transport import SurveyorTransport


class SurveyorController:
    def __init__(self, endpoints=None, *, transport=None, allow_commands=False,
                 stale_after=3.0, control_lease=0.75, recorder=None, clock=time.monotonic):
        if not all(math.isfinite(v) and v > 0 for v in (stale_after, control_lease)):
            raise ValueError("stale_after and control_lease must be finite and positive")
        self.transport = transport or SurveyorTransport(endpoints, timeout=0.2)
        self.recorder = recorder
        self.allow_commands = allow_commands
        self.stale_after = stale_after
        self.control_lease = control_lease
        self._clock = clock
        self._lock = threading.RLock()
        self._commands = threading.RLock()
        self._connected = False
        self._closed = False
        self._values = {}
        self._messages = {}
        self._last_receive = None
        self._connected_at = None
        self._error = None
        self._invalid_messages = 0
        self._last_command = None
        self._power_requests = {}
        self._control_until = None
        self._needs_gps = False
        self._stop_latched = False
        self._stop_status_ns = None
        self._standby_on_reconnect = False
        self._connection_generation = 0
        self.waypoint_guard = None

    def _record(self, event, **data):
        if self.recorder is None:
            return True
        try:
            return self.recorder.record(event, **data)
        except Exception as exc:
            self.recorder.error = f"Surveyor recording failed: {type(exc).__name__}: {exc}"
            return False

    def connect(self):
        with self._commands:
            if self._closed:
                raise RuntimeError("Surveyor controller is closed")
            self.transport.connect()
            with self._lock:
                self._connected = True
                self._connection_generation += 1
                self._connected_at = self._clock()
                self._last_receive = None
                self._values.clear()
                self._messages.clear()
                self._power_requests.clear()
                self._error = None
            if self._standby_on_reconnect and self.allow_commands:
                # An uncertain motion write may already be executing onboard.
                # Restore standby before a fresh client can regain control.
                self.set_standby_mode()
                self._standby_on_reconnect = False
            self._record("connected")

    def disconnect(self, error):
        with self._commands:
            with self._lock:
                if self._control_until is not None:
                    self._latch_stop()
                    self._standby_on_reconnect = True
                self._connected = False
                self._control_until = None
                self._values.clear()
                self._messages.clear()
                self._power_requests.clear()
                self._last_receive = None
                self._error = str(error)
            try:
                self.transport.close()
            finally:
                self._record("disconnected", error=str(error))

    def accept_sentence(self, raw):
        received_ns = time.time_ns()
        try:
            message = decode_sentence(raw)
        except ValueError as exc:
            with self._lock:
                self._invalid_messages += 1
            self._record("invalid_telemetry", raw=raw, error=str(exc), received_ns=received_ns)
            return False
        with self._lock:
            if not self._connected:
                return False
            now = self._clock()
            self._last_receive = now
            self._values.update(message.values)
            self._messages[message.sentence_type] = dict(
                raw=message.raw, fields=message.fields, values=message.values,
                received_ns=received_ns, at=now,
            )
        self._record("telemetry", received_ns=received_ns, sentence_type=message.sentence_type,
                     raw=message.raw, fields=message.fields, values=message.values)
        return True

    def _fresh(self, kind, now):
        message = self._messages.get(kind)
        return message is not None and now - message["at"] < self.stale_after

    def _gps_ready(self, now):
        return (self._fresh("GPGGA", now) or self._fresh("GNGGA", now)) and bool(self._values.get("gps_fix_quality"))

    def snapshot(self):
        with self._lock:
            now = self._clock()
            age = None if self._last_receive is None else now - self._last_receive
            messages = deepcopy(self._messages)
            for message in messages.values():
                message["age_s"] = now - message.pop("at")
                message["stale"] = message["age_s"] >= self.stale_after
            return dict(
                connected=self._connected, stale=not self._connected or age is None or age >= self.stale_after,
                connection_generation=self._connection_generation,
                telemetry_age_s=age, status_fresh=self._connected and self._fresh("PSEAD", now),
                gps_ready=self._connected and self._gps_ready(now), values=deepcopy(self._values),
                messages=messages, error=self._error, invalid_messages=self._invalid_messages,
                commands_enabled=self.allow_commands, stop_latched=self._stop_latched,
                link_has_control=self._values.get("link_has_control") if self._fresh("PSEAD", now) else None,
                control_lease_remaining_s=max(0, self._control_until - now) if self._control_until is not None else None,
                last_command=deepcopy(self._last_command),
                power_controls=[dict(device=device, label=label, supported=prefix is not None,
                                     confirmed_enabled=None,
                                     last_request=deepcopy(self._power_requests.get(device)))
                                for device, (label, prefix) in POWER_DEVICES.items()],
                recording_error=self.recorder.error if self.recorder else None,
            )

    def link_expired(self):
        with self._lock:
            stamp = self._last_receive if self._last_receive is not None else self._connected_at
            return self._connected and stamp is not None and self._clock() - stamp >= self.stale_after

    def _require_control(self, gps=False):
        if self._closed or not self._connected:
            raise RuntimeError("Surveyor is not connected")
        if not self.allow_commands:
            raise PermissionError("Surveyor commands are disabled; opt in with allow_commands=True")
        if self._stop_latched:
            raise RuntimeError("Surveyor stop is latched; reset explicitly before commanding motion")
        now = self._clock()
        if not self._fresh("PSEAD", now):
            raise RuntimeError("Fresh Surveyor control status is required")
        if self._values.get("link_has_control") is not True:
            raise RuntimeError("This Surveyor link does not have control authority. Use the primary command port (8001 on this boat) or hand control to this operator.")
        if gps and not self._gps_ready(now):
            raise RuntimeError("A fresh GPS fix is required for this mode")

    def _send(self, body, *, motion=False, gps=False, stop=False, preserve_control=False):
        with self._commands:
            if not stop:
                self.expire_controls()
            with self._lock:
                if stop:
                    if self._closed or not self._connected:
                        raise RuntimeError("Surveyor is not connected")
                    if not self.allow_commands:
                        raise PermissionError("Surveyor commands are disabled")
                else:
                    self._require_control(gps)
                command = dict(id=uuid.uuid4().hex, body=body, outcome="requested", requested_ns=time.time_ns())
                self._last_command = command
            self._record("command_requested", **command)
            try:
                raw = self.transport.send_body(body)
            except Exception as exc:
                with self._lock:
                    command.update(outcome="uncertain", error=str(exc))
                    self._latch_stop()
                    self._standby_on_reconnect = True
                self._record("command_failed", **command)
                self.disconnect(exc)
                raise
            with self._lock:
                command.update(outcome="transmitted", transmitted_ns=time.time_ns())
                if not preserve_control:
                    self._control_until = self._clock() + self.control_lease if motion else None
                    self._needs_gps = gps
            self._record("command_transmitted", raw=raw, **command)
            return deepcopy(command)

    def set_standby_mode(self):
        return self._send("PSEAC,L,0,0,0,", stop=True)

    def set_thruster_mode(self, thrust, thrust_diff):
        return self._send(thruster_body(thrust, thrust_diff), motion=True)

    def set_heading_mode(self, thrust, degrees):
        return self._send(heading_body(thrust, degrees), motion=True)

    def set_speed_mode(self, speed_knots, degrees):
        return self._send(speed_body(speed_knots, degrees), motion=True, gps=True)

    def set_compass_cal_mode(self):
        return self._send("PSEAC,3,,,,", motion=True)

    def set_power(self, device, enabled):
        """Send a documented power command; never infer physical power from a write.

        Sensor commands preserve the active motion watchdog and GPS requirement.
        Thrusters OFF requests standby and clears the motion lease without
        latching the emergency stop. Thrusters ON starts in standby, so old
        motion targets cannot resume.
        """
        body = power_body(device, enabled, standby=device == "thrusters")
        with self._commands:
            with self._lock:
                needs_standby = device == "thrusters" and enabled and self._control_until is not None
                if device == "gps" and not enabled and self._control_until is not None and self._needs_gps:
                    raise RuntimeError("Stop navigation before turning GPS power off")
            if needs_standby:
                self.set_standby_mode()
            result = self._send(body, stop=device == "thrusters" and not enabled,
                                preserve_control=device != "thrusters")
            with self._lock:
                self._power_requests[device] = dict(enabled=enabled, **result)
            return result

    def set_station_keep_mode(self):
        return self._send("PSEAC,R,,,,", motion=True, gps=True)

    def set_waypoint_mode(self):
        """Activate the route already stored onboard; this does not upload one."""
        with self._commands:
            if self.waypoint_guard is None:
                raise RuntimeError("Upload a validated route before selecting waypoint mode")
            self.waypoint_guard()
            return self._send("PSEAC,W,0,0,0,", motion=True, gps=True)

    def set_hypack_mode(self):
        """Select external HYPACK navigation (PSEAC mode I).

        Navigation data must be supplied by HYPACK; this only selects the mode.
        Format: HYPACK Common Drivers, SeaRobotics.dll, PSEAC table.
        """
        return self._send("PSEAC,I,,,,", motion=True, gps=True)

    def set_erp_mode(self):
        return self._send("PSEAC,H,0,0,0,", motion=True, gps=True)

    def renew_control(self):
        """Caller heartbeat; sends nothing. Runtime stops if this lease expires."""
        with self._commands:
            self.expire_controls()
            with self._lock:
                self._require_control(self._needs_gps)
                if self._control_until is None:
                    raise RuntimeError("No active control lease; issue a new command after resetting any stop")
                self._control_until = self._clock() + self.control_lease

    def stop(self, reason="operator_global_stop"):
        """Latch the emergency stop and repeatedly command zero thrust."""
        with self._commands:
            self._record("stop_requested", reason=reason)
            with self._lock:
                self._latch_stop()
            for _ in range(5):
                self._send("PSEAC,T,0,0,0,", stop=True)
            # Finish in standby so no onboard direct-thrust mode remains active.
            return self.set_standby_mode()

    def _latch_stop(self):
        self._stop_latched = True
        self._stop_status_ns = self._messages.get("PSEAD", {}).get("received_ns")

    def reset_stop(self):
        with self._commands, self._lock:
            # Check the other preconditions while preserving the latch on failure.
            latched = self._stop_latched
            if latched:
                status = self._messages.get("PSEAD", {})
                if (not self._fresh("PSEAD", self._clock())
                        or status.get("received_ns") == self._stop_status_ns
                        or status.get("values", {}).get("control_mode_code") != "L"):
                    raise RuntimeError("A new standby status report is required before resetting stop")
            self._stop_latched = False
            try:
                self._require_control()
            except Exception:
                self._stop_latched = latched
                raise
            self._record("stop_reset")

    def expire_controls(self):
        with self._commands:
            with self._lock:
                if self._control_until is None:
                    return
                now = self._clock()
                reason = ("lease_expired" if now >= self._control_until else
                          "status_stale" if not self._fresh("PSEAD", now) else
                          "control_authority_lost" if self._values.get("link_has_control") is not True else
                          "gps_unavailable" if self._needs_gps and not self._gps_ready(now) else None)
                if reason is None:
                    return
                self._control_until = None
                self._latch_stop()
            self._record("control_expired", reason=reason)
            self.set_standby_mode()

    def close(self):
        with self._commands:
            if self._closed:
                return
            try:
                if self._control_until is not None and self._connected:
                    self.stop(reason="shutdown_with_active_motion")
            finally:
                self.transport.close()
                with self._lock:
                    self._closed = True
                    self._connected = False
                    self._control_until = None
                self._record("closed")
