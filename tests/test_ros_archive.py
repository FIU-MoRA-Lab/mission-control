from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from mcap.reader import make_reader
from pymavlink.dialects.v20 import ardupilotmega as mav
from backend.ros.archive import Archive, serve_files
from backend.ros.download import download
from boats.bluerobotics.backend.logger.records import mavlink_record


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.msg = mav.MAVLink_heartbeat_message(10, 3, 0, 0, 4, 3)

    def test_download(self):
        root = self.root
        dest = root / 'local'

        class Transport:
            def request(self, path, body=None):
                if path == '/sdk/state':
                    return dict(mavlink_archive=archive.status())
                if body['action'] == 'mavlink_rotate':
                    return archive.rotate()
                return serve_files(root, body)

        with Archive(root) as archive:
            archive.capture(SimpleNamespace(topic='/sensors/temp'))
            for direction in ('rx', 'tx'):
                archive.capture(mavlink_record(self.msg, direction=direction))
            for n in (1, 0):
                result = download(Transport(), dest, lambda _: None, threading.Event())
                self.assertIn(f'{n} new', result)
        path, = dest.glob('*.mcap')
        with path.open('rb') as stream:
            topics = [ch.topic for _, ch, _ in make_reader(stream).iter_messages()]
        self.assertCountEqual(topics, ['/mavlink/HEARTBEAT', '/commands/HEARTBEAT'])
        self.assertTrue((root / path.name).exists())
        with self.assertRaises(ValueError):
            serve_files(root, dict(operation='mavlink_read', name='../bags/a', offset=0))

    def test_reserve(self):
        with patch('backend.ros.archive.shutil.disk_usage', return_value=SimpleNamespace(free=1)):
            with Archive(self.root) as archive:
                archive.capture(mavlink_record(self.msg))
        self.assertEqual(archive.dropped, 1)
        self.assertIn('2 GiB', archive.error)
