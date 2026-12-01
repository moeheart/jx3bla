"""Exercise the production combined upload route against the isolated database fixture."""
import gzip
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from tests import test_server_collection as fixtures


class CombinedUploadTransportTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.ServerCollectionTests.setUpClass.__func__)
    setUp = fixtures.ServerCollectionTests.setUp
    battle = fixtures.ServerCollectionTests.battle
    replay = fixtures.ServerCollectionTests.replay

    def form(self, payload):
        return urlencode({'jdata': json.dumps(payload, ensure_ascii=False)}).encode('ascii')

    def post(self, body, encoding='gzip', content_type='application/x-www-form-urlencoded'):
        return self.client.post('/uploadCombinedData', data=body, content_type=content_type,
                                headers={'Content-Encoding': encoding} if encoding else {})

    def test_compressed_and_legacy_requests_commit_same_rows_and_response(self):
        battle = self.battle()
        battle['statistics']['备注'] = '团员 & + 100%：{}'
        body = self.form({'data': [{'id': 5, 'type': 'battle', 'data': battle},
                                   {'id': 7, 'type': 'replay', 'data': self.replay()}]})
        results = []
        for encoding, transmitted in ((None, body), ('GZip', gzip.compress(body))):
            self.db.reset_mock()
            response = self.post(transmitted, encoding)
            self.assertEqual(response.status_code, 200)
            results.append(response.get_json())
            self.assertEqual(self.cursor.inserted('ActorStat')[3], '835')
            self.assertEqual(self.cursor.inserted('ReplayProStat')[5], '25人普通洛阳之战')
            self.db.commit.assert_called_once_with()
            self.db.close.assert_called_once_with()
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1]['status'], 'success')
        self.assertEqual([item['id'] for item in results[1]['data']], [5, 7])

    def test_bad_stream_encoding_and_bad_envelope_do_not_open_database(self):
        body = self.form({'data': []})
        compressed = gzip.compress(body)
        cases = [(compressed[:-1], 'gzip', 400), (body, 'gzip', 400), (compressed, 'br', 415),
                 (gzip.compress(b'jdata=not-json'), 'gzip', 400), (b'jdata=not-json', None, 400),
                 (gzip.compress(b'other=1'), 'gzip', 400), (gzip.compress(self.form({'data': {}})), 'gzip', 400),
                 (gzip.compress(self.form({'data': [{'type':'battle'}]})), 'gzip', 400)]
        for wire, encoding, expected in cases:
            with self.subTest(encoding=encoding, expected=expected):
                self.assertEqual(self.post(wire, encoding).status_code, expected)
        self.assertEqual(self.post(compressed, content_type='application/json').status_code, 415)
        self.connect.assert_not_called()

    def test_compressed_form_and_wire_each_obey_configured_limits(self):
        body = self.form({'data': [], 'padding': 'a' * 70000})
        compressed = gzip.compress(body)
        for key in ('MAX_CONTENT_LENGTH', 'MAX_FORM_MEMORY_SIZE'):
            with self.subTest(limit=key), patch.dict(self.server.app.config, {key: len(body) - 1}):
                self.assertEqual(self.post(compressed).status_code, 413)
        tiny = self.form({'data': []})
        self.assertGreater(len(gzip.compress(tiny)), len(tiny))
        with patch.dict(self.server.app.config, {'MAX_CONTENT_LENGTH': len(tiny)}):
            self.assertEqual(self.post(gzip.compress(tiny)).status_code, 413)
        self.connect.assert_not_called()
        with patch.dict(self.server.app.config, {'MAX_CONTENT_LENGTH': len(body), 'MAX_FORM_MEMORY_SIZE': len(body)}):
            self.assertEqual(self.post(compressed).get_json(), {'data': [], 'status': 'success'})
