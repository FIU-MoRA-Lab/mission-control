"""Host Ethernet discovery and native macOS authorization shared by boats."""
import json
import shlex


def run_admin_macos(cmd, *, run):
    """Let macOS collect administrator credentials; never handle the password."""
    script = f"do shell script {json.dumps(shlex.join(cmd))} with administrator privileges"
    return run(["osascript", "-e", script], check=True)


def saved_macos_adapter(mac, *, run):
    """Resolve the saved adapter by MAC, including renamed network services."""
    ports = run(["networksetup", "-listallhardwareports"]).stdout
    device = None
    for block in ports.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if fields.get("Ethernet Address", "").lower() == mac.lower():
            device = fields.get("Device")
            break
    if not device or "status: active" not in run(["ifconfig", device]).stdout:
        return None, None
    order = run(["networksetup", "-listnetworkserviceorder"]).stdout
    service = None
    for line in order.splitlines():
        if line.startswith("(") and ") " in line and "Hardware Port:" not in line:
            service = line.split(") ", 1)[1].strip()
        elif f"Device: {device})" in line and service:
            return device, service
    return None, None
def has_macos_address(iface, address, netmask, *, run):
    for line in run(["ifconfig", iface]).stdout.splitlines():
        fields = line.split()
        if len(fields) >= 4 and fields[:3] == ["inet", address, "netmask"]:
            expected_hex = "0x" + "".join(f"{int(part):02x}" for part in netmask.split("."))
            return fields[3].lower() in (expected_hex, netmask)
    return False
