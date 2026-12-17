"""Bounded compressed packets authenticated with a separately provisioned key.

The shared key enrolls mutually trusted nodes. It is not encryption, nor does it
provide separate authority between enrolled nodes. Use TLS or an SSH tunnel on
untrusted networks. Never use these messages directly as actuator commands.
"""
import hashlib
import hmac
import json
import zlib

from .store import MAX_PAGE, canonical

MAGIC = b"MCF1"
MAX_PACKET = MAX_PAGE + 128 * 1024


def encode(message, key):
    if len(key) < 32:
        raise ValueError("Fleet key must contain at least 32 bytes")
    raw = canonical(message)
    if len(raw) > MAX_PACKET:
        raise ValueError("Packet exceeds limit")
    body = MAGIC + zlib.compress(raw, level=3)
    return body + hmac.digest(key, body, hashlib.sha256)


def decode(packet, key):
    if len(key) < 32 or not 36 <= len(packet) <= MAX_PACKET + 4096 or not packet.startswith(MAGIC):
        raise ValueError("Invalid fleet packet")
    body, signature = packet[:-32], packet[-32:]
    if not hmac.compare_digest(signature, hmac.digest(key, body, hashlib.sha256)):
        raise ValueError("Fleet authentication failed")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(body[4:], MAX_PACKET + 1)
    if len(raw) > MAX_PACKET or not decoder.eof or decoder.unused_data:
        raise ValueError("Invalid or oversized compressed packet")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Packet must contain an object")
    return result
