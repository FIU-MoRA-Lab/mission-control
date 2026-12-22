cmake_minimum_required(VERSION 3.8)
project(mission_control_interfaces)

find_package(ament_cmake REQUIRED)
find_package(rosidl_default_generators REQUIRED)

rosidl_generate_interfaces(${PROJECT_NAME}
  "msg/TopicSample.msg"
  "srv/GetState.srv"
  "srv/RecordingControl.srv"
  "srv/SdkCommand.srv"
  "srv/TopicHistory.srv"
)
ament_export_dependencies(rosidl_default_runtime)
ament_package()
