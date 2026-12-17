"""Prepare a reviewable Mac/Pi deployment bundle without accessing the Pi.

All private assets go into the ignored state/fleet directory. No login passwords
are stored. Installing services and enrolling the restricted SSH key are separate
deployment actions, performed after reaching the intended host.
"""
import argparse
import json
from pathlib import Path
import plistlib
import secrets
import subprocess
import sys
import tarfile


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True, help="Pi SSH address, including %%interface for link-local IPv6")
    parser.add_argument("--user", default="diana")
    parser.add_argument("--remote-root", default="/home/diana/mission-fleet")
    parser.add_argument("--output", default="state/fleet")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[2]
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    output.chmod(0o700)
    remote = Path(args.remote_root)
    if not remote.is_absolute() or any(c.isspace() for c in str(remote)):
        parser.error("remote-root must be an absolute path without whitespace")
    key = output / "fleet.key"
    if not key.exists():
        with key.open("xb") as handle:
            key.chmod(0o600)
            handle.write(secrets.token_bytes(32))
    private = output / "pi_tunnel_ed25519"
    if not private.exists():
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "mission-fleet-tunnel",
                        "-f", str(private)], check=True)
    public = private.with_suffix(".pub").read_text().strip()
    restricted = 'command="/bin/false",restrict,port-forwarding,permitopen="127.0.0.1:7447" ' + public
    (output / "pi-authorized-key.txt").write_text(restricted + "\n")
    common = dict(key_file="fleet.key", peers=["gcs", "pi", "relay"], interval=2,
                  bytes_per_second=16384, page_bytes=32768, quota_bytes=1024**3)
    pi = dict(common, node="pi", database="pi.sqlite", listen=["tcp/127.0.0.1:7447"], connect=[],
              destination="gcs", sensors=[dict(id="pi_health_v1",
                  command=[str(remote / ".venv/bin/python"), "-m", "backend.fleet.pi_health", "--rate", "0.2"],
                  metadata=dict(schema="pi_health.v1", units=dict(cpu_temperature_c="degC", uptime_s="s")))])
    mac = dict(common, node="gcs", database="gcs.sqlite", listen=["tcp/127.0.0.1:7448"],
               connect=["tcp/127.0.0.1:17447"])
    for name, data in (("pi.json", pi), ("mac.json", mac)):
        (output / name).write_text(json.dumps(data, indent=2) + "\n")
    ssh = ["/usr/bin/ssh", "-F", "/dev/null", "-N", "-T", "-o", "BatchMode=yes",
           "-o", "IdentitiesOnly=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=10",
           "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3", "-o", "StrictHostKeyChecking=yes",
           "-o", "UserKnownHostsFile=" + str(output / "known_hosts"), "-i", str(private),
           "-L", "127.0.0.1:17447:127.0.0.1:7447", args.user + "@" + args.host]
    deployment = dict(ssh_argv=ssh, node_config=str(output / "mac.json"))
    (output / "deployment.json").write_text(json.dumps(deployment, indent=2) + "\n")
    service = f"""[Unit]
Description=Mission Control durable fleet sensor node
After=network.target

[Service]
Type=simple
WorkingDirectory={remote}
ExecStart={remote}/.venv/bin/python -m backend.fleet --config {remote}/pi.json run
Restart=on-failure
RestartSec=5
UMask=0077

[Install]
WantedBy=default.target
"""
    (output / "mission-fleet.service").write_text(service)
    plist = dict(Label="org.missioncontrol.fleet", ProgramArguments=[sys.executable, "-m", "backend.fleet.supervise",
                 "--deployment", str(output / "deployment.json")], WorkingDirectory=str(root),
                 RunAtLoad=True, KeepAlive=True, ThrottleInterval=10,
                 StandardOutPath=str(output / "mac.stdout.log"), StandardErrorPath=str(output / "mac.stderr.log"))
    with (output / "org.missioncontrol.fleet.plist").open("wb") as handle:
        plistlib.dump(plist, handle)
    with tarfile.open(output / "pi-code.tar.gz", "w:gz") as archive:
        paths = [root / "backend/__init__.py", *sorted((root / "backend/fleet").glob("*.py")),
                 root / "backend/fleet/README.md", root / "backend/fleet/REFERENCE.md", root / "backend/fleet/fleet.example.json",
                 root / "boats/__init__.py", root / "boats/bluerobotics/__init__.py",
                 root / "boats/bluerobotics/backend/__init__.py", root / "boats/bluerobotics/backend/logger/__init__.py",
                 root / "boats/bluerobotics/backend/logger/records.py",
                 root / "boats/bluerobotics/backend/sensors/__init__.py", root / "boats/bluerobotics/backend/sensors/runtime.py"]
        for path in paths:
            archive.add(path, arcname=str(path.relative_to(root)), recursive=False)
    print(json.dumps(dict(output=str(output), remote_root=str(remote), node="pi", source="real CPU temperature and uptime",
                          archive="pi-code.tar.gz", enrollment_key="pi-authorized-key.txt")))


if __name__ == "__main__":
    main()
