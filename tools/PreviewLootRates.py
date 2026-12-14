"""Run a packaged desktop preview against a persistent, loopback-only loot service."""
import argparse
import atexit
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import secrets
import subprocess
from threading import Lock, Thread

from flask import abort, Flask, request
from werkzeug.serving import make_server

from serverFunc.LootRates import api
from tools.ResourcePath import get_bundled_root


_lock = Lock()
_services = ExitStack()
_origin = None


def preview_dir():
    path = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'JX3BLA' / 'loot-preview-9.1.0'
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def preview_identity():
    """Keep the local seven-day grant across restarts without using the real user's identity."""
    path = preview_dir() / 'preview.key'
    with _lock:
        try:
            with path.open('x', encoding='ascii') as f:
                f.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        key = path.read_text(encoding='ascii')
    if len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
        raise ValueError('本地复测身份文件无效，请检查 ' + str(path))
    return key


@contextmanager
def serve(database, port=0, *, key=None):
    root = Path(get_bundled_root())
    app = Flask(__name__, template_folder=str(root / 'templates'), static_folder=str(root / 'static'))
    app.config.update(LOOT_DATABASE=str(database), LOOT_LOCAL_HTTP=True)
    app.register_blueprint(api)

    @app.before_request
    def check_local_request():
        if request.host != host:
            abort(400)
        if key and request.endpoint in ('loot_rates.upload', 'loot_rates.web_ticket'):
            if not secrets.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + key):
                abort(401)

    try:
        http = make_server('127.0.0.1', port, app, threaded=True)
    except (OSError, SystemExit) as exc:
        raise ValueError('无法启动本机掉率服务，请检查本机回环端口是否可用。') from exc
    host = f'127.0.0.1:{http.server_port}'
    worker = Thread(target=http.serve_forever, name='loot-preview', daemon=True)
    try:
        worker.start()
        yield 'http://' + host
    finally:
        if worker.is_alive():
            http.shutdown()
            worker.join()
        http.server_close()


def embedded_origin():
    """Start once on the first upload or statistics request. Scanning alone stays offline."""
    global _origin
    key = preview_identity()
    with _lock:
        if _origin is None:
            _origin = _services.enter_context(serve(preview_dir() / 'loot-preview.sqlite3', key=key))
        return _origin


def close_embedded():
    global _origin
    with _lock:
        _services.close()
        _origin = None


atexit.register(close_embedded)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('desktop', type=Path)
    opts = parser.parse_args()
    desktop = opts.desktop.resolve(strict=True)
    # Keep the original fixed-port launcher for older clients that store an origin-based checkpoint.
    with serve(desktop.parent / 'loot-preview.sqlite3', 18796) as origin:
        env = dict(os.environ, JX3BLA_LOOT_ORIGIN=origin)
        return subprocess.run([str(desktop)], cwd=desktop.parent, env=env).returncode


if __name__ == '__main__':
    raise SystemExit(main())
