"""Xbox input preserves the shared control contract and fails neutral."""
import queue
import unittest
from unittest.mock import Mock, patch

from boats.bluerobotics.backend.input.joystick import JoystickReader


class XboxInputTests(unittest.TestCase):
    def reader(self, positions):
        shown = []
        reader = JoystickReader(queue.Queue(maxsize=1), lambda *sample: shown.append(sample))
        device = Mock(name='Xbox device')
        device.name = 'Xbox Controller'
        device.open.return_value = True
        def read():
            reader.running = False
            return positions
        device.read_positions.side_effect = read
        return reader, device, shown

    def test_mapping_positions_and_recording_timestamp(self):
        positions = dict(left_x=-1.0, left_y=1.0, right_x=-1.0, right_y=1.0)
        reader, device, shown = self.reader(positions)
        with patch('boats.bluerobotics.backend.input.joystick.sys.platform', 'darwin'), \
             patch('boats.bluerobotics.backend.input.macos_gamepad.MacOSGameController', return_value=device):
            reader.run()
        sample = reader.output_queue.get_nowait()
        self.assertEqual(sample[:3], (1000, -1000, 'GAMEPAD'))
        self.assertEqual(sample[3], positions)
        self.assertEqual(sample[4], [-1., 1., -1., 1.])
        self.assertGreater(sample[5], 0)
        self.assertIn(sample, shown)
        device.close.assert_called_once()

    def test_calibration_pauses_driving_but_keeps_physical_positions(self):
        positions = dict(left_x=1., left_y=1., right_x=1., right_y=1.)
        reader, device, shown = self.reader(positions)
        reader.calibration.request()
        with patch('boats.bluerobotics.backend.input.macos_gamepad.MacOSGameController', return_value=device):
            self.assertTrue(reader._run_macos_gamepad())
        sample = reader.output_queue.get_nowait()
        self.assertEqual(sample[:2], (0, 0))
        self.assertEqual(sample[3], positions)

    def test_disconnect_publishes_neutral_and_closes(self):
        reader, device, shown = self.reader({})
        def disconnect():
            reader.running = False
            raise OSError('Controller disconnected')
        device.read_positions.side_effect = disconnect
        with patch('boats.bluerobotics.backend.input.joystick.sys.platform', 'darwin'), \
             patch('boats.bluerobotics.backend.input.macos_gamepad.MacOSGameController', return_value=device):
            reader.run()
        self.assertEqual(reader.output_queue.get_nowait(), (0, 0, 'NO JOYSTICK'))
        self.assertIn('disconnected', reader.error)
        device.close.assert_called_once()

    def test_no_xbox_preserves_logitech_reader(self):
        reader, device, shown = self.reader({})
        device.open.return_value = False
        with patch('boats.bluerobotics.backend.input.joystick.sys.platform', 'darwin'), \
             patch('boats.bluerobotics.backend.input.macos_gamepad.MacOSGameController', return_value=device), \
             patch.object(reader, '_run_hid') as hid:
            hid.side_effect = lambda: setattr(reader, 'running', False)
            reader.run()
        hid.assert_called_once()
        device.close.assert_called_once()

    def test_other_platforms_use_hid_without_loading_apple_framework(self):
        reader = JoystickReader(queue.Queue())
        with patch('boats.bluerobotics.backend.input.joystick.sys.platform', 'linux'), \
             patch.object(reader, '_run_hid') as hid, patch.object(reader, '_run_macos_gamepad') as xbox:
            hid.side_effect = lambda: setattr(reader, 'running', False)
            reader.run()
        hid.assert_called_once()
        xbox.assert_not_called()
