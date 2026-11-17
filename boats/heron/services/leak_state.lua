-- Report Navigator leak-probe state to the ground station for recording.
-- ArduRover does not currently publish the Navigator leak input as a state field.
-- This script only reports state transitions; it does not change vehicle mode
-- or apply a failsafe action.

local navigator_leak_pin = 27
gpio:pinMode(navigator_leak_pin, 0) -- digital input

local previous_leak = nil

function update()
    local leak = gpio:read(navigator_leak_pin)
    if leak ~= previous_leak then
        previous_leak = leak
        if leak then
            gcs:send_text(2, "LEAK_STATE=WET")
        else
            gcs:send_text(6, "LEAK_STATE=DRY")
        end
    end

    return update, 1000
end

return update()
