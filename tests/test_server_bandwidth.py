"""Body pacing at the Flask boundary, independent of any particular URL list."""
from concurrent.futures import ThreadPoolExecutor
import gzip
from http.client import HTTPConnection
import io
import threading
import time
import unittest
from unittest.mock import patch

from flask import Flask, request
from werkzeug.serving import make_server

from serverFunc import Bandwidth
from tests import test_server_collection as fixtures


class ServerBandwidthTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ServerCollectionTests.setUpClass.__func__)

    def test_wire_chunks_do_not_charge_the_decoded_size(self):
        source = b"x" * (1024 * 1024)
        body = gzip.compress(source)
        with patch.object(Bandwidth.uploads, "transfer") as transfer:
            with io.BufferedReader(Bandwidth.PacedInput(io.BytesIO(body))) as stream:
                with gzip.GzipFile(fileobj=stream) as decoded:
                    self.assertEqual(decoded.read(), source)
        self.assertEqual(sum(c.args[0] for c in transfer.return_value.call_args_list), len(body))

    def test_budget_has_no_idle_credit_and_enforces_each_stream(self):
        with patch.object(Bandwidth, "time") as clock:
            clock.monotonic.return_value = 100
            def advance(seconds):
                clock.monotonic.return_value += seconds
            clock.sleep.side_effect = advance
            direction = Bandwidth.Direction(1024)
            take = direction.transfer()
            for _ in range(33):
                take(16384)
            self.assertAlmostEqual(clock.monotonic(), 101)
            advance(30)
            take(16384)
            take(16384)
            self.assertAlmostEqual(clock.monotonic(), 131 + 1 / 32)

    def test_all_routes_share_upload_and_response_budgets_over_http(self):
        app = Flask(__name__)
        app.request_class = self.server.BattleLogRequest
        app.wsgi_app = Bandwidth.pace_responses(app.wsgi_app)
        data = b"x" * (256 * 1024)

        @app.route("/new-route/<int:index>", methods=["GET", "POST"])
        def receive(index):
            if request.method == "GET":
                return data
            return b"ok" if request.get_data() == data else (b"bad", 400)

        with patch.object(Bandwidth, "uploads", Bandwidth.Direction(1024)), \
                patch.object(Bandwidth, "downloads", Bandwidth.Direction(1024)), \
                make_server("127.0.0.1", 0, app, threaded=True) as http:
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()

            def exchange(method, index):
                conn = HTTPConnection("127.0.0.1", http.server_port, timeout=10)
                try:
                    conn.request(method, "/new-route/%d" % index, data if method == "POST" else None)
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.read(), data if method == "GET" else b"ok")
                finally:
                    conn.close()

            try:
                with ThreadPoolExecutor(4) as pool:
                    for method in ("POST", "GET"):
                        start = time.monotonic()
                        tasks = [pool.submit(exchange, method, i) for i in range(4)]
                        for task in tasks:
                            task.result(timeout=12)
                        elapsed = time.monotonic() - start
                        print(f"{method} 4 x 256 KiB in {elapsed:.3f}s, total {1024 / elapsed:.2f} KiB/s")
                        # One free block and minor scheduling variation. With only
                        # independent 512 KiB/s limits this would finish in 0.5s.
                        self.assertGreaterEqual(elapsed, 0.95)
            finally:
                http.shutdown()
                thread.join()

    def test_interrupted_file_response_still_closes(self):
        closed = []
        def response():
            try:
                yield b"z" * (2 * Bandwidth.BLOCK)
            finally:
                closed.append(True)
        output = Bandwidth.pace_responses(lambda environ, start: response())({}, None)
        self.assertEqual(len(next(output)), Bandwidth.BLOCK)
        output.close()
        self.assertEqual(closed, [True])
