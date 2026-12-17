"""Decode vehicle telemetry independently of control commands and file writers."""
import math
import time
from pymavlink import mavutil

class VehicleTelemetry:
    def __init__(self, controller):
        self.controller = controller

    def _invalidate(self):
        c = self.controller
        with c._mav_send_lock:
            c.connected = False
            c.emergency_stopped = True
            c.stop_requested_at = time.monotonic()
            c._confirmed_mode = None
            c.mode_str = "DISCONNECTED"
            c.mission_uploaded = c.mission_started = False
            c._mission_current_seq = None
            c._mission_current_at = 0.0
            c._motor_test_ack = None
            c._last_vehicle_heartbeat = None
            c._last_position_at = c._last_heading_at = c._last_speed_at = 0.0
            c.fix_type = 0
            c._last_fix_at = 0.0
            c.link_generation += 1
            c._control_parameters.clear()
            c._parameters_requested_at = -float("inf")
            c.transport.disconnect()

    def run(self):
        c = self.controller
        delay = 0.25
        waiting_since = time.monotonic()
        stop_on_reconnect = False
        while c.running:
            try:
                if c.master is None:
                    c.log(f"[MAVLink] Connecting to {c.connection_str}...")
                    c.transport.connect()
                    waiting_since = time.monotonic()
                now = time.monotonic()
                stamp = c._last_vehicle_heartbeat if c._last_vehicle_heartbeat is not None else waiting_since
                if now - stamp > 3:
                    raise TimeoutError("Vehicle heartbeat expired")
                msg = c.transport.recv_match(blocking=True, timeout=0.5)
                if msg is None:
                    if c.connected and not c.check_vehicle_link():
                        raise TimeoutError("Vehicle heartbeat expired")
                    continue
                if not c.connected:
                    if msg.get_type() != "HEARTBEAT" or not c.master.probably_vehicle_heartbeat(msg):
                        continue
                    system, component = msg.get_srcSystem(), msg.get_srcComponent()
                    selected = c.vehicle_system or c.master.target_system
                    if selected and system != selected:
                        continue
                    if c.autopilot_component is not None and component != c.autopilot_component:
                        continue
                    c.vehicle_system = system
                    c.master.target_system = system
                    c.autopilot_component = component
                    c.autopilot_type = msg.autopilot
                    c.vehicle_type = msg.type
                self.accept(msg)
                if c.running and c._last_vehicle_heartbeat is not None and not c.check_vehicle_link():
                    raise TimeoutError("Vehicle heartbeat expired")
                if c.connected:
                    delay = 0.25
                    if stop_on_reconnect:
                        stop_on_reconnect = False
                        c.emergency_stop()
            except (OSError, EOFError) as exc:
                c.receive_errors += 1
                self._invalidate()
                stop_on_reconnect = True
                waiting_since = time.monotonic()
                c.set_status_msg(f"[MAVLink] Link lost: {exc}; reconnecting", error=True)
                if c.running:
                    time.sleep(delay)
                    delay = min(delay * 2, 5.0)
            except Exception as exc:
                c.receive_errors += 1
                now = time.monotonic()
                if now - c._last_receive_error >= 2:
                    c._last_receive_error = now
                    c.set_status_msg(f"[MAVLink] Receive error: {exc}", error=True)

    def accept(self, msg):
        controller = self.controller
        # Capture has already recorded the packet. Only the selected autopilot
        # may update navigation, authority, parameter or mission state.
        if (msg.get_srcSystem() != (controller.vehicle_system or controller.master.target_system) or
                msg.get_srcComponent() != (controller.autopilot_component or 1)):
            return
        msg_type = msg.get_type()

        if msg_type == 'HEARTBEAT':
            if not controller.master.probably_vehicle_heartbeat(msg):
                return
            controller.autopilot_type = getattr(msg, "autopilot", controller.autopilot_type)
            controller.vehicle_type = getattr(msg, "type", controller.vehicle_type)
            controller._last_vehicle_heartbeat = time.monotonic()
            controller.connected = True
            controller.is_armed = bool(msg.base_mode & mavutil.mavlink.MAV_MODE_FLAG_SAFETY_ARMED)
            controller._confirmed_armed = controller.is_armed
            controller.mode_str = mavutil.mode_string_v10(msg)
            if controller.autopilot_type == mavutil.mavlink.MAV_AUTOPILOT_ARDUPILOTMEGA:
                rover_modes = {
                    mode_id: mode_name
                    for mode_id, mode_name in mavutil.mode_mapping_rover.items()
                }
                if controller.vehicle_type == 0 or controller.mode_str.startswith("Mode("):
                    controller.mode_str = rover_modes.get(msg.custom_mode, controller.mode_str)
            controller._confirmed_mode = controller.mode_str
            self._request_input_calibration()

        elif msg_type in ('GLOBAL_POSITION_INT', 'GPS_RAW_INT', 'GPS2_RAW'):
            # Header and live map share the autopilot's estimated position.
            # GPS receiver fixes remain recorded, but never replace it.
            if msg_type == 'GLOBAL_POSITION_INT':
                controller.lat = msg.lat / 1e7
                controller.lon = msg.lon / 1e7
                controller._last_position_at = time.monotonic()
                if hasattr(msg, 'vx') and hasattr(msg, 'vy'):
                    controller.groundspeed = math.hypot(msg.vx, msg.vy) / 100
                    controller._last_speed_at = time.monotonic()
            if hasattr(msg, 'alt'):
                controller.alt = msg.alt / 1000.0
            if hasattr(msg, 'hdg') and msg.hdg != 65535:
                controller.heading = msg.hdg / 100.0
                controller._last_heading_at = time.monotonic()
            controller.satellites = getattr(msg, 'satellites_visible', getattr(msg, 'satellites', controller.satellites))
            if hasattr(msg, 'fix_type'):
                controller.fix_type = msg.fix_type
                controller._last_fix_at = time.monotonic()

        elif msg_type == 'ATTITUDE':
            controller.yaw = msg.yaw
            controller._last_heading_at = time.monotonic()
            controller.heading = math.degrees(msg.yaw) % 360.0

        elif msg_type == 'VFR_HUD':
            controller.groundspeed = getattr(msg, 'groundspeed', 0.0)
            controller._last_speed_at = time.monotonic()
            controller.heading = getattr(msg, 'heading', controller.heading)
            controller._last_heading_at = time.monotonic()

        elif msg_type == 'COMMAND_ACK':
            if (msg.command == mavutil.mavlink.MAV_CMD_DO_MOTOR_TEST
                    and msg.get_srcSystem() == controller.master.target_system
                    and msg.get_srcComponent() == (controller.autopilot_component or 1)):
                controller._motor_test_ack = (msg.result, time.monotonic())

        elif msg_type == 'PARAM_VALUE':
            if (msg.get_srcSystem() != controller.master.target_system or
                    msg.get_srcComponent() != (controller.autopilot_component or 1)):
                return
            key = msg.param_id
            if isinstance(key, bytes):
                key = key.decode('ascii', errors='replace')
            controller._control_parameters[key.rstrip('\x00')] = (float(msg.param_value), time.monotonic())

        elif msg_type == 'BATTERY_STATUS':
            if hasattr(msg, 'voltages') and len(msg.voltages) > 0 and msg.voltages[0] != 65535:
                controller.battery_v = msg.voltages[0] / 1000.0
            controller.battery_pct = getattr(msg, 'battery_remaining', -1)

        elif msg_type == 'SYS_STATUS':
            if controller.battery_v == 0.0 and hasattr(msg, 'voltage_battery'):
                controller.battery_v = msg.voltage_battery / 1000.0
            if controller.battery_pct == -1 and hasattr(msg, 'battery_remaining'):
                controller.battery_pct = msg.battery_remaining

        elif msg_type == 'MISSION_CURRENT':
            controller._mission_current_seq = getattr(msg, 'seq', 0)
            controller._mission_current_at = time.monotonic()
            controller.current_wp_seq = max(0, controller._mission_current_seq - controller._mission_waypoint_offset)

        elif msg_type == 'STATUSTEXT':
            text = msg.text
            if isinstance(text, bytes):
                text = text.decode("utf-8", errors="replace")
            text = text.rstrip("\x00")
            if text:
                controller.set_status_msg(f"[Vehicle] {text}", error=msg.severity <= 4)

        elif msg_type in ('MISSION_REQUEST', 'MISSION_REQUEST_INT', 'MISSION_ACK'):
            controller._mission_req_queue.put(msg)


    def _request_input_calibration(self):
        from boats.bluerobotics.backend.vehicle.input_calibration import PARAMETERS
        c = self.controller
        now = time.monotonic()
        if now - c._parameters_requested_at < 5:
            return
        c._parameters_requested_at = now
        for key in PARAMETERS:
            c.transport.send("param_request_read", c.master.target_system,
                             c.autopilot_component or 1, key.encode(), -1)
