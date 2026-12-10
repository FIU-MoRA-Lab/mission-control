"""Display temporary Navigator leak GPIO readings from BlueOS MAVLink2REST."""
import argparse
import json
import time
from urllib.error import URLError
from urllib.request import Request, urlopen


def latest_pin_sample(payload):
    """Return (counter, sample) for a cached LEAK_PIN=0/1 STATUSTEXT, if any."""
    for vehicle in payload.get("vehicles", {}).values():
        for component in vehicle.get("components", {}).values():
            status = component.get("messages", {}).get("STATUSTEXT", {})
            message = status.get("message", {})
            text = message.get("text", "")
            if isinstance(text, list):
                text = "".join(str(character) for character in text)
            if not isinstance(text, str):
                continue
            text = text.rstrip("\x00").strip()
            if text not in {"LEAK_PIN=0", "LEAK_PIN=1"}:
                continue
            counter = status.get("status", {}).get("time", {}).get("counter")
            stamp = status.get("status", {}).get("time", {}).get("last_update")
            return (counter if counter is not None else stamp), int(text[-1])
    return None


def fetch(url, timeout):
    request = Request(url, headers={"Accept": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(
        description="Temporarily display Navigator leak GPIO 27 samples published by the ArduPilot Lua monitor."
    )
    parser.add_argument("--url", default="http://192.168.2.2:6040/mavlink",
                        help="BlueOS MAVLink2REST endpoint (default: %(default)s)")
    parser.add_argument("--rate", type=float, default=5.0,
                        help="polls per second (default: %(default)s)")
    args = parser.parse_args()
    if args.rate <= 0:
        parser.error("--rate must be positive")

    print("Watching Navigator GPIO 27; press Ctrl-C to stop.")
    print("The two LEAK ports share this pin; this is their combined wet/dry signal, not plug detection.")
    print("Waiting for LEAK_PIN samples from the onboard Lua monitor...")
    last_counter = object()
    last_error = None
    try:
        while True:
            try:
                payload = fetch(args.url, timeout=2)
                sample = latest_pin_sample(payload)
                if last_error is not None:
                    print("BlueOS connection restored.")
                    last_error = None
                if sample is not None:
                    counter, value = sample
                    if counter != last_counter:
                        state = "LEAK DETECTED" if value else "dry / inactive"
                        print(f"GPIO27={value}  {state}", flush=True)
                        last_counter = counter
            except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                error = str(exc)
                if error != last_error:
                    print(f"BlueOS unavailable: {error}", flush=True)
                    last_error = error
            time.sleep(1.0 / args.rate)
    except KeyboardInterrupt:
        print("Stopped.")


if __name__ == "__main__":
    main()
