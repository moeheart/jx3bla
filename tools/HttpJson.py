"""Desktop downloads. Older API servers always return uncompressed JSON."""
import gzip
import http.client
import json
import urllib.request
import zlib


def json_request(url):
    return urllib.request.Request(url, headers={"Accept-Encoding": "gzip"})


def read_http_json(response, limit=200 * 1024 * 1024):
    # The old unfiltered percentile table alone was over 112 MiB.
    headers = getattr(response, "headers", {})
    encoding = headers.get("Content-Encoding", "").strip().lower()
    length = headers.get("Content-Length")
    if length is not None and not 0 <= int(length) <= limit:
        raise ValueError("下载数据过大")
    try:
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=response) as stream:
                body = stream.read(limit + 1)
        elif encoding in ("", "identity"):
            body = response.read(limit + 1)
            if length is not None and len(body) != int(length):
                raise ValueError("下载数据不完整")
        else:
            raise ValueError("不支持的下载编码")
    except (gzip.BadGzipFile, EOFError, zlib.error, http.client.IncompleteRead) as exc:
        raise ValueError("下载数据损坏或不完整") from exc
    if len(body) > limit:
        raise ValueError("解压后的数据过大")
    return json.loads(body)
