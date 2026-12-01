"""Run a packaged desktop preview against a persistent, loopback-only loot service."""
import argparse
import os
from pathlib import Path
import subprocess
from threading import Thread

from flask import Flask
from werkzeug.serving import make_server

from serverFunc.LootRates import api


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('desktop', type=Path)
    opts = parser.parse_args()
    desktop = opts.desktop.resolve(strict=True)
    root = Path(__file__).resolve().parents[1]
    app = Flask(__name__, template_folder=str(root / 'templates'), static_folder=str(root / 'static'))
    app.config.update(LOOT_DATABASE=str(desktop.parent / 'loot-preview.sqlite3'), LOOT_LOCAL_HTTP=True)
    app.register_blueprint(api)
    # A stable origin lets the browser reuse its session and the desktop resume its checkpoint.
    http = make_server('127.0.0.1', 18796, app, threaded=True)
    worker = Thread(target=http.serve_forever, daemon=True)
    worker.start()
    try:
        env = dict(os.environ, JX3BLA_LOOT_ORIGIN='http://127.0.0.1:18796')
        return subprocess.run([str(desktop)], cwd=desktop.parent, env=env).returncode
    finally:
        http.shutdown()
        worker.join()
        http.server_close()


if __name__ == '__main__':
    raise SystemExit(main())
