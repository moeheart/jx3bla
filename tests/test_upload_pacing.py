"""The two desktop upload jobs must share one budget on a real HTTP connection."""
from concurrent.futures import ThreadPoolExecutor
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import random
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

from MainWindow import MainWindow
from data import LootClient
from data.UploadTransport import UploadPacer, _configured_kib_s


class _Receipt(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.connection.settimeout(10)
        size = int(self.headers['Content-Length'])
        first = self.rfile.read(1)
        begin = time.monotonic()
        body = first + self.rfile.read(size - 1)
        self.server.receipts[self.path] = (self.headers, body, begin, time.monotonic())
        self.send_response(200)
        self.end_headers()
        if self.path == '/uploadCombinedData':
            self.wfile.write(b'{"status":"success","data":[{"scoreStatus":"success","scoreAdd":0}]}')
        else:
            self.wfile.write(b'{"accepted":1}')


class DesktopUploadPacingTests(unittest.TestCase):
    def test_setting_cannot_remove_the_cap(self):
        for value, expected in [('32', 32), ('0', 16), ('-1', 16), ('bad', 256), ('9999', 256)]:
            with self.subTest(setting=value), patch.dict(os.environ, JX3BLA_UPLOAD_KIB_S=value):
                self.assertEqual(_configured_kib_s(), expected)

    def test_idle_credit_does_not_accumulate_and_tiny_requests_share_budget(self):
        pacer = UploadPacer(16)
        with patch('data.UploadTransport.time') as clock:
            clock.monotonic.return_value = 1.0
            self.assertEqual(list(pacer.chunks(b'a' * 512)), [b'a' * 512])
            self.assertEqual(list(pacer.chunks(b'b')), [b'b'])
            clock.sleep.assert_called_once_with(512 / 16384)
            clock.sleep.reset_mock()
            clock.monotonic.return_value = 1000.0
            data = b'c' * 1025
            self.assertEqual(list(pacer.chunks(data)), [data[:1024], data[1024:]])
            clock.sleep.assert_called_once_with(1024 / 16384)

    def test_concurrent_http_replay_and_loot_preserve_wire_format_and_total_rate(self):
        battle = {'statistics': random.Random(42).randbytes(128 * 1024).hex()}
        window = MainWindow()
        window.addUploadData({'type': 'battle', 'data': battle})
        preview = json.dumps({'notes': 'x' * (128 * 1024)}).encode()
        with ThreadingHTTPServer(('127.0.0.1', 0), _Receipt) as server:
            origin = 'http://127.0.0.1:%d' % server.server_port
            server.receipts = {}
            worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            worker.start()
            try:
                with patch('urllib.request.getproxies', return_value={}), \
                        patch('urllib.request._opener', None), \
                        patch('MainWindow.EDITION', '9.0.6'), \
                        patch('MainWindow.get_api_url', side_effect=lambda path: origin + path), \
                        patch.dict(os.environ, JX3BLA_LOOT_ORIGIN=origin), \
                        patch('data.UploadTransport.upload_pacer', UploadPacer(256)), \
                        ThreadPoolExecutor(2) as pool:
                    combined = pool.submit(window.executeUploadData)
                    receipt = pool.submit(LootClient.post, 'upload', preview, 'test-only')
                    combined.result(timeout=10)
                    self.assertEqual(receipt.result(timeout=10), {'accepted': 1})
            finally:
                server.shutdown()
                worker.join()

        self.assertFalse(window.uploadData)
        self.assertEqual(set(server.receipts), {'/uploadCombinedData', '/loot/upload'})
        for headers, body, _, _ in server.receipts.values():
            self.assertEqual(headers['Content-Length'], str(len(body)))
            self.assertNotIn('Transfer-Encoding', headers)
        headers, body, start, stop = server.receipts['/uploadCombinedData']
        self.assertEqual(headers['Content-Encoding'], 'gzip')
        self.assertEqual(headers['Content-Type'], 'application/x-www-form-urlencoded')
        payload = json.loads(parse_qs(gzip.decompress(body).decode())['jdata'][0])
        self.assertEqual(payload, {'data': [{'type': 'battle', 'id': 0, 'data': battle}]})
        headers, loot, begin, end = server.receipts['/loot/upload']
        self.assertEqual(headers['Authorization'], 'Bearer test-only')
        self.assertEqual(headers['Content-Type'], 'application/json')
        self.assertEqual(loot, preview)
        # One immediate grant of up to 8 KiB, plus scheduling tolerance on the receiver.
        elapsed = max(stop, end) - min(start, begin)
        total = len(body) + len(loot)
        self.assertGreaterEqual(elapsed, (total - 8192) / (256 * 1024) - 0.10)
        print(f'HTTP replay={len(body)} loot={len(loot)} elapsed={elapsed:.3f}s '
              f'combined={total / elapsed / 1024:.2f} KiB/s')
