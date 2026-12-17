"""Stdlib-only bootstrap, sent to the target's Python over SSH by deploy.py."""
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import time
import uuid

MAX_BUNDLE = 256 * 1024**2


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex)
    try:
        with temporary.open("xb") as handle:
            temporary.chmod(0o600)
            handle.write(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def unpack(payload):
    files, total = {}, 0
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for item in archive:
            path = PurePosixPath(item.name)
            allowed = item.name in {"node.json", "fleet.key", "manifest.json"} or path.parts[:1] in {("app",), ("wheels",)}
            if not allowed or path.is_absolute() or ".." in path.parts or not item.isfile() or item.name in files:
                raise ValueError("Unsafe or duplicate bundle entry")
            total += item.size
            if item.size < 0 or item.size > 128 * 1024**2 or total > MAX_BUNDLE:
                raise ValueError("Bundle exceeds installation size limit")
            files[item.name] = archive.extractfile(item).read(item.size + 1)
            if len(files[item.name]) != item.size:
                raise ValueError("Truncated bundle")
    manifest = json.loads(files["manifest.json"])
    config = json.loads(files["node.json"])
    release = hashlib.sha256(b"".join(name.encode() + b"\0" + hashlib.sha256(data).digest()
        for name, data in sorted(files.items()) if name != "manifest.json")).hexdigest()[:20]
    if manifest.get("release") != release or manifest.get("node") != config.get("node"):
        raise ValueError("Bundle content checksum mismatch")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", config["node"]) or len(files["fleet.key"]) != 32:
        raise ValueError("Invalid node identity or fleet key")
    if manifest.get("zenoh") != "1.10.2" or type(manifest.get("offline")) is not bool:
        raise ValueError("Unsupported dependency manifest")
    return files, manifest, config


def run(argv, *, cwd=None, check=True):
    result = subprocess.run([str(arg) for arg in argv], cwd=cwd, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=600)
    if check and result.returncode:
        raise RuntimeError(f"{Path(str(argv[0])).name} failed: {result.stdout[-4000:]}")
    return result


class Service:
    def __init__(self, root, node):
        self.root = root
        self.name = "mission-fleet-" + node + "-" + hashlib.sha256(str(root).encode()).hexdigest()[:8]
        self.mac = sys.platform == "darwin"
        self.domain = f"gui/{os.getuid()}"
        if self.mac:
            self.path = Path.home() / "Library/LaunchAgents" / (self.name + ".plist")
        else:
            self.path = Path.home() / ".config/systemd/user" / (self.name + ".service")

    def write(self):
        current = self.root / "current"
        python = current / ".venv/bin/python"
        args = [str(python), "-m", "backend.fleet", "--config", str(current / "node.json"), "run"]
        if self.mac:
            content = plistlib.dumps(dict(Label=self.name, ProgramArguments=args,
                WorkingDirectory=str(current / "app"), RunAtLoad=True, KeepAlive=True, ThrottleInterval=10,
                StandardOutPath=str(self.root / "service.stdout.log"), StandardErrorPath=str(self.root / "service.stderr.log")))
        else:
            # Inventory rejects whitespace. Percent is systemd specifier syntax.
            quote = lambda value: '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'
            content = ("[Unit]\nDescription=Mission Control fleet messaging\nAfter=network.target\n\n[Service]\n"
                "Type=simple\nWorkingDirectory=" + str(current / "app").replace("%", "%%") + "\nExecStart=" + " ".join(quote(arg) for arg in args) +
                "\nRestart=on-failure\nRestartSec=5\nUMask=0077\n\n[Install]\nWantedBy=default.target\n").encode()
        atomic(self.path, content)

    def restart(self):
        if self.mac:
            run(["launchctl", "bootout", self.domain + "/" + self.name], check=False)
            # bootout may return before launchd has finished removing the job.
            # Immediate bootstrap can then fail with a transient EIO (exit 5).
            deadline = time.monotonic() + 10
            while True:
                result = run(["launchctl", "bootstrap", self.domain, self.path], check=False)
                if result.returncode == 0:
                    break
                if result.returncode != 5 or time.monotonic() >= deadline:
                    raise RuntimeError("launchctl bootstrap failed: " + result.stdout[-2000:])
                time.sleep(.5)
        else:
            run(["systemctl", "--user", "daemon-reload"])
            run(["systemctl", "--user", "enable", self.name])
            run(["systemctl", "--user", "restart", self.name])

    def active(self):
        if self.mac:
            result = run(["launchctl", "print", self.domain + "/" + self.name], check=False)
            return result.returncode == 0 and "state = running" in result.stdout
        return run(["systemctl", "--user", "is-active", "--quiet", self.name], check=False).returncode == 0

    def health(self):
        # Check sustained operation, not just successful service-manager submission.
        for _ in range(4):
            time.sleep(1)
            if not self.active():
                raise RuntimeError("Node service stopped during startup; inspect fleet logs")

    def stop(self):
        if self.mac:
            run(["launchctl", "bootout", self.domain + "/" + self.name], check=False)
            # Removing only this installer's plist prevents login autostart.
            self.path.unlink(missing_ok=True)
        else:
            run(["systemctl", "--user", "disable", "--now", self.name], check=False)

    def logs(self):
        if self.mac:
            for name in ("service.stdout.log", "service.stderr.log"):
                path = self.root / name
                if path.exists():
                    with path.open("rb") as handle:
                        handle.seek(max(0, path.stat().st_size - 16384))
                        print(handle.read().decode(errors="replace"))
        else:
            print(run(["journalctl", "--user", "-u", self.name, "-n", "60", "--no-pager"], check=False).stdout)


def switch(root, release):
    temporary = root / ("current-" + uuid.uuid4().hex)
    temporary.symlink_to(root / "releases" / release, target_is_directory=True)
    os.replace(temporary, root / "current")


def expanded_config(config, root, candidate):
    config = dict(config, database=str(root / "data/journal.sqlite"), key_file=str(root / "fleet.key"))
    sensors = []
    for sensor in config.get("sensors", []):
        command = [arg.replace("{python}", str(candidate / ".venv/bin/python"))
                   .replace("{release}", str(candidate / "app")) for arg in sensor["command"]]
        sensors.append(dict(sensor, command=command))
    config["sensors"] = sensors
    if config.get("transport") == "dtn7":
        config["dtn7"] = dict(config["dtn7"], binary=str(candidate / "app/bin/dtnd"),
                              workdir=str(root / "dtn7-store"))
    return config


def install(root, payload, *, runner=run, service_class=Service):
    files, manifest, config = unpack(payload)
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    key = root / "fleet.key"
    if key.exists() and key.read_bytes() != files["fleet.key"]:
        raise ValueError("Existing node uses a different fleet key; use the original deployment output/key")
    state_path = root / "installation.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    if state.get("node", config["node"]) != config["node"]:
        raise ValueError("This directory belongs to a different node")
    previous = state.get("release")
    release = manifest["release"]
    candidate = root / "releases" / release
    if not (candidate / ".complete").exists():
        if candidate.exists():
            if previous == release:
                raise ValueError("Active release is incomplete; refusing to overwrite it")
            shutil.rmtree(candidate)
        candidate.mkdir(parents=True)
        for name, data in files.items():
            if name.startswith(("app/", "wheels/")):
                atomic(candidate / name, data)
        runner([sys.executable, "-m", "venv", candidate / ".venv"])
        python = candidate / ".venv/bin/python"
        pip = [python, "-m", "pip", "install", "--disable-pip-version-check"]
        if manifest["offline"]:
            pip += ["--no-index", "--find-links", candidate / "wheels"]
        dtn = config.get("transport") == "dtn7"
        if dtn:
            (candidate / "app/bin/dtnd").chmod(0o700)
            runner([candidate / "app/bin/dtnd", "--version"])
        runner(pip + (["cbor2==5.6.5"] if dtn else ["eclipse-zenoh==" + manifest["zenoh"]]))
        atomic(candidate / "node.json", json.dumps(expanded_config(config, root, candidate), indent=2).encode())
        runner([python, "-c", ("import cbor2; " if dtn else "import zenoh; ") + "from backend.fleet.__main__ import load_config; "
                "from boats.bluerobotics.backend.sensors.runtime import SensorManager; "
                "import sys; c=load_config(sys.argv[1]); SensorManager({'sensors': c.get('sensors', [])}, lambda: None)",
                candidate / "node.json"], cwd=candidate / "app")
        atomic(candidate / ".complete", b"ok\n")
    if not key.exists():
        atomic(key, files["fleet.key"])
    key.chmod(0o600)
    service = service_class(root, config["node"])
    try:
        switch(root, release)
        service.write()
        service.restart()
        service.health()
    except BaseException:
        if previous:
            switch(root, previous)
            service.write()
            service.restart()
        else:
            service.stop()
            (root / "current").unlink(missing_ok=True)
        raise
    state = dict(node=config["node"], release=release,
                 previous=previous if previous != release else state.get("previous"), service=service.name)
    atomic(state_path, json.dumps(state, indent=2).encode())
    return dict(state, root=str(root), active=True)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] not in {"install", "status", "restart", "stop", "rollback", "logs"}:
        raise ValueError("Expected an action and an installation directory")
    if sys.version_info < (3, 13) or sys.platform not in {"darwin", "linux"}:
        raise RuntimeError("Fleet installation requires Python 3.13+ on Linux or macOS")
    action, directory = args
    root = Path(directory).expanduser()
    root = (root if root.is_absolute() else Path.home() / root).resolve()
    if any(c.isspace() for c in str(root)):
        raise ValueError("Install directory must not contain whitespace")
    if action != "install" and not (root / "installation.json").exists():
        print(json.dumps(dict(installed=False, root=str(root))))
        return 0 if action == "status" else 1
    root.mkdir(parents=True, exist_ok=True)
    with (root / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "install":
            payload = sys.stdin.buffer.read(MAX_BUNDLE + 1)
            if len(payload) > MAX_BUNDLE:
                raise ValueError("Bundle exceeds installation size limit")
            print(json.dumps(install(root, payload)))
            if sys.platform == "linux":
                print("Reboot/logout persistence requires user lingering: sudo loginctl enable-linger " + os.environ.get("USER", "<user>"))
            return 0
        state = json.loads((root / "installation.json").read_text())
        service = Service(root, state["node"])
        if action == "logs":
            service.logs()
        elif action == "stop":
            service.stop()
        elif action == "restart":
            service.write()
            service.restart()
            service.health()
        elif action == "rollback":
            previous = state.get("previous")
            if not previous or not (root / "releases" / previous / ".complete").exists():
                raise ValueError("No complete previous release is available")
            active = state["release"]
            try:
                switch(root, previous)
                service.write()
                service.restart()
                service.health()
            except BaseException:
                switch(root, active)
                service.restart()
                raise
            state.update(release=previous, previous=active)
            atomic(root / "installation.json", json.dumps(state, indent=2).encode())
        active = service.active()
        result = dict(state, installed=True, active=active)
        if action == "status":
            current = root / "current"
            status = run([current / ".venv/bin/python", "-m", "backend.fleet", "--config", current / "node.json", "status"],
                         cwd=current / "app", check=False)
            result["journal"] = json.loads(status.stdout) if status.returncode == 0 else {"error": status.stdout[-2000:]}
        print(json.dumps(result))
        return 0 if active or action in {"stop", "logs"} else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"Fleet deployment failed: {error}", file=sys.stderr)
        raise SystemExit(1)
