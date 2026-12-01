"""Decode the desktop's combined replay form before opening an upload transaction."""
import gzip
import io
import json
import zlib

from flask import abort, request


def _gzip_form():
    if request.mimetype != 'application/x-www-form-urlencoded':
        abort(415, description='Expected a URL-encoded form.')
    # request.stream enforces the configured limit on the transmitted body.
    # Independently limit the decompressed form, including URL-encoding overhead.
    limits = (request.max_content_length, request.max_form_memory_size)
    limit = min((size for size in limits if size is not None), default=200 * 1024 * 1024)
    with io.BytesIO() as decoded:
        try:
            with gzip.GzipFile(fileobj=request.stream, mode='rb') as source:
                while True:
                    remaining = limit - decoded.tell()
                    chunk = source.read(min(64 * 1024, remaining + 1))
                    if len(chunk) > remaining:
                        abort(413)
                    if not chunk:
                        break
                    decoded.write(chunk)
        except (gzip.BadGzipFile, EOFError, zlib.error):
            abort(400, description='Invalid gzip request body.')
        size = decoded.tell()
        decoded.seek(0)
        _, form, _ = request.make_form_data_parser().parse(decoded, request.mimetype, size)
        return form


def read_combined_upload():
    encoding = request.headers.get('Content-Encoding', '').strip().lower()
    if encoding == 'gzip':
        form = _gzip_form()
    elif encoding in ('', 'identity'):
        form = request.form
    else:
        abort(415, description='Unsupported Content-Encoding.')
    try:
        batch = json.loads(form['jdata'])
    except (ValueError, RecursionError):
        abort(400, description='Invalid jdata JSON.')
    if not isinstance(batch, dict) or not isinstance(batch.get('data'), list):
        abort(400, description='Expected a combined upload batch.')
    for item in batch['data']:
        if not isinstance(item, dict) or not isinstance(item.get('type'), str):
            abort(400, description='Invalid batch item.')
        if item['type'] in ('battle', 'replay') and ('id' not in item or not isinstance(item.get('data'), dict)):
            abort(400, description='Missing batch item ID or data.')
    return batch
