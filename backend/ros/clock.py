"""Answer time queries from the configured BlueBoat on its local link."""
import logging
import socket
import time


def serve_clock(boat, stop):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
                route.connect((boat, 18123))
                address = route.getsockname()[0]
            sock.bind((address, 18123))
            sock.settimeout(1)
            while not stop.is_set():
                try:
                    nonce, peer = sock.recvfrom(64)
                except socket.timeout:
                    continue
                if peer[0] == boat and len(nonce) == 16:
                    sock.sendto(nonce + time.time_ns().to_bytes(8, "big"), peer)
    except OSError as exc:
        logging.warning("BlueBoat clock responder unavailable: %s", exc)
