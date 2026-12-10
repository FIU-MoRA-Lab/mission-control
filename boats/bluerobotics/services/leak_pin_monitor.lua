-- Temporary Navigator leak-pin monitor for an ArduPilot surface boat.
-- Reports the raw GPIO sample once per second as MAVLink STATUSTEXT so a
-- ground-side CLI can display it. This script does not change vehicle control.

local navigator_leak_pin = 27
gpio:pinMode(navigator_leak_pin, 0) -- digital input

function update()
    local sample = gpio:read(navigator_leak_pin) and 1 or 0
    gcs:send_text(6, "LEAK_PIN=" .. sample)
    return update, 1000
end

return update()
