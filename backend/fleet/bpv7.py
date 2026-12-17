"""Small BPv7 codec for the DTN7 application API; forwarding is done by DTN7.

RFC 9171 bundles use an indefinite outer array and CRC32C on primary/payload
blocks. This module does not implement routing, retransmission or bundle storage.
"""
import io
import time

import cbor2

DTN_EPOCH_MS = 946684800000
MAX_BUNDLE_BYTES = 64000  # Pinned DTN7 v0.21 TCPCL transfer MRU.


def _table():
    values = []
    for value in range(256):
        for _ in range(8):
            value = (value >> 1) ^ (0x82F63B78 if value & 1 else 0)
        values.append(value)
    return values


CRC_TABLE = _table()


def crc32c(data):
    crc = 0xFFFFFFFF
    for value in data:
        crc = CRC_TABLE[(crc ^ value) & 255] ^ (crc >> 8)
    return (crc ^ 0xFFFFFFFF).to_bytes(4, "big")


def _encode_block(block):
    block = list(block) + [bytes(4)]
    block[-1] = crc32c(cbor2.dumps(block))
    return cbor2.dumps(block)


def create(source, destination, sequence, payload, *, lifetime_ms=86400000, timestamp_ms=None):
    if not source.startswith("dtn://") or not destination.startswith("dtn://"):
        raise ValueError("Use dtn:// endpoint identifiers")
    timestamp = int(time.time_ns() // 1000000 - DTN_EPOCH_MS) if timestamp_ms is None else timestamp_ms
    if timestamp < 0 or sequence < 1 or lifetime_ms < 1:
        raise ValueError("Invalid BPv7 creation time, sequence or lifetime")
    eid = lambda value: [1, value[4:]]
    primary = [7, 4, 2, eid(destination), eid(source), [1, 0], [timestamp, sequence], lifetime_ms]
    canonical = [1, 1, 0, 2, payload]
    result = b"\x9f" + _encode_block(primary) + _encode_block(canonical) + b"\xff"
    if len(result) > MAX_BUNDLE_BYTES:
        raise ValueError("BPv7 bundle exceeds pinned DTN7 TCPCL MRU")
    return f"{source}-{timestamp}-{sequence}", result


def decode(data):
    if not isinstance(data, bytes) or len(data) > MAX_BUNDLE_BYTES:
        raise ValueError("Invalid BPv7 bundle size")
    stream = io.BytesIO(data)
    blocks = cbor2.CBORDecoder(stream).decode()
    if stream.read(1) or not isinstance(blocks, list) or len(blocks) < 2:
        raise ValueError("Invalid BPv7 block array")
    primary = blocks[0]
    if not isinstance(primary, list) or len(primary) != 9 or primary[0] != 7 or primary[2] != 2:
        raise ValueError("Expected a BPv7 primary block with CRC32C")
    def check(block):
        if not isinstance(block[-1], bytes) or len(block[-1]) != 4:
            raise ValueError("Missing BPv7 CRC32C")
        original = block[-1]
        test = list(block)
        test[-1] = bytes(4)
        if original != crc32c(cbor2.dumps(test)):
            raise ValueError("BPv7 CRC32C mismatch")
    check(primary)
    payloads = [block for block in blocks[1:] if isinstance(block, list) and len(block) >= 5 and block[0] == 1]
    if len(payloads) != 1 or len(payloads[0]) != 6 or payloads[0][3] != 2:
        raise ValueError("Expected one CRC32C-protected payload block")
    check(payloads[0])
    def endpoint(value):
        if not isinstance(value, list) or len(value) != 2 or value[0] != 1 or not isinstance(value[1], str):
            raise ValueError("Unsupported endpoint identifier")
        return "dtn:" + value[1]
    source, destination = endpoint(primary[4]), endpoint(primary[3])
    return dict(id=f"{source}-{primary[6][0]}-{primary[6][1]}", source=source,
                destination=destination, payload=payloads[0][4])
