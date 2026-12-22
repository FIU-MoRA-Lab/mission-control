"""Bridge only configured onboard ROS topics into the peer-facing ROS graph."""

import logging
import sqlite3
import time

from mission_control_interfaces.msg import TopicSample
from mission_control_interfaces.srv import TopicHistory
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rosidl_runtime_py.utilities import get_message

from .topic_store import MAX_PAGE, Sample

LOG = logging.getLogger(__name__)


class TopicGateway:
    def __init__(self, onboard, peers, policies, store):
        self.policies = policies
        self.store = store
        self.latest = {}
        self.publishers = {}
        onboard_qos = qos_profile_sensor_data
        for topic, policy in policies.items():
            message = get_message(policy.message_type)
            if policy.live:
                qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL
                                 if policy.latest else DurabilityPolicy.VOLATILE)
                self.publishers[topic] = peers.create_publisher(message, topic, qos)
            if policy.record or policy.live or policy.latest:
                onboard.create_subscription(message, topic, self._receive(topic, policy),
                                            onboard_qos, raw=True)
        peers.create_service(TopicHistory, "topics/history", self.history)

    def _receive(self, topic, policy):
        def receive(cdr):
            if topic in self.publishers:
                self.publishers[topic].publish(cdr)
            if not policy.record:
                if policy.latest and len(cdr) <= policy.max_sample_bytes:
                    self.latest[topic] = Sample(0, time.time_ns(), cdr)
                return
            try:
                self.store.record(topic, policy, cdr)
            except (ValueError, sqlite3.Error) as exc:
                LOG.error("Recording %s failed: %s", topic, exc)

        return receive

    def history(self, request, response):
        topic = request.topic
        policy = self.policies.get(topic)
        if policy is None or not (policy.latest if request.latest else policy.history):
            response.error = f"Sharing this data is disabled for {topic}"
            return response
        try:
            if policy.record:
                rows = self.store.read(topic, policy, after=request.after_sequence,
                                       limit=request.limit or MAX_PAGE, latest=request.latest)
            else:
                rows = [self.latest[topic]] if topic in self.latest else []
            response.message_type = policy.message_type
            response.samples = [
                TopicSample(sequence=row.sequence, recorded_ns=row.recorded_ns, cdr=list(row.cdr))
                for row in rows
            ]
        except (ValueError, sqlite3.Error) as exc:
            response.error = str(exc)
        else:
            response.success = True
        return response
