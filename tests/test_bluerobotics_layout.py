"""The shared implementation is the only code package for both boat profiles."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import unittest

from backend.paths import ROOT
from boats.bluerobotics.profile import load_profile


class BlueRoboticsLayoutTests(unittest.TestCase):
    def test_boat_folders_contain_only_settings_and_documentation(self):
        for boat in ('heron', 'blueboat'):
            with self.subTest(boat=boat):
                directory = ROOT / 'boats' / boat
                self.assertEqual([p.name for p in directory.iterdir() if p.is_dir()], ['settings'])
                self.assertTrue(all(p.suffix == '.md' for p in directory.iterdir() if p.is_file()))
                self.assertEqual(list((directory / 'settings').rglob('*.py')), [])
                self.assertIsNone(importlib.util.find_spec(f'boats.{boat}.backend'))
                self.assertIsNone(importlib.util.find_spec(f'boats.{boat}.paths'))

    def test_boats_have_independent_resource_roots(self):
        heron, blueboat = (load_profile(name) for name in ('heron', 'blueboat'))
        self.assertNotEqual(heron.config_directory, blueboat.config_directory)
        for profile in (heron, blueboat):
            self.assertEqual(profile.config_directory, ROOT / 'boats' / profile.name / 'settings')
            self.assertTrue((profile.config_directory / 'fiu_lake.geojson').is_file())
            self.assertTrue((profile.config_directory / 'experiments/corridor.json').is_file())

    def test_shared_imports_and_experiments_resolve_for_each_profile(self):
        script = '''
from boats.bluerobotics.profile import current_profile
from boats.bluerobotics.paths import CONFIG, data_directory
from boats.bluerobotics.backend.bridge import __main__, standalone
from boats.bluerobotics.backend.sdk import MissionControl, Waypoint
from boats.bluerobotics.backend.batch import discover
from boats.bluerobotics.experiments.motion import _common
from backend.paths import ROOT
assert CONFIG == current_profile().config_directory
assert data_directory().parent.name == 'state'
assert _common.CONFIG['start']
assert len(discover([ROOT / 'boats/bluerobotics/experiments/motion'])) == 10
'''
        for boat in ('heron', 'blueboat'):
            with self.subTest(boat=boat):
                env = dict(os.environ, MISSION_CONTROL_VEHICLE_PROFILE=boat)
                result = subprocess.run([sys.executable, '-c', script], cwd=ROOT,
                                        env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
