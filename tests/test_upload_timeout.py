"""Exercise the compressed client upload and delayed responses without network I/O."""
import gzip
import io
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode


class VirtualDelayedResponse(io.StringIO):
    def __init__(self, timeout, delay):
        super().__init__(json.dumps({'status': 'success', 'data': [
            {'result': 'success', 'shortID': 123, 'num': 1, 'scoreRank': -1}]}))
        self.timeout, self.delay = timeout, delay

    def read(self, *args, **kwargs):
        if self.delay > self.timeout:
            raise TimeoutError('virtual delayed socket read exceeded its timeout')
        return super().read(*args, **kwargs)


class UploadTimeoutTests(unittest.TestCase):
    def setUp(self):
        self.network = patch('socket.socket.connect', side_effect=AssertionError('network forbidden'))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.http = patch('urllib.request.urlopen', side_effect=AssertionError('HTTP forbidden'))
        self.http.start()
        self.addCleanup(self.http.stop)

    def test_actual_upload_accepts_response_after_old_30_second_limit(self):
        from MainWindow import MainWindow
        # The same delayed socket read fails with the former timeout.
        with self.assertRaises(TimeoutError):
            json.load(VirtualDelayedResponse(timeout=30, delay=35))
        for size in (1_700_000, 1_800_000):
            with self.subTest(payload_bytes=size):
                app = MainWindow.__new__(MainWindow)
                app.setNotice = Mock()
                anchor = {'overall': {}}
                app.uploadData = [{'id': 0, 'type': 'replay',
                    'data': {'statistics': {'timeline': 'x' * size}}, 'anchor': anchor}]
                observed = []

                def delayed_upload(request, *, timeout):
                    body = b''.join(request.data)
                    data = gzip.decompress(body)
                    observed.append((len(data), timeout))
                    self.assertLess(len(body), len(data))
                    return VirtualDelayedResponse(timeout, delay=35)

                with patch('MainWindow.get_api_url', return_value='offline://upload'), \
                        patch('MainWindow.urllib.request.urlopen', side_effect=delayed_upload):
                    app.executeUploadData()
                payload_bytes, timeout = observed[0]
                self.assertGreaterEqual(timeout, payload_bytes / (16 * 1024) + 60)
                self.assertLessEqual(timeout, 600)
                self.assertEqual(anchor['overall']['shortID'], 123)
                self.assertEqual(app.uploadData, [])

    def test_response_exceeding_new_budget_retains_queue_and_anchors(self):
        from MainWindow import MainWindow
        app = MainWindow.__new__(MainWindow)
        app.setNotice = Mock()
        anchor = {'overall': {}}
        queue = [{'id': 0, 'type': 'replay', 'data': {}, 'anchor': anchor}]
        app.uploadData = queue
        with patch('MainWindow.get_api_url', return_value='offline://upload'), \
                patch('MainWindow.urllib.request.urlopen',
                      side_effect=lambda request, *, timeout: VirtualDelayedResponse(timeout, delay=601)):
            app.executeUploadData()
        self.assertIs(app.uploadData, queue)
        self.assertEqual(anchor, {'overall': {}})
        self.assertIn('失败', app.setNotice.call_args.args[0]['t1'])
        self.assertIn('保留', app.setNotice.call_args.args[0]['t2'])

    def test_timeout_is_bounded_for_small_and_maximum_forms(self):
        from MainWindow import get_upload_timeout
        self.assertEqual(get_upload_timeout(0), 120)
        self.assertEqual(get_upload_timeout(200 * 1024 * 1024), 600)

    def test_retry_posts_the_exact_previous_form_using_gzip(self):
        from MainWindow import MainWindow
        notices = []
        app = MainWindow(notices.append)
        battle = {'boss': '田承嗣', 'comment': '& + %25 = / ?'}
        replay = {'public': 0, 'statistics': {'name': '队员', 'title': '试炼'}}
        anchor = {'overall': {}}
        app.addUploadData({'type': 'battle', 'data': battle})
        app.addUploadData({'type': 'replay', 'data': replay, 'anchor': anchor})
        queue = app.uploadData
        expected = urlencode({'jdata': json.dumps({'data': [
            {'type': 'battle', 'data': battle, 'id': 0}, {'type': 'replay', 'data': replay, 'id': 1}
        ]})}).encode('utf-8')
        response = io.StringIO(json.dumps({'status': 'success', 'data': [
            {'scoreStatus': 'success', 'scoreAdd': 0},
            {'result': 'success', 'shortID': 123, 'num': 1, 'scoreRank': -1}
        ]}))
        with patch('MainWindow.EDITION', '8.16.8'), \
                patch('MainWindow.get_api_url', return_value='offline://test/uploadCombinedData'), \
                patch('MainWindow.urllib.request.urlopen', side_effect=[OSError('offline'), response]) as send:
            app.executeUploadData()
            self.assertIs(app.uploadData, queue)
            self.assertEqual(anchor, {'overall': {}})
            app.executeUploadData()
        self.assertEqual(send.call_count, 2)
        for call in send.call_args_list:
            request = call.args[0]
            self.assertEqual(request.full_url, 'offline://test/uploadCombinedData')
            self.assertEqual(request.get_method(), 'POST')
            self.assertEqual(request.get_header('Content-encoding'), 'gzip')
            self.assertEqual(request.get_header('Content-type'), 'application/x-www-form-urlencoded')
            body = b''.join(request.data)
            self.assertEqual(request.get_header('Content-length'), str(len(body)))
            self.assertEqual(gzip.decompress(body), expected)
        sizes = f"{len(expected) / 1024:,.1f} KiB → {len(body) / 1024:,.1f} KiB"
        self.assertTrue(any(sizes in notice.get('t1', '') for notice in notices))
        self.assertEqual(anchor['overall'], {'shortID': 123, 'numReplays': 1, 'scoreRank': -1})
        self.assertEqual(app.uploadData, [])


if __name__ == '__main__':
    unittest.main()
