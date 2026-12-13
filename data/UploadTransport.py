"""One request-body budget for all desktop uploads, including concurrent jobs."""
import os
import threading
import time
from urllib.request import Request


def _configured_kib_s():
    try:
        value = int(os.environ.get('JX3BLA_UPLOAD_KIB_S', '256'))
    except ValueError:
        return 256
    return min(256, max(16, value))


class UploadPacer:
    def __init__(self, kib_s):
        self.kib_s = kib_s
        self._rate = kib_s * 1024
        self._block = min(8192, self._rate // 16)
        self._next = 0.0
        self._lock = threading.Lock()

    def chunks(self, body):
        for offset in range(0, len(body), self._block):
            chunk = body[offset:offset + self._block]
            # Serialize only the grant, never a socket write or an entire request.
            # Idle time and slow sends cannot build up extra burst credit.
            with self._lock:
                delay = self._next - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self._next = time.monotonic() + len(chunk) / self._rate
            yield chunk


upload_pacer = UploadPacer(_configured_kib_s())


def upload_request(url, body, headers=None):
    """Pace the actual bytes after encoding. Keep fixed-length HTTP for older servers."""
    request = Request(url, data=upload_pacer.chunks(body), headers=headers or {})
    request.add_unredirected_header('Content-Length', str(len(body)))
    return request
