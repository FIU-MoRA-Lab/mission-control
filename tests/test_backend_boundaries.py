"""Keep SDK/models importable without loading backend execution or hardware."""
import ast
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'boats/bluerobotics/backend'
PREFIX = 'boats.bluerobotics.backend.'


def imports(path):
    module = '.'.join(path.relative_to(ROOT).with_suffix('').parts)
    package = module.rsplit('.', 1)[0]
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = '.' * node.level + (node.module or '')
            yield importlib.util.resolve_name(name, package) if node.level else name


class BackendBoundaryTests(unittest.TestCase):
    def test_package_dependencies_point_toward_models_and_vehicle(self):
        forbidden = {
            'models': {'sdk', 'execution', 'vehicle', 'application', 'bridge', 'logger', 'mavlink'},
            'sdk': {'execution', 'vehicle', 'application', 'bridge', 'logger', 'mavlink'},
            'vehicle': {'sdk', 'execution', 'application', 'bridge'},
            'execution': {'sdk', 'application', 'bridge'},
            'application': {'sdk', 'bridge'},
        }
        for package, blocked in forbidden.items():
            for path in ([BASE/'models.py'] if package == 'models' else (BASE/package).glob('*.py')):
                for name in imports(path):
                    self.assertFalse(name.startswith('boats.bluerobotics.experiments'), str(path))
                    if name.startswith(PREFIX):
                        dependency = name.removeprefix(PREFIX).split('.')[0]
                        with self.subTest(path=path.relative_to(ROOT), dependency=name):
                            self.assertNotIn(dependency, blocked)

    def test_sdk_import_does_not_load_execution_hardware_or_rerun(self):
        script = '''
import sys
from boats.bluerobotics.backend.sdk import MissionControl, Waypoint, Leg
import boats.bluerobotics.backend.sdk as sdk
assert sdk.__all__ == ["MissionControl", "Waypoint", "Leg"]
assert not any(hasattr(sdk, name) for name in ("Plan", "LinearThrottleRamp", "ConstantThrottle", "Linear", "Constant"))
from boats.bluerobotics.backend.models import Waypoint as SharedWaypoint
assert SharedWaypoint is Waypoint
assert Waypoint(0, 0).lat == 0
blocked = ('boats.bluerobotics.backend.execution', 'boats.bluerobotics.backend.vehicle',
           'boats.bluerobotics.backend.application', 'boats.bluerobotics.backend.bridge',
           'pymavlink', 'rerun')
assert not [name for name in sys.modules if any(name == item or name.startswith(item + '.') for item in blocked)]
'''
        result = subprocess.run([sys.executable, '-c', script], cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_execution_does_not_reach_into_application_runtime(self):
        for path in (BASE/'execution').glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Attribute):
                    with self.subTest(path=path.name, line=node.lineno):
                        self.assertNotEqual(node.attr, 'runtime')
                        if isinstance(node.value, ast.Name) and node.value.id == 'c':
                            self.assertFalse(node.attr.startswith('_'), 'Execution must use public vehicle capabilities')


if __name__ == '__main__': unittest.main()
