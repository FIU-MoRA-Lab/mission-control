"""Write selected onboard ROS topics into closed, replayable MCAP bags."""

from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import shutil
import signal
import threading
import time
from uuid import uuid4

import rclpy
from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from rclpy.signals import SignalHandlerOptions
import rosbag2_py
from rosidl_runtime_py.utilities import get_message

from mission_control_interfaces.srv import RecordingControl, SdkCommand

from .node import onboard_context
from .topic_store import load_policies

SEGMENT_BYTES = 128 * 1024**2
FREE_BYTES = 512 * 1024**2


class BagArchive:
    def __init__(self, directory, types, segment_seconds):
        self.directory = directory
        self.types = types
        self.segment_seconds = segment_seconds
        self.writer = None
        self.payload_bytes = 0
        self.deadline = 0

    def check_space(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(self.directory).free < FREE_BYTES:
            raise OSError("MCAP recording paused because less than 512 MiB is free")

    def _open(self):
        self.check_space()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = self.directory / f"ros-{stamp}-{uuid4().hex[:8]}"
        writer = rosbag2_py.SequentialWriter()
        writer.open(rosbag2_py.StorageOptions(uri=str(path), storage_id="mcap"),
                    rosbag2_py.ConverterOptions("", ""))
        try:
            for topic, message_type in self.types.items():
                writer.create_topic(rosbag2_py.TopicMetadata(
                    id=0, name=topic, type=message_type, serialization_format="cdr",
                ))
        except BaseException:
            writer.close()
            raise
        self.writer = writer
        self.deadline = time.monotonic() + self.segment_seconds
        self.payload_bytes = 0

    def write(self, topic, data):
        if len(data) > SEGMENT_BYTES:
            raise ValueError(f"{topic} exceeds the MCAP segment size")
        if self.writer is not None and self.payload_bytes + len(data) > SEGMENT_BYTES:
            self.close()
        if self.writer is None:
            self._open()
        self.writer.write(topic, data, time.time_ns())
        self.payload_bytes += len(data)

    def rotate(self):
        if self.writer is not None and time.monotonic() >= self.deadline:
            self.close()

    def close(self):
        writer, self.writer = self.writer, None
        if writer is not None:
            writer.close()


class Recorder:
    def __init__(self, archive, control, onboard):
        self.archive = archive
        self.status = "paused"
        self.error = ""
        self.root = archive.directory
        self.session = None
        self.log = control.get_logger()
        control.create_service(SdkCommand, "recording/session", self.session_command)
        control.create_service(RecordingControl, "recording/control", self.command)
        for topic, message_type in archive.types.items():
            self.subscribe(onboard, topic, message_type)
        control.create_timer(0.5, self.rotate)

    def subscribe(self, node, topic, message_type):
        def record(data):
            if self.status == "recording":
                try:
                    self.archive.write(topic, data)
                except (OSError, ValueError, RuntimeError) as exc:
                    self.fail(exc)

        node.create_subscription(get_message(message_type), topic, record,
                                 qos_profile_sensor_data, raw=True)

    def fail(self, exc):
        self.status = "error"
        self.archive.directory = self.root
        self.session = None
        self.error = str(exc)
        self.log.error(self.error)
        try:
            self.archive.close()
        except (OSError, RuntimeError) as close_error:
            self.log.error(str(close_error))

    def rotate(self):
        if self.status == "recording":
            try:
                self.archive.rotate()
            except (OSError, RuntimeError) as exc:
                self.fail(exc)

    def session_command(self, request, response):
        try:
            body = json.loads(request.request_json)
            if not isinstance(body, dict) or not isinstance(body.get("id"), str):
                raise ValueError("Expected a recording identifier")
            identifier = body["id"]
            if not re.fullmatch("[0-9a-f]{32}", identifier):
                raise ValueError("Invalid recording identifier")
            if body.get("operation") in ("mavlink_list", "mavlink_read"):
                from .archive import serve_files
                payload = serve_files(self.root.parent / "mavlink", body)
            elif body.get("operation") == "begin":
                if self.status == "recording":
                    raise RuntimeError("Another recording is in progress")
                name = body.get("name")
                if not isinstance(name, str) or not name.strip() or len(name) > 80:
                    raise ValueError("Invalid recording name")
                self.prepare()
                directory = self.root / identifier
                directory.mkdir()
                (directory / "name.txt").write_text(name, encoding="utf-8")
                self.archive.directory = directory
                self.session = identifier
                self.status = "recording"
                self.error = ""
                payload = {"directory": str(directory)}
            elif body.get("operation") == "finish":
                if self.session != identifier:
                    raise RuntimeError("This recording is no longer active")
                self.finish("saved")
                payload = {"status": self.status}
            else:
                raise ValueError("Unknown recording operation")
            response.success = True
        except (OSError, ValueError, RuntimeError) as exc:
            payload = {"error": str(exc)}
        response.payload_json = json.dumps(payload)
        return response

    def prepare(self):
        if not self.archive.types:
            raise ValueError("No topics are enabled for MCAP recording")
        self.archive.check_space()

    def finish(self, status):
        try:
            self.archive.close()
        except (OSError, RuntimeError) as exc:
            self.fail(exc)
            raise
        self.archive.directory = self.root
        self.session = None
        self.status = status

    def command(self, request, response):
        operation = request.operation
        try:
            if operation == "record":
                if self.status != "recording":
                    self.prepare()
                    self.status = "recording"
            elif operation in {"pause", "save"}:
                self.finish("saved" if operation == "save" else "paused")
            elif operation != "status":
                response.status = self.status
                response.error = f"Unknown recorder operation: {operation}"
                return response
            if operation != "status":
                self.error = ""
            response.success = True
        except (OSError, ValueError, RuntimeError) as exc:
            self.fail(exc)
        response.status = self.status
        response.error = self.error
        return response


def main():
    namespace = os.environ.get("MISSION_CONTROL_ROS_NAMESPACE", "/bench")
    policies = load_policies(os.environ.get("MISSION_CONTROL_ROS_TOPICS"))
    types = {f"{namespace.rstrip('/')}/{topic}": policy.message_type
             for topic, policy in policies.items() if policy.bag}
    directory = Path(os.environ.get("MISSION_CONTROL_DATA_DIR", "/data")) / "bags"
    interval = int(os.environ.get("MISSION_CONTROL_BAG_SEGMENT_SECONDS", "60"))
    if interval < 1:
        raise ValueError("MCAP segment duration must be at least one second")
    archive = BagArchive(directory, types, interval)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    with ExitStack() as stack:
        rclpy.init(args=[], signal_handler_options=SignalHandlerOptions.NO)
        stack.callback(rclpy.try_shutdown)
        context = stack.enter_context(onboard_context())
        control = Node("mcap_control", namespace=namespace)
        stack.callback(control.destroy_node)
        onboard = Node("mcap_recorder", namespace=namespace, context=context)
        stack.callback(onboard.destroy_node)
        public_executor = SingleThreadedExecutor()
        stack.callback(public_executor.shutdown)
        onboard_executor = SingleThreadedExecutor(context=context)
        stack.callback(onboard_executor.shutdown)
        public_executor.add_node(control)
        onboard_executor.add_node(onboard)
        Recorder(archive, control, onboard)
        stack.callback(archive.close)
        try:
            while not stop.is_set():
                public_executor.spin_once(timeout_sec=0)
                onboard_executor.spin_once(timeout_sec=0.05)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
