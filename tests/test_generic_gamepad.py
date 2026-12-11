"""Generic controller discovery, HID layouts, and neutral disconnect recovery."""
import ctypes as ct
import queue
import unittest
from unittest.mock import Mock, patch

from boats.bluerobotics.backend.input.hid_gamepad import HIDGamepad
from boats.bluerobotics.backend.input.joystick import JoystickReader
from boats.bluerobotics.backend.input.macos_gamepad import _GameController


DUAL_STICK = bytes.fromhex('05010905a101150026ff007508950409300931093309348102c0')


class GenericGamepadTests(unittest.TestCase):
    def test_unsigned_axes_and_neutral_use_descriptor_range(self):
        decoder = HIDGamepad(DUAL_STICK)
        self.assertEqual(decoder.decode([128] * 4)[0], dict.fromkeys(decoder.axes, 0.0))
        positions, raw = decoder.decode([0, 255, 255, 0])
        self.assertEqual(positions, dict(left_x=-1., left_y=-1., right_x=1., right_y=1.))
        self.assertEqual(raw, [0, 255, 255, 0])

    def test_signed_16bit_axes_with_report_id_and_button_padding(self):
        descriptor = bytes.fromhex(
            '05010905a1018507'
            '05091901290815002501750195088102'
            '050116008026ff7f7510950409300931093209358102c0')
        decoder = HIDGamepad(descriptor)
        report = b'\x07\xff' + b''.join(value.to_bytes(2, 'little', signed=True)
                                       for value in (-32768, 32767, 0, -32768))
        self.assertEqual(decoder.decode(report)[0],
                         dict(left_x=-1., left_y=-1., right_x=0., right_y=1.))
        self.assertIsNone(decoder.decode(report[:-1]))
        self.assertIsNone(decoder.decode(b'\x08' + report[1:]))

    def test_non_byte_aligned_axes_and_usage_range(self):
        decoder = HIDGamepad(bytes.fromhex(
            '05010904a101750395018101150026ff03750a9502193029318102c0'))
        positions, raw = decoder.decode(((1023 << 3) | (512 << 13)).to_bytes(3, 'little'))
        self.assertEqual(positions, dict(left_x=1., left_y=0., right_x=1., right_y=0.))
        self.assertEqual(raw, [1023, 512, 1023, 512])

    def test_multiple_report_ids_wait_for_complete_stick_state(self):
        decoder = HIDGamepad(bytes.fromhex(
            '05010905a101150026ff0075089502'
            '85010930093181028502093309348102c0'))
        self.assertIsNone(decoder.decode([1, 128, 128]))
        self.assertIsNone(decoder.decode([3, 0, 0]))
        self.assertEqual(decoder.decode([2, 128, 128])[0], dict.fromkeys(decoder.axes, 0.))

    def test_six_axis_pad_does_not_use_trigger_axes_as_right_stick(self):
        decoder = HIDGamepad(bytes.fromhex(
            '05010905a101150026ff00750895060930093109320935093309348102c0'))
        positions, _ = decoder.decode([128, 128, 255, 128, 0, 0])
        self.assertEqual(positions, dict(left_x=0., left_y=0., right_x=1., right_y=0.))

    def test_relative_mouse_axes_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'No absolute'):
            HIDGamepad(bytes.fromhex('05010902a1011581257f75089502093009318106c0'))
        with self.assertRaises(ValueError):
            HIDGamepad(bytes.fromhex('05010905a10126ff'))

    def test_any_vendor_is_detected_and_unreadable_devices_are_skipped(self):
        reader = JoystickReader(queue.Queue(maxsize=1))
        blocked, pad = Mock(), Mock()
        blocked.open_path.side_effect = OSError('busy')
        pad.get_report_descriptor.return_value = DUAL_STICK
        def read(*args):
            reader.running = False
            return [128, 0, 255, 128]
        pad.read.side_effect = read
        devices = [dict(usage_page=1, usage=6, path=b'keyboard'),
                   dict(usage_page=1, usage=5, path=b'blocked'),
                   dict(usage_page=1, usage=4, path=b'generic', vendor_id=0x1234)]
        hid = Mock()
        hid.enumerate.return_value = devices
        hid.device.side_effect = [blocked, pad]
        with patch('boats.bluerobotics.backend.input.joystick.hid', hid, create=True), \
             patch('boats.bluerobotics.backend.input.joystick._HID_AVAILABLE', True):
            reader._run_hid()
        self.assertEqual(reader.error, '')
        self.assertEqual(reader.output_queue.get_nowait()[:3], (1000, 1000, 'GAMEPAD'))
        pad.open_path.assert_called_once_with(b'generic')
        blocked.close.assert_called_once()
        pad.close.assert_called_once()

    def test_rescans_after_startup_and_neutral_disconnect(self):
        reader = JoystickReader(queue.Queue(maxsize=1))
        attempts = []
        def scan():
            attempts.append(True)
            reader._publish((0, 0, 'NO JOYSTICK'))
            if len(attempts) == 1:
                raise OSError('Controller disconnected')
            reader.running = False
        with patch('boats.bluerobotics.backend.input.joystick.sys.platform', 'linux'), \
             patch.object(reader, '_run_hid', side_effect=scan), \
             patch('boats.bluerobotics.backend.input.joystick.time.sleep'):
            reader.run()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(reader.output_queue.get_nowait(), (0, 0, 'NO JOYSTICK'))

    def test_apple_discovery_accepts_non_xbox_extended_gamepad(self):
        controller = _GameController.__new__(_GameController)
        controller._class, controller._mode = 1, None
        controller.cf = Mock()
        controller._pool = Mock(return_value=10)
        calls = []
        def send(obj, selector, result=ct.c_void_p, *args):
            calls.append(selector)
            return {'controllers': 2, 'count': 1, 'objectAtIndex:': 3,
                    'extendedGamepad': 4, 'retain': 3, 'vendorName': 5,
                    'UTF8String': b'DualSense Wireless Controller'}.get(selector)
        controller._send = send
        self.assertTrue(controller.open(timeout=0))
        self.assertEqual(controller.name, 'DualSense Wireless Controller')
        self.assertNotIn('isKindOfClass:', calls)

    def test_apple_helper_failure_falls_back_to_hid(self):
        reader = JoystickReader(queue.Queue(maxsize=1))
        device = Mock()
        device.open.side_effect = OSError('helper unavailable')
        with patch('boats.bluerobotics.backend.input.joystick.sys.platform', 'darwin'), \
             patch('boats.bluerobotics.backend.input.macos_gamepad.MacOSGameController', return_value=device), \
             patch.object(reader, '_run_hid', side_effect=lambda: setattr(reader, 'running', False)) as hid:
            reader.run()
        hid.assert_called_once()
        device.close.assert_called_once()
        self.assertEqual(reader.output_queue.get_nowait(), (0, 0, 'NO JOYSTICK'))
