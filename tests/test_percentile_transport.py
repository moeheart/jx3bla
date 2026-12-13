"""Mixed desktop/server generations, independent of the production database."""
import gzip
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests import test_server_collection as fixtures
from tools import Preload
from tools.HttpJson import read_http_json


def reply(body, encoding="gzip"):
    stream = io.BytesIO(body)
    stream.headers = {"Content-Encoding": encoding, "Content-Length": str(len(body))}
    return stream


class PercentileApiTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ServerCollectionTests.setUpClass.__func__)

    def setUp(self):
        self.client = self.server.app.test_client()
        self.sample = {"num": 10, "value": json.dumps(list(range(101)))}
        self.keys = [f"lingsu-{raid}-史朝义-stat-rdps-{stage}"
                     for raid in ("828", "835", "836") for stage in ("161", "162")]
        self.omitted = ["lingsu-835-史朝义-stat-rdps-160", "lingsu-794-史朝义-stat-rdps-152",
                        "lingsu-1835-史朝义-stat-rdps-161", "lingsu-835-史朝义-stat-rdps-1161",
                        "lingsu-835-161", "invalid"]
        self.snapshot = self.server._Percentiles("9")
        self.snapshot.update(dict.fromkeys(self.keys + self.omitted, self.sample))
        self.published = self.enterContext(patch.object(self.server, "_percentile_snapshot",
                                                        return_value=self.snapshot))

    def download(self, **headers):
        return self.client.get("/getPercentInfo", headers=headers)

    def test_old_clients_receive_plain_json_and_web_history_is_unchanged(self):
        for header in ({}, {"Accept-Encoding": "identity"}, {"Accept-Encoding": "gzip;q=0, *;q=1"}):
            response = self.download(**header)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("Content-Encoding", response.headers)
            self.assertIn("Accept-Encoding", response.vary)
            self.assertEqual(response.get_json(), {"rateEdition": "9", "result": "success",
                                                   "data": dict.fromkeys(self.keys, self.sample)})
        self.assertEqual(len(self.snapshot), len(self.keys + self.omitted))
        self.assertEqual(self.server.getRankFromKeys(80, "lingsu", "794", "史朝义", "stat", "rdps",
                                                    "152", self.snapshot), 80)

    def test_compress_once_per_snapshot_validate_variant_and_revalidate_without_body(self):
        header = {"Accept-Encoding": "gzip"}
        with patch.object(gzip, "compress", wraps=gzip.compress) as compress:
            first = self.download(**header)
            self.assertEqual(first.headers["Content-Encoding"], "gzip")
            self.assertEqual(self.download(**header).data, first.data)
            compress.assert_called_once()
        identity = self.download()
        self.assertEqual(gzip.decompress(first.data), identity.data)
        self.assertNotEqual(first.headers["ETag"], identity.headers["ETag"])
        condition = {"If-None-Match": first.headers["ETag"]}
        self.assertEqual(self.download(**condition).status_code, 200)
        hit = self.download(**header, **condition)
        self.assertEqual((hit.status_code, hit.data), (304, b""))
        head = self.client.head("/getPercentInfo", headers=header)
        self.assertEqual((head.content_length, head.data), (len(first.data), b""))
        next_snapshot = self.server._Percentiles("10")
        self.published.return_value = next_snapshot
        self.assertEqual(self.download(**header).status_code, 503)
        next_snapshot[self.keys[0]] = self.sample
        newer = self.download(**header, **condition)
        self.assertEqual(json.loads(gzip.decompress(newer.data))["rateEdition"], "10")

    def test_maintenance_reload_is_local_only(self):
        for method in (self.client.get, self.client.post):
            for headers in ({"X-Forwarded-Proto": "https"}, {"X-Real-IP": "127.0.0.1"}):
                self.assertEqual(method("/refreshRateData", headers=headers).status_code, 403)
            self.assertEqual(method("/refreshRateData", environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code, 403)
        self.published.assert_not_called()
        self.assertEqual(self.client.get("/refreshRateData").status_code, 200)
        self.published.assert_called_once_with(force=True)

    def test_client_receives_real_endpoint_and_reuses_the_written_file(self):
        response = self.download(**{"Accept-Encoding": "gzip"})
        with TemporaryDirectory() as folder, \
                patch.object(Preload, "get_writable_path", return_value=Path(folder) / "rate.dat"), \
                patch.object(Preload, "get_api_url", return_value="http://example.invalid/getPercentInfo"), \
                patch.object(Preload.urllib.request, "urlopen", return_value=reply(response.data)) as get:
            current = Preload.refresh_rate_cache(8, (7, {}))
            self.assertEqual(current, (9, dict.fromkeys(self.keys, self.sample)))
            self.assertEqual(Preload.read_rate_cache(), current)
            self.assertEqual(Preload.checkRateEdition(9), current[1])
            get.assert_called_once()
            self.assertEqual(get.call_args.args[0].get_header("Accept-encoding"), "gzip")


class PercentileCacheTests(unittest.TestCase):
    def test_unsupported_truncated_stale_empty_updates_preserve_cache(self):
        valid = gzip.compress(b'{"data":{"a":1},"rateEdition":"9"}')
        with TemporaryDirectory() as folder:
            path = Path(folder) / "rate.dat"
            original = b'{"edition":7,"data":{"a":1}}'
            path.write_bytes(original)
            for response in (reply(valid[:-4]), reply(valid, "br"), reply(b"invalid"), reply(gzip.compress(b"[]")),
                             reply(gzip.compress(b'{"data":{"a":1},"rateEdition":7}')),
                             reply(gzip.compress(b'{"data":{}}'))):
                with patch.object(Preload, "get_writable_path", return_value=path), \
                        patch.object(Preload, "get_api_url", return_value="http://example.invalid"), \
                        patch.object(Preload.urllib.request, "urlopen", return_value=response):
                    with self.assertRaises(ValueError):
                        Preload.checkRateEdition(8)
                    self.assertEqual(path.read_bytes(), original)
                    self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_wire_and_decoded_lengths_are_limited(self):
        with self.assertRaises(ValueError):
            read_http_json(reply(b" " * 128, "identity"), limit=127)
        with self.assertRaises(ValueError):
            read_http_json(reply(gzip.compress(b" " * 128 + b"{}")), limit=127)
        self.assertEqual(read_http_json(reply(gzip.compress(b" " * 126 + b"{}")), limit=128), {})
