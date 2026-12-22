FROM python:3.13-slim-bookworm AS motion
WORKDIR /app
COPY pyproject.toml ./
RUN python -m venv /opt/motion && /opt/motion/bin/python -c \
    'import subprocess, sys, tomllib; dependencies = tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"]; subprocess.check_call([sys.executable, "-m", "pip", "install", "--no-cache-dir", *dependencies])'
COPY backend ./backend
COPY boats ./boats
RUN /opt/motion/bin/pip install --no-cache-dir --no-deps .

FROM ros:jazzy-ros-base AS ros
RUN apt-get update && apt-get install -y --no-install-recommends \
    ros-jazzy-rmw-zenoh-cpp ros-jazzy-rosidl-default-generators python3-colcon-common-extensions libhidapi-hidraw0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace
COPY deploy/ros/mission_control_interfaces src/mission_control_interfaces
RUN /bin/bash -c 'source /opt/ros/jazzy/setup.bash && colcon build'
COPY deploy/ros/entrypoint.sh /app/
COPY backend/ros /app/backend/ros
ENV RMW_IMPLEMENTATION=rmw_zenoh_cpp PYTHONPATH=/app
ENTRYPOINT ["bash", "/app/entrypoint.sh"]

FROM ros AS recorder
RUN apt-get update && apt-get install -y --no-install-recommends \
    ros-jazzy-rosbag2-py ros-jazzy-rosbag2-storage-mcap \
    && rm -rf /var/lib/apt/lists/*
CMD ["/usr/bin/python3", "-m", "backend.ros.bag"]

FROM ros AS pi
COPY --from=motion /usr/local /usr/local
COPY --from=motion /opt/motion /opt/motion
ENV PATH=/usr/bin:/bin:/usr/local/bin:/opt/ros/jazzy/bin
CMD ["/usr/bin/python3", "-m", "backend.ros.node", "motion"]

FROM recorder AS blueboat
COPY --from=motion /usr/local /usr/local
COPY --from=motion /opt/motion /opt/motion
ENV PATH=/usr/bin:/bin:/usr/local/bin:/opt/ros/jazzy/bin
COPY deploy/ros/supervisor.py /app/supervisor.py
CMD ["/usr/bin/python3", "/app/supervisor.py"]
