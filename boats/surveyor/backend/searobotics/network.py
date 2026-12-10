"""Surveyor endpoints from FIU-MoRA-Lab/searobotics_surveyor.

Host setup restores the saved USB Ethernet adapter to 192.168.0.200/24.
"""
from dataclasses import dataclass
from urllib.parse import urlsplit
import platform
import subprocess
import time

from backend import network as host_network


GCS_IP = "192.168.0.200"
GCS_NETMASK = "255.255.255.0"
VEHICLE_IP = "192.168.0.50"
# Verified against live PSEAD operator IDs: 8001 is Primary (1,1),
# while the reference library's 8003 is Secondary (2,1) on this boat.
VEHICLE_PORT = 8001
# Read from this vessel's /searobot/COMM.cfg. These ports mirror device bytes;
# they are observation-only in Mission Control, including the thruster bus.
NATIVE_TELEMETRY_PORTS = (("controller", 8002), ("gps", 8200), ("thrusters", 8201), ("imu", 8204),
                          ("battery", 8205), ("rc", 8208))
PI_IP = "192.168.0.20"
DAC_IP = "192.168.0.68"
SAVED_ADAPTER_MAC = "00:e0:4c:68:0a:36"


def _run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def ensure_gcs_ip(auto=True):
    """Restore Surveyor's saved Mac adapter; macOS owns the password dialog."""
    if platform.system() != "Darwin":
        print(f"[network_setup] Surveyor automatic setup requires macOS; configure {GCS_IP}/24 manually.")
        return False
    try:
        iface, service = host_network.saved_macos_adapter(SAVED_ADAPTER_MAC, run=_run)
        if not iface:
            print("[network_setup] Surveyor USB Ethernet adapter is missing or has no active link.")
            return False
        if host_network.has_macos_address(iface, GCS_IP, GCS_NETMASK, run=_run):
            print(f"[network_setup] Surveyor {iface} already has {GCS_IP}/24.")
            return True
        cmd = ["networksetup", "-setmanual", service, GCS_IP, GCS_NETMASK]
        if not auto:
            print(f"[network_setup] Dry-run: {cmd}")
            return False
        print(f"[network_setup] Restoring Surveyor {service} to {GCS_IP}/24; macOS may ask for an administrator password.", flush=True)
        host_network.run_admin_macos(cmd, run=_run)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if host_network.has_macos_address(iface, GCS_IP, GCS_NETMASK, run=_run):
                print(f"[network_setup] Surveyor {iface} ready at {GCS_IP}/24.")
                return True
            time.sleep(.5)
        print("[network_setup] Surveyor Ethernet address did not become ready within 10 seconds.")
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"[network_setup] Surveyor network setup failed: {exc}")
    return False


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Restore Surveyor's saved Ethernet configuration")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return 0 if ensure_gcs_ip(auto=not args.dry_run) else 1


@dataclass(frozen=True)
class SurveyorEndpoints:
    """Override individual endpoints for another Surveyor or deployment."""

    host: str = VEHICLE_IP
    port: int = VEHICLE_PORT
    camera_url: str = f"http://{PI_IP}:5001/video_feed"
    lidar_url: str = f"http://{PI_IP}:5002/data"
    exo2_url: str = f"http://{DAC_IP}:5000/data"
    # Native readers follow the configured boat host during autoconnect.
    # Override the vessel's source/port pairs, or pass () to disable them.
    telemetry_ports: tuple[tuple[str, int], ...] | None = None

    @property
    def native_telemetry_ports(self):
        if self.telemetry_ports is not None:
            return self.telemetry_ports
        return tuple((name, port) for name, port in NATIVE_TELEMETRY_PORTS
                     if port != self.port)

    def __post_init__(self):
        if not self.host or not 1 <= self.port <= 65535:
            raise ValueError("A host and TCP port between 1 and 65535 are required")
        names = set()
        ports = set()
        for name, port in self.native_telemetry_ports:
            if (not isinstance(name, str) or not name.isidentifier() or name in names
                    or isinstance(port, bool) or not isinstance(port, int)
                    or not 1 <= port <= 65535 or port == self.port or port in ports):
                raise ValueError("Native telemetry needs unique source names and device ports separate from control")
            names.add(name)
            ports.add(port)
        for url in (self.camera_url, self.lidar_url, self.exo2_url):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                raise ValueError("Sensor endpoints must be HTTP(S) URLs without embedded credentials, queries, or fragments")


if __name__ == "__main__":
    raise SystemExit(main())
