"""Application composition for the shared Blue Robotics stack.

Package boundaries:
- sdk: public Python client and handles; imports shared models, never execution.
- models.py: mission geometry and common value checks.
- experiments: recipes and sequences, submitted through the SDK as plain data.
- vehicle: vehicle state, MAVLink actions and hardware actuation.
- execution: maneuver scheduling, exclusive ownership, expiry and run recording.
- application: wires components, coordinates operator input and routes commands.
- bridge: local HTTP process entry points and endpoint publication.

ApplicationRuntime composes Vehicle, MissionEditor, ManualInput, ExecutionEngine
and CommandRouter. MissionWorkspace adds the live viewer and configured sensors.
Execution receives explicit vehicle, recording, geometry, mission-editing and
operator-ownership capabilities; it never receives an application runtime.
SimulationActuator is separate from vehicle hardware actuation.

The SDK exposes MissionControl, Waypoint and geometric Leg. Experiment builders
are not SDK exports. Path commands use plain dictionaries; their decoding and
validation stay inside execution. HTTP actions/state keys remain unchanged. The wire
key 'sdk' names the existing API namespace; it does not place execution in the SDK.
"""
