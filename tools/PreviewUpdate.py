"""用临时配置和本地模拟公告手测正式 Qt 启动流程。关闭主窗口即可结束。"""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from Constants import EDITION
from window.QtDesktop import DesktopWindow, run


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--current', action='store_true', help='模拟已经是最新版')
    args = parser.parse_args(argv)
    with TemporaryDirectory(prefix='jx3bla-update-') as folder:
        public = Path(folder) / 'web'
        public.mkdir()
        handler = partial(SimpleHTTPRequestHandler, directory=str(public))
        with ThreadingHTTPServer(('127.0.0.1', 0), handler) as http:
            target = dict(scheme='http', host='127.0.0.1', port=http.server_port)
            announcement = dict(version=EDITION if args.current else '99.0.0',
                                announcement='本地测试公告。点击更新会打开本机测试页。',
                                rateEdition=-1, url=f'http://127.0.0.1:{http.server_port}/download.html')
            (public / 'getAnnouncement').write_text(json.dumps(announcement), encoding='utf-8')
            (public / 'download.html').write_text(
                '<meta charset="utf-8"><title>更新测试</title><p>已成功打开本机模拟下载页。</p>',
                encoding='utf-8')
            worker = Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                with patch('ServerAddress._address_cache', {'api': target, 'logs': target}), \
                        patch('tools.ResourcePath.get_runtime_root', return_value=folder), \
                        patch('window.QtDesktop.DesktopWindow', partial(DesktopWindow, discover=False)):
                    return run(upload_replays=False)
            finally:
                http.shutdown()
                worker.join()


if __name__ == '__main__':
    raise SystemExit(main())
