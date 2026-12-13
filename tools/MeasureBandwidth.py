"""Measure a local rate.dat against the old response and the new loopback API."""
import argparse
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from werkzeug.serving import make_server

import server
from tools import Preload


def measure(path):
    with path.open(encoding="utf-8-sig") as stream:
        cache = json.load(stream)
    snapshot = server._Percentiles(cache["edition"])
    snapshot.update(cache["data"])
    with server.app.app_context():
        legacy = server.jsonify(result="success", rateEdition=snapshot.edition, data=snapshot)
        legacy_size = len(legacy.get_data())
    del legacy
    started = monotonic()
    raw, _ = snapshot.desktop_download(False)
    compressed, _ = snapshot.desktop_download(True)
    prepared = monotonic() - started
    groups = Counter()
    for key in snapshot:
        fields = key.split("-")
        if len(fields) == 6 and fields[1] in server.RANK_MAP_IDS and fields[-1] in server.RANK_GAME_EDITIONS:
            groups[fields[1] + "-" + fields[-1]] += 1

    # Serve just the immutable local sample. No credentials, production hosts or SQL.
    with TemporaryDirectory() as directory, patch.object(server, "_percentile_snapshot", return_value=snapshot), \
            patch.object(server.pymysql, "connect", side_effect=AssertionError("database forbidden")), \
            make_server("127.0.0.1", 0, server.app, threaded=True) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            target = Path(directory) / "rate.dat"
            url = "http://127.0.0.1:%d/getPercentInfo" % http.server_port
            opener = build_opener(ProxyHandler({}))
            received = []

            def local_get(request, timeout):
                if request.full_url != url:
                    raise ValueError("Non-local URL")
                response = opener.open(request, timeout=timeout)
                received.append((response.headers.get("Content-Encoding"), int(response.headers["Content-Length"])))
                return response

            with patch.object(Preload, "get_writable_path", return_value=target), \
                    patch.object(Preload, "get_api_url", return_value=url), \
                    patch.object(Preload.urllib.request, "urlopen", side_effect=local_get):
                started = monotonic()
                result = Preload.refresh_rate_cache(snapshot.edition, (-1, {}))
                elapsed = monotonic() - started
                if (result != Preload.read_rate_cache() or result != Preload.refresh_rate_cache(snapshot.edition, result)
                        or received != [("gzip", len(compressed))] or result[0] != int(snapshot.edition)
                        or len(result[1]) != sum(groups.values()) or result[1] != json.loads(raw)["data"]
                        or any(snapshot.get(k) != v for k, v in result[1].items())):
                    raise ValueError("Percentile download or cache mismatch")
        finally:
            http.shutdown()
            thread.join()
    return dict(rateEdition=snapshot.edition, groups=len(snapshot), desktopGroups=groups,
                legacyBytes=legacy_size, desktopBytes=len(raw), gzipBytes=len(compressed),
                reductionPercent=round(100 * (1 - len(compressed) / legacy_size), 3),
                prepareSeconds=round(prepared, 3), loopbackAndSaveSeconds=round(elapsed, 3),
                sameEditionRequests=len(received) - 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    print(json.dumps(measure(parser.parse_args().cache), indent=2))
