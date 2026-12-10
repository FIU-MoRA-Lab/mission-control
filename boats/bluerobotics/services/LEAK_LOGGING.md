# Navigator leak probe logging

The Heron ArduPilot surface-boat firmware does not publish the Navigator leak
input as a continuous MAVLink field. `leak_state.lua` reports combined wet/dry
transitions. `leak_pin_monitor.lua` is a temporary diagnostic that sends the
raw GPIO sample once per second. Neither script changes vehicle mode or adds an
autopilot failsafe action.

Mission Control already records received MAVLink `STATUSTEXT` messages. Its
RRD logger projects `LEAK_STATE=WET/DRY` and `LEAK_PIN=1/0` messages to
`/diagnostics/state/leak_detected` as a categorical 1/0 series. The MAVLink
messages remain in the raw record stream. The two Navigator LEAK ports share
one signal, so this reports combined state and cannot identify which probe is
wet. A dry connected probe and an unplugged probe are not distinguishable from
this signal alone.

## Enable on the vehicle

1. Copy the desired Lua script to the ArduPilot Lua scripts directory on the
   Pi. Use `leak_state.lua` for transition logs, or `leak_pin_monitor.lua` for
   one sample per second while diagnosing.
2. Confirm `SCR_ENABLE` is set to enable Lua scripts.
3. Restart the autopilot while the boat is secured.
4. Run the local CLI to see the monitor samples:

   ```sh
   uv run python -m boats.bluerobotics.backend.leak_pin_monitor
   ```

   Use `--url` to select another BlueOS MAVLink2REST endpoint. The default is
   `http://192.168.2.2:6040/mavlink`.
5. With the boat secured and the probes dry, briefly wet a probe to verify the
   sample changes, then dry it and check that it returns to the dry state.
6. For a temporary session, remove `leak_pin_monitor.lua` from the autopilot
   scripts directory and restart the autopilot when the check is complete.

The script uses Navigator GPIO pin 27, as in [Blue Robotics' ArduRover leak
example](https://discuss.bluerobotics.com/t/leak-detection-with-ardurover-on-blueboat/16540).
Do not run `navigator-lib` hardware access alongside ArduPilot; the Lua script
reads the input through ArduPilot's GPIO interface.
