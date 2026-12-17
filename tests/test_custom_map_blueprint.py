"""Keep prototype opt-in, selection filters, and camera identity consistent."""
import os
import unittest
from unittest.mock import patch
import rerun.blueprint as rrb
from boats.bluerobotics.visualization.blueprint import blueprint
from boats.bluerobotics.visualization.schema import field_catalog


class CustomMapBlueprintTests(unittest.TestCase):
    def test_default_layout_has_no_image_view(self):
        layout = blueprint(catalog=[], visible_fields=[]).root_container
        self.assertIn(layout.contents[0].class_identifier, {'Map', 'FiuMap'})
        self.assertEqual([view.class_identifier for view in layout.contents[1:]], ['StateTimeline'])

    def map_view(self, flag, **kwargs):
        with patch.dict(os.environ, {"MISSION_CONTROL_CUSTOM_MAP": flag}):
            main = blueprint(**kwargs).root_container.contents[0]
            return main.contents[0] if isinstance(main, rrb.Horizontal) else main

    def test_charts_stack_right_of_map_above_activity(self):
        for preset in ("fields", "controls", "state_changes", "states", "activity"):
            with self.subTest(preset=preset):
                layout = blueprint(preset=preset).root_container
                self.assertIsInstance(layout, rrb.Vertical)
                main, activity = layout.contents
                self.assertIsInstance(main, rrb.Horizontal)
                self.assertIn(main.contents[0].class_identifier, {"Map", "FiuMap"})
                self.assertIsInstance(main.contents[1], rrb.Vertical)
                self.assertTrue(main.contents[1].contents)
                self.assertEqual(activity.class_identifier, "StateTimeline")
                self.assertEqual(activity.name, "Activity & state changes")

    def test_prototype_is_opt_in_and_avoids_existing_map_state(self):
        normal = self.map_view("0")
        custom = self.map_view("1")
        self.assertEqual(normal.class_identifier, "Map")
        self.assertEqual(custom.class_identifier, "FiuMap")
        self.assertNotEqual(normal.id, custom.id)
        self.assertEqual(normal.origin, custom.origin)
        self.assertEqual(normal.contents, custom.contents)

    def test_layer_filters_preserve_camera_and_base_geometry(self):
        catalog = field_catalog({"/sensor": {"temperature"}}, geographic={("/sensor", "temperature")})
        field = next(f for f in catalog if f.get("map_path"))
        hidden = self.map_view("1", catalog=catalog, visible_fields=[])
        shown = self.map_view("1", catalog=catalog, visible_fields=[field["id"]])
        self.assertEqual(hidden.id, shown.id)
        self.assertEqual(hidden.class_identifier, shown.class_identifier)
        self.assertIn("/geo/vehicle/**", hidden.contents)
        self.assertIn("/geo/route/**", hidden.contents)
        self.assertNotIn(field["map_path"] + "/**", hidden.contents)
        self.assertIn(field["map_path"] + "/**", shown.contents)
