"""Pinned JX3BLA site, local nginx only. No production files or public traffic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
import gzip
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
from threading import Event, Thread
import time
import unittest

from serverFunc.DownloadStats import _read_logs, summarize
from serverFunc.nginx.BuildConfig import render


ROOT = Path(__file__).resolve().parents[1]
SITE = (ROOT / "tests/fixtures/nginx/jx3bla.20261212.conf").read_bytes()
EXE = "j3jz-9.0.6.exe"
URI = "/downloads/" + EXE
NGINX = os.environ.get("JX3BLA_NGINX")


class PolicyTests(unittest.TestCase):
    def test_reject_other_sites_and_reapplication(self):
        for source in (SITE.replace(b"jx3bla.", b"other."), render(SITE).encode()):
            with self.assertRaises(ValueError):
                render(source)

    def test_routes_and_private_loot(self):
        config = render(SITE)
        old = SITE.decode().replace("\r\n", "\n")
        self.assertEqual(config.count("limit_rate 512k;"), 1)
        self.assertNotIn("limit_rate $", config)
        self.assertEqual(config.count("limit_conn jx3bla_downloads 3;"), 1)
        self.assertIn(old[old.index("    location = /loot/"):old.index("    location ~ ^/loot/")], config)
        self.assertIn(old[old.index("    location /static/"):old.index("    location /assets/")], config)
        self.assertEqual(config.count("proxy_request_buffering off;"), 3)
        self.assertEqual(config.count("proxy_buffering on;"), 3)
        self.assertEqual(config.count("proxy_max_temp_file_size 0;"), 3)
        self.assertEqual(config.count("access_log off;"), 2)
        self.assertIn("client_max_body_size 2m;", config)
        self.assertIn("proxy_set_header Authorization $http_authorization;", config)
        self.assertIn("proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;", config)

        def routes(text):
            return sorted(name for block in re.findall(r"location ~ \^/\((.*?)\)\(/", text)
                          for name in block.split("|"))
        self.assertEqual(len(routes(old)), 24)
        self.assertEqual(routes(config), routes(old))

    def test_count_only_whole_responses(self):
        def line(**changes):
            row = dict(file=EXE, method="GET", status=200, sent=100, length="100", completion="OK")
            return json.dumps({**row, **changes})
        result = summarize([line(), line(status=206), line(sent=48), line(completion=""),
                            line(status=304), line(method="HEAD"), line(status=429),
                            line(file="unknown.exe"), "invalid"])
        self.assertEqual(result, {"files": {EXE: dict(complete=1, incomplete=2, rangeResponses=1, busy=1)},
                                  "malformed": 2})

    def test_rotation(self):
        with tempfile.TemporaryDirectory() as folder:
            plain = Path(folder) / "latest.log"
            archive = Path(folder) / "older.log.gz"
            row = json.dumps(dict(file=EXE, method="GET", status=206)).encode()
            plain.write_bytes(row)
            archive.write_bytes(gzip.compress(row))
            self.assertEqual(summarize(_read_logs([plain, archive]))["files"][EXE]["rangeResponses"], 2)


BODY = json.dumps({"sample": "a" * 32768}).encode()
COMPRESSED = gzip.compress(BODY, mtime=0)
LARGE = b"MZ" + b"a" * (2 * 1024 * 1024 - 2)


class _Origin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        self.rfile.read(1)
        self.server.first_byte.set()
        self.rfile.read(size - 1)
        self.do_GET()

    def do_GET(self):
        self.send_response(200)
        body = BODY
        if self.path.endswith("?encoded=1"):
            self.send_header("Content-Encoding", "gzip")
            body = COMPRESSED
        if self.path == "/equip/weapon":
            self.send_header("X-Accel-Limit-Rate", "0")
            self.send_header("X-Accel-Buffering", "no")
            body = LARGE
        elif self.path == "/getPercentInfo?large=1":
            body = LARGE
        self.send_header("Content-Type", "application/json")
        self.send_header("ETag", '"original"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _isolate(directory, port, upstream):
    # Replace only external dependencies and server paths. Leave the actual
    # rate, proxy, download, logging, access control and gzip directives intact.
    site = render(SITE)
    site = re.sub(r"^    include /etc/nginx/.*;$", "", site, flags=re.M)
    site = site.replace("listen 80;", f"listen 127.0.0.1:{port};")
    site = site.replace("/home/ubuntu/jx3bla-logs", "site").replace("/var/log/nginx/", "logs/")
    site = site.replace("/var/lib/jx3bla-loot-study/", "private/")
    site = site.replace("https://node.jx3box.com", "http://127.0.0.1:8009")
    site = re.sub(r"^        proxy_ssl_.*;$", "", site, flags=re.M)
    site = site.replace("127.0.0.1:8009", f"127.0.0.1:{upstream}")
    config = """master_process off;
daemon off;
error_log logs/error.log;
pid logs/nginx.pid;
events { worker_connections 64; }
http {
    types { application/javascript js; }
""" + site + "}\n"
    for name in ("temp", "logs", "site/downloads", "site/assets"):
        (directory / name).mkdir(parents=True)
    (directory / "nginx.conf").write_text(config, encoding="utf-8")
    (directory / "site/assets/a.js").write_bytes(BODY)


@unittest.skipUnless(NGINX, "set JX3BLA_NGINX to a local nginx binary with auth_request")
class LocalNginxTest(unittest.TestCase):
    def test_loopback(self):
        with ExitStack() as cleanup:
            directory = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
            backend = cleanup.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), _Origin))
            backend.first_byte = Event()
            Thread(target=backend.serve_forever, daemon=True).start()
            cleanup.callback(backend.shutdown)
            with closing(socket.socket()) as selector:
                selector.bind(("127.0.0.1", 0))
                port = selector.getsockname()[1]
            _isolate(directory, port, backend.server_port)
            (directory / "site/downloads" / EXE).write_bytes(LARGE)
            older = "j3jz-9.0.5.exe"
            (directory / "site/downloads" / older).write_bytes(LARGE[:128])
            command = [NGINX, "-p", directory.as_posix() + "/", "-c", "nginx.conf"]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            check = subprocess.run(command + ["-t"], creationflags=flags, capture_output=True, timeout=10)
            self.assertEqual(check.returncode, 0, check.stderr)
            proc = subprocess.Popen(command, creationflags=flags)
            cleanup.callback(proc.wait, timeout=10)
            cleanup.callback(proc.terminate)

            def connect():
                return cleanup.enter_context(closing(HTTPConnection("127.0.0.1", port, timeout=10)))

            def request(path, method="GET", **headers):
                conn = connect()
                conn.request(method, path, headers=headers)
                return cleanup.enter_context(closing(conn.getresponse()))

            for _ in range(100):
                self.assertIsNone(proc.poll())
                try:
                    self.assertEqual(request(URI, "HEAD").status, 200)
                    break
                except ConnectionRefusedError:
                    time.sleep(.03)
            else:
                self.fail("isolated nginx did not start")
            start = time.monotonic()
            downloads = [request(URI + "?private=query") for _ in range(3)]
            readers = cleanup.enter_context(ThreadPoolExecutor(max_workers=5))

            def read(response):
                data = response.read()
                return data, time.monotonic() - start

            pending = [readers.submit(read, response) for response in downloads]
            external = readers.submit(read, request("/boxApi/equip/weapon"))
            upstream = readers.submit(read, request("/getPercentInfo?large=1"))
            self.assertEqual(request(URI, "HEAD").status, 200)
            busy = request("/downloads/" + older, Range="bytes=0-3")
            self.assertEqual((busy.status, busy.getheader("Retry-After")), (429, "30"))
            self.assertEqual(request("/loot/upload", "POST").status, 403)
            self.assertEqual(request("/loot/study").status, 308)

            # The origin must see bytes before the upload finishes.
            conn = connect()
            conn.putrequest("POST", "/uploadCombinedData")
            conn.putheader("Content-Length", "32768")
            conn.endheaders()
            conn.send(BODY[:16384])
            self.assertTrue(backend.first_byte.wait(2), "nginx buffered the request")
            conn.send(BODY[:16384])
            self.assertEqual(conn.getresponse().read(), BODY)
            for target in ("/assets/a.js", "/getReplayPro", "/getBattle", "/getMultiPlayer"):
                response = request(target, **{"Accept-Encoding": "gzip"})
                self.assertEqual(response.getheader("Content-Encoding"), "gzip", target)
                self.assertEqual(gzip.decompress(response.read()), BODY)
            self.assertEqual(request("/getReplayPro").read(), BODY)
            for target in ("/getReplayPro", "/getPercentInfo"):
                encoded = request(target + "?encoded=1", **{"Accept-Encoding": "gzip"})
                self.assertEqual(encoded.getheader("ETag"), '"original"')
                self.assertEqual(encoded.read(), COMPRESSED)
            percent = request("/getPercentInfo", **{"Accept-Encoding": "gzip"})
            self.assertEqual(percent.getheader("ETag"), '"original"')
            self.assertIsNone(percent.getheader("Content-Encoding"))
            self.assertEqual(percent.read(), BODY)
            durations = []
            for response, result in zip(downloads, pending):
                self.assertEqual(response.status, 200)
                self.assertIsNone(response.getheader("Retry-After"))
                data, elapsed = result.result(timeout=15)
                self.assertEqual(data, LARGE)
                durations.append(elapsed)
            external_data, external_time = external.result(timeout=15)
            self.assertEqual(external_data, LARGE)
            api_data, api_time = upstream.result(timeout=15)
            self.assertEqual(api_data, LARGE)
            print(f"2 MiB unpaced percentile upstream in {api_time:.3f}s")
            print(f"3 x 2 MiB in {max(durations):.3f}s, {2048 / max(durations):.1f} KiB/s each, "
                  f"2 MiB upstream with X-Accel-Limit-Rate: 0 in {external_time:.3f}s")
            self.assertGreater(min(*durations, external_time, api_time), 2.8)
            start_ranges = time.monotonic()
            for _ in range(6):
                partial = request(URI, Range="bytes=0-63")
                self.assertEqual((partial.status, partial.read()), (206, LARGE[:64]))
            ranges_elapsed = time.monotonic() - start_ranges
            print(f"6 serial 64-byte ranges in {ranges_elapsed:.3f}s")
            self.assertGreater(ranges_elapsed, .8)
            self.assertEqual(request(URI + ".missing").status, 404)
            report = (directory / "logs/jx3bla-download.log").read_text(encoding="utf-8")
            self.assertNotIn("private", report)
            self.assertNotIn("127.0.0.1", report)
            self.assertEqual(summarize(report.splitlines()), {
                "files": {EXE: dict(complete=3, incomplete=0, rangeResponses=6, busy=0),
                          older: dict(complete=0, incomplete=0, rangeResponses=0, busy=1)}, "malformed": 0
            }, report)
            volume = (directory / "logs/jx3bla-transfer.log").read_text(encoding="utf-8")
            self.assertIn("legacy=getMultiPlayer", volume)
            self.assertIn(" upload POST 200 ", volume)
            self.assertRegex(volume, r"percent GET 200 [^\n]+out=2097152 [^\n]+rate=524288 ")
