"""Pace WSGI body bytes, including direct requests without the site proxy."""
import io
import os
import threading
import time

from werkzeug.wsgi import ClosingIterator


BLOCK = 16 * 1024


class Budget:
    """Reserve short time slots in order. No socket I/O or sleep under the lock."""
    def __init__(self, kib_s):
        if kib_s <= 0:
            raise ValueError("Bandwidth must be positive")
        self.rate = kib_s * 1024
        self.lock = threading.Lock()
        self.next_slot = 0

    def take(self, size):
        with self.lock:
            now = time.monotonic()
            start = max(self.next_slot, now)
            self.next_slot = start + size / self.rate
        if start > now:
            time.sleep(start - now)


class Direction:
    """A process-wide budget plus an independent ceiling on each transfer."""
    def __init__(self, aggregate_kib_s, request_kib_s=512):
        self.shared = Budget(aggregate_kib_s)
        self.request_kib_s = request_kib_s

    def transfer(self):
        individual = Budget(self.request_kib_s)

        def take(size):
            individual.take(size)
            self.shared.take(size)
        return take


uploads = Direction(int(os.environ.get("JX3BLA_INGRESS_KIB_S", 1024)))
downloads = Direction(int(os.environ.get("JX3BLA_EGRESS_KIB_S", 1024)))


class PacedInput(io.RawIOBase):
    """Read from Werkzeug's size-checked stream, *before* decoding gzip or forms."""
    def __init__(self, source):
        self.source = source
        self.take = uploads.transfer()

    def readable(self):
        return True

    def readinto(self, buffer):
        chunk = self.source.read(min(len(buffer), BLOCK))
        if chunk:
            self.take(len(chunk))
            buffer[:len(chunk)] = chunk
        return len(chunk)


def _paced_response(response):
    take = downloads.transfer()
    for data in response:
        for offset in range(0, len(data), BLOCK):
            chunk = data[offset:offset + BLOCK]
            take(len(chunk))
            yield chunk


def pace_responses(app):
    def serve(environ, start_response):
        response = app(environ, start_response)
        return ClosingIterator(_paced_response(response), getattr(response, "close", None))
    return serve
