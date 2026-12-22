"""Extract public SDK definitions without importing vehicle code or connecting to hardware."""

import ast
import json
from pathlib import Path
from textwrap import dedent

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = {
    "Heron & BlueBoat": "boats/bluerobotics/backend/sdk/client.py",
    "Surveyor": "boats/surveyor/backend/sdk/client.py",
}
PREFIXES = {"MissionControl": "mc", "Control": "drive", "Routes": "mc.routes",
            "Mission": "mission", "Run": "run"}


def extract():
    groups = {}
    files = []

    def add(group, name, node, platform):
        start = min([node.lineno] + [item.lineno for item in node.decorator_list])
        if isinstance(node, ast.ClassDef):
            params = [ast.unparse(field) for field in node.body if isinstance(field, ast.AnnAssign)]
            args = ", ".join(params)
        else:
            params = node.args
            if params.args and params.args[0].arg in ("self", "cls"):
                params.args.pop(0)
            args = ast.unparse(params)
        methods = groups.setdefault(group, {})
        methods.setdefault(name, []).append({
            "name": name, "platform": platform, "signature": f"{name}({args})",
            "doc": ast.get_docstring(node) or "", "file": path, "line": start,
            "source": dedent("\n".join(lines[start - 1:node.end_lineno])),
        })

    for platform, path in [("All boats", "backend/sdk.py"), ("All boats", "boats/bluerobotics/backend/models.py"),
                           *CLIENTS.items(), ("ROS", "backend/ros/recording.py")]:
        files.append(path)
        source = (ROOT / path).read_text(encoding="utf-8")
        lines = source.splitlines()
        for cls in ast.parse(source, filename=path).body:
            if platform == "ROS" and isinstance(cls, ast.FunctionDef) and cls.name == "record":
                add("recording", "record", cls, platform)
            if not isinstance(cls, ast.ClassDef):
                continue
            if cls.name == "Waypoint":
                add("connection", "Waypoint", cls, platform)
            if cls.name not in PREFIXES:
                continue
            for method in cls.body:
                if not isinstance(method, ast.FunctionDef) or method.name.startswith("_"):
                    continue
                if platform == "All boats" and method.name == "connect":
                    add("connection", f"{cls.name}.{method.name}", method, platform)
                elif method.name not in ("connect", "from_ros"):
                    group = cls.name if platform == "All boats" else "Native" + cls.name
                    add(group, f"{PREFIXES[cls.name]}.{method.name}", method, platform)
    return {"files": files, "groups": groups}


if __name__ == "__main__":
    print(json.dumps(extract()))
