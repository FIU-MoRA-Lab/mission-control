#!/usr/bin/env python3
"""Configure the selected Blue Robotics boat's host Ethernet connection.

Settings come from boats/bluerobotics/settings/<boat>/vehicle.toml. Select the boat before
starting this module with MISSION_CONTROL_VEHICLE_PROFILE=heron or blueboat.
"""

import sys
import platform
import pathlib
import shutil
import subprocess
from backend import network as host_network
from boats.bluerobotics.profile import current_profile

def _run(cmd: list, check: bool = False, capture: bool = True) -> subprocess.CompletedProcess:
    """Run a shell command and return the CompletedProcess result."""
    return subprocess.run(cmd, check=check, capture_output=capture, text=True)


def _run_admin_macos(cmd):
    return host_network.run_admin_macos(cmd, run=_run)


def _saved_macos_adapter():
    return host_network.saved_macos_adapter(current_profile().saved_adapter_mac, run=_run)


# ---------------------------------------------------------------------------
# Interface discovery
# ---------------------------------------------------------------------------

def _linux_ethernet_candidates():
    """List live physical Ethernet interfaces on Linux."""
    result = _run(["ip", "-o", "link", "show"])
    candidates = []
    for line in result.stdout.splitlines():
        parts = line.split(":", 2)
        if len(parts) < 2:
            continue
        name = parts[1].strip().split("@", 1)[0]
        if name.startswith(("lo", "wl", "docker", "br-", "virbr", "veth", "tun", "tap", "wg", "tailscale")):
            continue
        try:
            iface_type = (pathlib.Path("/sys/class/net") / name / "type").read_text().strip()
            carrier = (pathlib.Path("/sys/class/net") / name / "carrier").read_text().strip()
        except (OSError, ValueError):
            continue
        if iface_type == "1" and carrier == "1":
            candidates.append(name)
    return candidates


def _find_mikrotik_linux():
    """Find the unique Ethernet interface that receives an ARP reply from the ground MikroTik."""
    candidates = _linux_ethernet_candidates()
    arping = shutil.which("arping")
    if not candidates:
        return None
    if not arping:
        print("[network_setup] ERROR: `arping` is required for Linux antenna discovery (install iputils-arping).")
        return None

    # iputils arping needs raw-socket privileges on systems without its
    # optional file capability. Authenticate once, then probe non-interactively.
    try:
        _run(["sudo", "-v"], check=True, capture=False)
    except (OSError, subprocess.CalledProcessError):
        return None

    matches = []
    for iface in candidates:
        try:
            probe = _run(["sudo", "-n", arping, "-I", iface, "-c", "2", "-w", "3", current_profile().antenna_ground])
        except OSError:
            continue
        if probe.returncode == 0:
            matches.append(iface)
            print(f"[network_setup] ARP reply from {current_profile().antenna_ground} on {iface}.")
    return matches[0] if len(matches) == 1 else None


def _iface_is_active(iface: str) -> bool:
    """Return True if the interface has a live physical link (status: active)."""
    result = _run(["ifconfig", iface])
    return "status: active" in result.stdout


def _macos_ethernet_candidates():
    """List active physical Ethernet services on macOS."""
    result = _run(["networksetup", "-listallhardwareports"])
    lines = result.stdout.splitlines()

    candidates = []   # list of (device, service_name)
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("Hardware Port:"):
            port_name = line.split(":", 1)[1].strip()
            device_line = lines[i + 1].strip() if i + 1 < len(lines) else ""
            if device_line.startswith("Device:"):
                dev = device_line.split(":", 1)[1].strip()
                if (
                    any(kw in port_name for kw in ("USB", "Ethernet", "Thunderbolt"))
                    and "Wi-Fi" not in port_name
                    and "Bridge" not in port_name
                    and dev.startswith("en")
                ):
                    candidates.append((dev, port_name))
        i += 1

    return [(dev, service) for dev, service in candidates if _iface_is_active(dev)]


def _find_mikrotik_macos():
    """Find the unique Ethernet service that receives an ARP reply from MikroTik."""
    candidates = _macos_ethernet_candidates()
    if not candidates:
        print("[network_setup] No active physical Ethernet interfaces were found.")
        return None, None
    arping = shutil.which("arping")
    if not arping:
        print("[network_setup] ERROR: `arping` is required for macOS antenna discovery.")
        print("                Install it with Homebrew: brew install arping")
        return None, None
    print(f"[network_setup] Probing {len(candidates)} active Ethernet interface(s) with {arping}.")

    # Probe each active Ethernet interface directly at layer 2. This works
    # before assigning an IP and avoids changing any interface until the
    # antenna has been uniquely identified.
    matches = []
    for dev, service in candidates:
        try:
            # Homebrew's arping (ThomasHabets) uses lowercase -i for the
            # interface selector; Linux iputils arping uses uppercase -I.
            probe = _run_admin_macos([
                arping,
                "-i", dev,
                "-S", current_profile().gcs_ip,
                "-c", "3",
                current_profile().antenna_ground,
            ])
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"[network_setup] ERROR: Could not run arping on {dev}: {exc}")
            continue
        if probe.returncode == 0:
            matches.append((dev, service))
            print(f"[network_setup] ARP reply from {current_profile().antenna_ground} on {dev}.")
        else:
            detail = " ".join(part.strip() for part in (probe.stdout, probe.stderr) if part.strip())
            print(f"[network_setup] No ARP reply on {dev} (arping exit {probe.returncode}).")
            if detail:
                print(f"                {detail}")
    return matches[0] if len(matches) == 1 else (None, None)


# ---------------------------------------------------------------------------
# Current IP detection
# ---------------------------------------------------------------------------

def _current_ip_linux(iface: str):
    result = _run(["ip", "-4", "addr", "show", "dev", iface])
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("inet "):
            return line.split()[1].split("/")[0]
    return None


def _current_ip_macos(iface: str, service_name: str = None):
    """
    Return the current IPv4 address on *iface* (macOS).

    Prefers `networksetup -getinfo <service_name>` (reads the committed
    static IP configuration) when a service name is available.
    Falls back to parsing `ifconfig` live state.
    """
    # networksetup -getinfo requires the SERVICE name (e.g. "Ethernet Adapter (en3)")
    # NOT the device name (en3) — using the device name returns nothing.
    if service_name:
        result = _run(["networksetup", "-getinfo", service_name])
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("IP address:"):
                ip = line.split(":", 1)[1].strip()
                if ip and ip != "none":
                    return ip

    # Fallback: parse ifconfig live state
    result = _run(["ifconfig", iface])
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("inet ") and not line.startswith("inet 127."):
            return line.split()[1]
    return None


# ---------------------------------------------------------------------------
# Platform-specific setup
# ---------------------------------------------------------------------------

def setup_linux(auto: bool = True) -> bool:
    iface = _find_mikrotik_linux()
    if not iface:
        print(f"[network_setup] ERROR: No unique wired interface received an ARP reply from {current_profile().antenna_ground}.")
        print("                Check the Ethernet cable, antenna power, and that only one computer port reaches this bridge.")
        return False

    print(f"[network_setup] Linux: detected wired interface → {iface}")

    if _current_ip_linux(iface) == current_profile().gcs_ip:
        print(f"[network_setup] {iface} already has IP {current_profile().gcs_ip}. Nothing to do.")
        return True

    cmds = [
        ["sudo", "ip", "addr", "add", f"{current_profile().gcs_ip}/{current_profile().gcs_prefix}", "dev", iface],
        ["sudo", "ip", "link", "set", iface, "up"],
    ]

    if not auto:
        print("[network_setup] Dry-run – would execute:")
        for c in cmds:
            print("  " + " ".join(c))
        return False

    try:
        for cmd in cmds:
            _run(cmd, check=True, capture=False)
        print(f"[network_setup] Assigned {current_profile().gcs_ip}/{current_profile().gcs_prefix} to {iface}.")
        return True
    except subprocess.CalledProcessError as exc:
        print(f"[network_setup] ERROR: {' '.join(exc.cmd)}")
        print("                Try running with sudo, or configure the IP manually.")
        return False


def _macos_has_gcs_address(iface):
    """Check the live address and subnet, rather than only saved preferences."""
    return host_network.has_macos_address(iface, current_profile().gcs_ip, current_profile().gcs_netmask, run=_run)
def setup_macos(auto: bool = True) -> bool:
    iface, service = _saved_macos_adapter()
    if not iface:
        iface, service = _find_mikrotik_macos()
    if not iface:
        print(f"[network_setup] ERROR: No unique Ethernet interface received an ARP reply from {current_profile().antenna_ground}.")
        print("                Check the Ethernet link and antenna power, then try again.")
        print("                System Settings > Network > [adapter] > TCP/IP > Manual")
        return False

    print(f"[network_setup] macOS: detected Ethernet → device={iface}, service='{service}'")

    if _macos_has_gcs_address(iface):
        print(f"[network_setup] {iface} already has IP {current_profile().gcs_ip}. Nothing to do.")
        return True

    if service:
        cmd = ["networksetup", "-setmanual", service, current_profile().gcs_ip, current_profile().gcs_netmask]
    else:
        cmd = ["ifconfig", iface, current_profile().gcs_ip, "netmask", current_profile().gcs_netmask, "up"]

    if not auto:
        print("[network_setup] Dry-run – would execute:")
        print("  " + " ".join(cmd))
        return False

    try:
        print("[network_setup] Restoring selected vehicle Ethernet settings; macOS may ask for an administrator password.", flush=True)
        _run_admin_macos(cmd)
        print(f"[network_setup] Assigned {current_profile().gcs_ip} to {iface} (service: '{service}').")

        # macOS restarts the interface after networksetup -setmanual, which takes
        # several seconds before the link is fully up and ARP/routing works.
        # Wait up to 10 s for the IP to appear in ifconfig before continuing.
        print(f"[network_setup] Waiting for {iface} to come up...", end="", flush=True)
        import time as _time
        deadline = _time.time() + 10.0
        while _time.time() < deadline:
            if _macos_has_gcs_address(iface):
                print(" ready.")
                return True
            print(".", end="", flush=True)
            _time.sleep(0.5)
        print(" timeout (interface may still be initialising).")
        return False

    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"[network_setup] ERROR: Could not authorize or apply selected vehicle network settings: {exc}")
        return False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def ensure_gcs_ip(auto: bool = True) -> bool:
    """
    Detect the host OS, find the interface that answers at the MikroTik
    ground bridge IP using ARP, then assign the selected profile's GCS address.

    Args:
        auto: If True (default), apply the IP configuration using sudo and
              perform antenna discovery. If False, print the IP command (dry-run).

    Returns:
        True if the antenna interface was found and the GCS IP is configured.
    """
    os_name = platform.system()
    print(f"[network_setup] Host OS detected: {os_name}")

    if os_name == "Linux":
        ip_ok = setup_linux(auto=auto)
    elif os_name == "Darwin":
        ip_ok = setup_macos(auto=auto)
    else:
        print(f"[network_setup] WARNING: Unsupported OS '{os_name}'.")
        print(f"                Please manually set a static IP of {current_profile().gcs_ip}/{current_profile().gcs_prefix} on your USB Ethernet adapter.")
        return False

    return ip_ok


def mavlink_connection_string() -> str:
    """Return the MAVLink UDP listen string for this GCS."""
    return current_profile().mavlink_connection


# ---------------------------------------------------------------------------
# Standalone entry point
# ---------------------------------------------------------------------------

def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Configure static GCS IP for the selected Blue Robotics boat.")
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Print the required commands without executing them."
    )
    args = parser.parse_args()

    ok = ensure_gcs_ip(auto=not args.dry_run)

    if ok:
        print(f"\n[network_setup] GCS IP ready  : {current_profile().gcs_ip}")
        print(f"[network_setup] MAVLink string : {current_profile().mavlink_connection}")
    else:
        print("\n[network_setup] IP configuration failed or skipped.")
        sys.exit(1)


if __name__ == "__main__":
    main()
