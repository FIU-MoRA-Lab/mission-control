"""ROS services and telemetry for the motion runtime, and SDK client helper."""

import argparse
import json
import os
import sys
from contextlib import ExitStack, contextmanager, redirect_stdout
from pathlib import Path
import threading
import time

import rclpy
from rclpy.context import Context
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import NavSatFix, NavSatStatus

from mission_control_interfaces.srv import GetState, RecordingControl, SdkCommand

from .stdio import ProcessTransport, serve
from .topic_store import TopicStore, load_policies
from .topics import TopicGateway


class MotionNode(Node):
    def __init__(self, namespace, runtime, onboard):
        super().__init__("motion", namespace=namespace)
        self.runtime = runtime
        self.create_service(GetState, "sdk/state", self.get_state)
        self.create_service(SdkCommand, "sdk/command", self.command)
        self.position = onboard.create_publisher(NavSatFix, "telemetry/fix", qos_profile_sensor_data)
        self.create_timer(0.5, self.publish_position)

    def _reply(self, response, path, body=None):
        try:
            response.payload_json = json.dumps(self.runtime.request(path, body), allow_nan=False)
            response.success = True
        except (RuntimeError, TimeoutError, ValueError) as exc:
            response.payload_json = json.dumps({"error": str(exc)})
        return response

    def get_state(self, _request, response):
        return self._reply(response, "/sdk/state")

    def command(self, request, response):
        try:
            body = json.loads(request.request_json)
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON command object")
        except ValueError as exc:
            response.payload_json = json.dumps({"error": str(exc)})
            return response
        return self._reply(response, "/command", body)

    def publish_position(self):
        try:
            state = self.runtime.request("/sdk/state")
        except (RuntimeError, TimeoutError, ValueError) as exc:
            self.get_logger().warning(str(exc), throttle_duration_sec=5)
            return
        if state.get("lat") is None or state.get("lon") is None:
            return
        fix = NavSatFix()
        fix.header.stamp = self.get_clock().now().to_msg()
        fix.header.frame_id = "gps"
        fix.latitude = float(state["lat"])
        fix.longitude = float(state["lon"])
        fix.altitude = float("nan") if state.get("alt") is None else float(state["alt"])
        fix.status.status = NavSatStatus.STATUS_FIX
        self.position.publish(fix)


@contextmanager
def onboard_context():
    context = Context()
    override = "ZENOH_CONFIG_OVERRIDE"
    saved = os.environ.get(override)
    endpoint = os.environ.get("MISSION_CONTROL_ONBOARD_ZENOH", "tcp/127.0.0.1:7448")
    os.environ[override] = 'mode="peer";connect/endpoints=' + json.dumps([endpoint])
    try:
        context.init()
    finally:
        if saved is None:
            os.environ.pop(override, None)
        else:
            os.environ[override] = saved
    try:
        yield context
    finally:
        context.try_shutdown()


def run_motion(namespace):
    with ExitStack() as stack:
        runtime = ProcessTransport(["/opt/motion/bin/python", "-E", "-m", "backend.ros.worker"],
                                   timeout=15)
        stack.callback(runtime.close)
        runtime.request("/sdk/state")
        runtime.timeout = 4

        local_context = stack.enter_context(onboard_context())

        onboard = Node("onboard_sensors", namespace=namespace, context=local_context)
        stack.callback(onboard.destroy_node)
        motion = MotionNode(namespace, runtime, onboard)
        stack.callback(motion.destroy_node)
        policies = load_policies(os.environ.get("MISSION_CONTROL_ROS_TOPICS"))
        store = TopicStore(Path(os.environ.get("MISSION_CONTROL_DATA_DIR", "/data")) / "ros-topics.sqlite")
        stack.callback(store.close)
        TopicGateway(onboard, motion, policies, store)
        executor = SingleThreadedExecutor(context=local_context)
        executor.add_node(onboard)
        worker = threading.Thread(target=executor.spin, name="ros-onboard-topics")
        worker.start()
        stack.callback(worker.join)
        stack.callback(executor.shutdown)
        rclpy.spin(motion)


def serve_sdk(namespace, output):
    node = Node("sdk_client", namespace=namespace)
    state = node.create_client(GetState, "sdk/state")
    command = node.create_client(SdkCommand, "sdk/command")

    sessions = node.create_client(SdkCommand, "recording/session")
    recording = node.create_client(RecordingControl, "recording/control")
    recording_status = {"recording_available": False}
    next_recording_poll = 0.0

    def call(client, message, *, name, ready_timeout=3, reply_timeout=5):
        if not client.wait_for_service(timeout_sec=ready_timeout):
            raise RuntimeError(f"{name} service is unavailable")
        future = client.call_async(message)
        rclpy.spin_until_future_complete(node, future, timeout_sec=reply_timeout)
        if not future.done():
            future.cancel()
            raise TimeoutError(f"{name} service did not respond")
        return future.result()

    def recorder(operation):
        nonlocal recording_status, next_recording_poll
        message = RecordingControl.Request()
        message.operation = operation
        response = call(recording, message, name="Recorder",
                        ready_timeout=0.05 if operation == "status" else 1,
                        reply_timeout=0.25 if operation == "status" else 5)
        recording_status = {"recording_available": True,
                            "recording_status": response.status,
                            "recording_error": response.error}
        next_recording_poll = time.monotonic() + 1
        if not response.success:
            raise RuntimeError(response.error)
        return {"ok": True, **recording_status}

    def dispatch(request):
        nonlocal recording_status, next_recording_poll
        path = request["path"]
        if path in {"/sdk/state", "/viewer/state"}:
            client, message = state, GetState.Request()
        elif path == "/command":
            body = request["body"]
            if body.get("action") == "recording_control":
                return recorder(body.get("operation", ""))
            client = sessions if body.get("action") == "recording_session" else command
            message = SdkCommand.Request()
            message.request_json = json.dumps(body, allow_nan=False)
        else:
            raise ValueError("Unsupported SDK request")

        response = call(client, message, name="Recorder" if client is sessions else "Motion")
        payload = json.loads(response.payload_json)
        if not response.success:
            raise RuntimeError(payload["error"])
        if path == "/viewer/state":
            if time.monotonic() >= next_recording_poll:
                try:
                    recorder("status")
                except (RuntimeError, TimeoutError):
                    recording_status = {"recording_available": False}
                    next_recording_poll = time.monotonic() + 1
            payload.update(recording_status)
        return payload

    try:
        serve(dispatch, output)
    finally:
        node.destroy_node()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("motion", "sdk"))
    parser.add_argument("--namespace", default=os.environ.get("MISSION_CONTROL_ROS_NAMESPACE", "/bench"))
    args = parser.parse_args()
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        rclpy.init()
        try:
            if args.role == "sdk":
                serve_sdk(args.namespace, output)
            else:
                run_motion(args.namespace)
        except (KeyboardInterrupt, rclpy.executors.ExternalShutdownException):
            pass
        finally:
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
