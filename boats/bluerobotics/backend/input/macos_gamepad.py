"""Read game controllers owned by Apple's GameController driver, without PyObjC.

GameController supplies normalized stick values (including upward-positive Y).
The Python backend is a separate process from the native window, so it needs
background events even while Mission Control's window has focus.
"""
from __future__ import annotations

import ctypes as ct
import time
import json
import select
import subprocess
import sys


class _GameController:
    def __init__(self):
        self.objc = ct.CDLL('/usr/lib/libobjc.A.dylib')
        self.framework = ct.CDLL('/System/Library/Frameworks/GameController.framework/GameController')
        self.cf = ct.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        self.objc.objc_getClass.argtypes = [ct.c_char_p]
        self.objc.objc_getClass.restype = ct.c_void_p
        self.objc.sel_registerName.argtypes = [ct.c_char_p]
        self.objc.sel_registerName.restype = ct.c_void_p
        self._address = ct.cast(self.objc.objc_msgSend, ct.c_void_p).value
        self._methods = {}
        self.cf.CFRunLoopRunInMode.argtypes = [ct.c_void_p, ct.c_double, ct.c_bool]
        self.cf.CFRunLoopRunInMode.restype = ct.c_int32
        self._mode = ct.c_void_p.in_dll(self.cf, 'kCFRunLoopDefaultMode')
        self.controller = None
        self.name = 'Game controller'
        self._class = self.objc.objc_getClass(b'GCController')
        self._send(self._class, 'setShouldMonitorBackgroundEvents:', None, ct.c_bool(True))

    def _send(self, obj, selector, result=ct.c_void_p, *args):
        key = (selector, result, tuple(type(arg) for arg in args))
        if key not in self._methods:
            function = ct.CFUNCTYPE(result, ct.c_void_p, ct.c_void_p, *key[2])(self._address)
            self._methods[key] = function, self.objc.sel_registerName(selector.encode())
        function, sel = self._methods[key]
        return function(obj, sel, *args)

    def _pool(self):
        return self._send(self._send(self.objc.objc_getClass(b'NSAutoreleasePool'), 'alloc'), 'init')

    def open(self, timeout=1.0):
        deadline = time.monotonic() + timeout
        while True:
            pool = self._pool()
            try:
                self.cf.CFRunLoopRunInMode(self._mode, 0.008, False)
                controllers = self._send(self._class, 'controllers')
                for index in range(self._send(controllers, 'count', ct.c_ulong)):
                    controller = self._send(controllers, 'objectAtIndex:', ct.c_void_p, ct.c_ulong(index))
                    pad = self._send(controller, 'extendedGamepad')
                    if pad:
                        self.controller = self._send(controller, 'retain')
                        name = self._send(controller, 'vendorName')
                        if name:
                            self.name = self._send(name, 'UTF8String', ct.c_char_p).decode('utf-8', errors='replace')
                        return True
            finally:
                self._send(pool, 'drain', None)
            if time.monotonic() >= deadline:
                return False

    def read_positions(self):
        pool = self._pool()
        try:
            self.cf.CFRunLoopRunInMode(self._mode, 0.008, False)
            controllers = self._send(self._class, 'controllers')
            if not self.controller or not self._send(controllers, 'containsObject:', ct.c_bool, ct.c_void_p(self.controller)):
                raise OSError('Game controller disconnected')
            pad = self._send(self.controller, 'extendedGamepad')
            positions = {}
            for side in ('left', 'right'):
                stick = self._send(pad, side + 'Thumbstick')
                for axis in ('x', 'y'):
                    value = self._send(self._send(stick, axis + 'Axis'), 'value', ct.c_float)
                    positions[f'{side}_{axis}'] = max(-1.0, min(1.0, float(value)))
            return positions
        finally:
            self._send(pool, 'drain', None)

    def close(self):
        if self.controller:
            self._send(self.controller, 'release', None)
            self.controller = None


class MacOSGameController:
    """Keep Apple's discovery/event loop on a main thread in a read-only helper."""

    name = 'Game controller'

    def __init__(self):
        self.process = None

    def _receive(self, timeout):
        if not select.select([self.process.stdout], [], [], timeout)[0]:
            raise OSError('Gamepad input helper timed out')
        line = self.process.stdout.readline()
        if not line:
            raise OSError('Game controller disconnected or input helper stopped')
        message = json.loads(line)
        if 'error' in message:
            raise OSError(message['error'])
        return message

    def open(self, timeout=1.0):
        self.process = subprocess.Popen(
            [sys.executable, '-u', '-m', __name__, str(timeout)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        message = self._receive(timeout + 3.0)
        self.name = message.get('name', self.name)
        return message['connected']

    def read_positions(self):
        return self._receive(0.4)['positions']

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()
            self.process = None


def _main():
    controller = _GameController()
    try:
        connected = controller.open(float(sys.argv[1]))
        print(json.dumps({'connected': connected, 'name': controller.name}), flush=True)
        if connected:
            while True:
                print(json.dumps({'positions': controller.read_positions()}), flush=True)
                time.sleep(0.008)
    except Exception as exc:
        print(json.dumps({'error': str(exc)}), flush=True)
    finally:
        controller.close()


if __name__ == '__main__':
    _main()
