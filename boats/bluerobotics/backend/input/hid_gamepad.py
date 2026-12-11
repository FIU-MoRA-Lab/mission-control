"""Decode absolute joystick axes from USB HID report descriptors."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Axis:
    report: int
    offset: int
    size: int
    minimum: int
    maximum: int

    def read(self, payload):
        value = (int.from_bytes(payload, 'little') >> self.offset) & ((1 << self.size) - 1)
        if self.minimum < 0 and value & (1 << (self.size - 1)):
            value -= 1 << self.size
        # Integer midpoints keep 128 and 32768 neutral for unsigned axes.
        center = 0 if self.minimum < 0 < self.maximum else (self.minimum + self.maximum + 1) // 2
        span = center - self.minimum if value < center else self.maximum - center
        return max(-1.0, min(1.0, (value - center) / max(1, span))), value


class HIDGamepad:
    def __init__(self, descriptor):
        state = dict(page=0, minimum=0, maximum=0, size=0, count=0, report=0)
        stack, usages, offsets, axes = [], [], {}, {}
        usage_min = None
        data = bytes(descriptor)
        index = 0
        while index < len(data):
            prefix = data[index]
            index += 1
            if prefix == 0xfe:
                if index + 2 > len(data):
                    raise ValueError('Truncated HID descriptor')
                index += 2 + data[index]
                continue
            size = (0, 1, 2, 4)[prefix & 3]
            if index + size > len(data):
                raise ValueError('Truncated HID descriptor')
            raw = data[index:index + size]
            index += size
            value = int.from_bytes(raw, 'little')
            kind, tag = (prefix >> 2) & 3, prefix >> 4
            if kind == 1:  # Global items survive collections and main items.
                key = {0: 'page', 1: 'minimum', 2: 'maximum', 7: 'size', 8: 'report', 9: 'count'}.get(tag)
                if key:
                    if tag == 1 or tag == 2 and state['minimum'] < 0:
                        value = int.from_bytes(raw, 'little', signed=True)
                    state[key] = value
                elif tag == 10:
                    stack.append(state.copy())
                elif tag == 11:
                    if not stack:
                        raise ValueError('Unbalanced HID global stack')
                    state = stack.pop()
            elif kind == 2:
                usage = value if size == 4 else (state['page'] << 16) | value
                if tag == 0:
                    usages.append(usage)
                elif tag == 1:
                    usage_min = usage
                elif tag == 2 and usage_min is not None:
                    if 0 <= usage - usage_min <= 256:
                        usages.extend(range(usage_min, usage + 1))
            elif kind == 0:
                if tag == 8:  # Only Input advances input-report offsets.
                    report = state['report']
                    offset = offsets.get(report, 0)
                    bits, count = state['size'], state['count']
                    if not 0 <= bits <= 32 or not 0 <= count <= 65536:
                        raise ValueError('Invalid HID report dimensions')
                    if value & 7 == 2 and bits and state['maximum'] > state['minimum']:
                        for field, usage in enumerate(usages[:count]):
                            if usage >> 16 == 1 and 0x30 <= usage & 0xffff <= 0x35:
                                axes.setdefault(usage & 0xffff, Axis(report, offset + field * bits, bits,
                                                                   state['minimum'], state['maximum']))
                    offsets[report] = offset + bits * count
                usages, usage_min = [], None
        if not {0x30, 0x31} <= axes.keys():
            raise ValueError('No absolute X/Y joystick axes')
        # Pads commonly expose either X/Y/Rx/Ry or X/Y/Z/Rz. Two-axis
        # joysticks use X for steering and Y for throttle.
        right = (0x32, 0x35) if {0x32, 0x35} <= axes.keys() else (0x33, 0x34)
        if not set(right) <= axes.keys():
            right = (0x30, 0x31)
        self.axes = dict(zip(('left_x', 'left_y', 'right_x', 'right_y'),
                             (axes[key] for key in (0x30, 0x31, *right))))
        self.numbered = any(offsets)
        self.lengths = offsets
        self.positions, self.raw = {}, {}
        self.report_size = max((bits + 7) // 8 for bits in offsets.values()) + int(self.numbered)

    def decode(self, report):
        report = bytes(report)
        if not report:
            return None
        report_id = report[0] if self.numbered else 0
        payload = report[1:] if self.numbered else report
        if report_id not in self.lengths or len(payload) * 8 < self.lengths[report_id]:
            return None
        changed = False
        for name, axis in self.axes.items():
            if axis.report == report_id:
                value, raw = axis.read(payload)
                self.positions[name] = -value if name.endswith('_y') else value
                self.raw[name] = raw
                changed = True
        if changed and len(self.positions) == 4:
            return self.positions.copy(), [self.raw[name] for name in self.axes]
        return None
