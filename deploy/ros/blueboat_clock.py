"""BlueOS host timer. Only step UTC while the autopilot is confirmed disarmed."""
import json
import secrets
import socket
import subprocess
import time
from urllib.request import urlopen


def read(name):
    with urlopen("http://127.0.0.1/mavlink2rest/v1/mavlink/vehicles/1/components/1/messages/" + name,
                 timeout=2) as response:
        return json.load(response)


def shore():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1)
        sock.connect(("192.168.2.114", 18123))
        nonce = secrets.token_bytes(16)
        start = time.monotonic()
        sock.send(nonce)
        data = sock.recv(64)
        elapsed = time.monotonic() - start
        if len(data) != 24 or data[:16] != nonce or elapsed > 0.25:
            raise ValueError("Invalid clock reply")
        return int.from_bytes(data[16:], "big") / 1e9 + elapsed / 2


def main():
    if subprocess.check_output(["timedatectl", "show", "-p", "NTPSynchronized", "--value"]).strip() == b"yes":
        return
    first = read("HEARTBEAT")
    before = read("SYSTEM_TIME")["message"]["time_unix_usec"]
    time.sleep(1.5)
    gps = read("GPS_RAW_INT")["message"]["fix_type"]["type"]
    after = read("SYSTEM_TIME")["message"]["time_unix_usec"]
    if gps.startswith(("GPS_FIX_TYPE_3D", "GPS_FIX_TYPE_DGPS", "GPS_FIX_TYPE_RTK")) and 0 < after-before < 4000000 and after > 1700000000000000:
        source, utc, tolerance = "GPS", after / 1e6, 1
    else:
        try:
            utc = shore()
        except OSError:
            print("Waiting for GPS or ground station")
            return
        source, tolerance = "ground station", 5
    sampled = time.monotonic()
    last = read("HEARTBEAT")
    if (last["status"]["time"]["counter"] <= first["status"]["time"]["counter"]
            or any(h["message"]["base_mode"]["bits"] & 128 for h in (first, last))):
        print("Deferring sync until fresh disarmed heartbeats")
        return
    utc += time.monotonic() - sampled
    delta = utc - time.time()
    if not 1767225600 < utc < 4102444800 or abs(delta) > 7 * 86400 and time.time() >= 1767225600:
        raise ValueError("Clock difference needs manual review")
    print(f"{source} offset {delta:.3f}s")
    if abs(delta) > tolerance:
        time.clock_settime(time.CLOCK_REALTIME, utc)
        print("Updated UTC")
    subprocess.run(["fake-hwclock", "save"], check=True)


if __name__ == "__main__":
    main()
