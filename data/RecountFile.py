"""Read and serialize the CNDK/Lua data tables used by Mingyi Recount history."""
import re
import struct
import zlib
from os import fstat
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path


HEADER = struct.Struct("<4sIII")
_HISTORY = re.compile(r"(?P<stamp>\d{4}(?:-\d{2}){5})_(?P<boss>.+)_(?P<time>\d+(?:\.\d+)?)\.fstt\.jx3dat$", re.I)
_NUMBER = rb"-?\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?"
# Avoid nested variable-length repetition when an invalid quoted string has no closing quote.
_STRING = rb'"[^"\\\r\n]*(?:\\[\s\S][^"\\\r\n]*)*"'
_IDENTITY = re.compile(rb'return \{(' + _STRING + rb'),\s*(?:\[2\]\s*=\s*)?(' + _STRING + rb')\s*[,}]')
_ITEM = re.compile(rb"\s*(?:\[\s*(" + _STRING + rb"|" + _NUMBER + rb")\s*\]\s*=\s*)?("
                   + _STRING + rb"|" + _NUMBER + rb"|true|false|nil|\{)")
_END = re.compile(rb"\s*([,;}])\s*")
_ESCAPES = {b"a": 7, b"b": 8, b"f": 12, b"n": 10, b"r": 13, b"t": 9, b"v": 11}


def parsed_uuid(uuid):
    return uuid + "::JX3BLA-PARSED"


def encounter_title(uuid_literal, boss_literal, expected=None):
    """Decode the two fields together, checking the recording's UUID against the JCL when known."""
    uuid_raw, boss_raw = string_bytes(uuid_literal), string_bytes(boss_literal)
    for encoding in ("utf8", "gb18030"):
        try:
            uuid = uuid_raw.decode(encoding)
            boss = boss_raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if expected is not None and uuid != expected:
            continue
        if boss_raw.isascii() and uuid_raw.isascii():
            encoding = "gb18030"
        if not boss or re.search(r'[<>:"/\\|?*\x00-\x1f]|（解析(?:·[^）]*)?）$', boss):
            raise ValueError("不能为此茗伊文件生成解析副本名")
        return encoding, boss + "（解析）"
    raise ValueError("茗伊存档与 JCL 的战斗编号或编码不符")


def parsed_recount_path(source_path, jcl_path=None, uuid=None):
    path = Path(source_path)
    match = _HISTORY.fullmatch(path.name)
    raw = read_payload(path)
    header = _IDENTITY.match(raw)
    if match and header:
        first, second = header.groups()
    else:
        fields = table_fields(raw[7:])
        first, second = fields[1], fields[2]
    if match:
        stamp, duration = match["stamp"], match["time"]
    else:
        recorded = re.match(r"\d{4}(?:-\d{2}){5}", Path(jcl_path).name) if jcl_path else None
        stamp = recorded[0] if recorded else datetime.fromtimestamp(
            int(fields[4]), timezone(timedelta(hours=8))).strftime("%Y-%m-%d-%H-%M-%S")
        duration = ceil(float(fields[6]))
    _, title = encounter_title(first, second, uuid)
    return path.with_name(f"{stamp}_{title}_{duration}.fstt.jx3dat")


def read_payload(path):
    with path.open("rb") as stream:
        header = stream.read(HEADER.size)
        if len(header) != HEADER.size:
            raise ValueError("incomplete Recount header")
        magic, checksum, size, stored = HEADER.unpack(header)
        if magic != b"CNDK" or size != stored or fstat(stream.fileno()).st_size != HEADER.size + size:
            raise ValueError("incomplete Recount companion")
        raw = stream.read()
    if len(raw) != size:
        raise ValueError("incomplete Recount companion")
    if zlib.crc32(raw) != checksum or not raw.startswith(b'return {"') or not raw.rstrip().endswith(b"}"):
        raise ValueError("invalid Recount companion")
    return raw


def pack_payload(raw):
    return HEADER.pack(b"CNDK", zlib.crc32(raw), len(raw), len(raw)) + raw


def decode_text(raw):
    try:
        return raw.decode("utf8")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


def string_bytes(literal):
    """Undo Lua escapes before decoding the game code page (a GBK trail byte may be 0x5c)."""
    if not literal.startswith(b'"') or not literal.endswith(b'"'):
        raise ValueError("expected Recount string")
    def unescape(match):
        escaped = match[1]
        if escaped.isdigit():
            return bytes([int(escaped)])
        return bytes([_ESCAPES[escaped]]) if escaped in _ESCAPES else escaped
    return re.sub(rb"\\(\d{1,3}|[\s\S])", unescape, literal[1:-1])


def _scan_table(raw, pos, depth, result=None):
    """Validate only table constructors and scalar literals. Never execute source text."""
    if depth > 100:
        raise ValueError("too many nested Recount tables")
    while pos < len(raw) and raw[pos:pos+1].isspace():
        pos += 1
    if raw[pos:pos+1] == b"}":
        return pos + 1
    implicit = 0
    while pos < len(raw):
        match = _ITEM.match(raw, pos)
        if not match:
            raise ValueError("invalid Recount table entry")
        start = match.start(2)
        end = match.end()
        if raw[start] == ord("{"):
            end = _scan_table(raw, end, depth + 1)
        if result is not None:
            if match[1] is None:
                implicit += 1
                key = implicit
            else:
                key = match[1]
                key = string_bytes(key) if key.startswith(b'"') else int(key)
            if key in result:
                raise ValueError("duplicate Recount key")
            result[key] = raw[start:end]
        tail = _END.match(raw, end)
        if not tail:
            raise ValueError("invalid Recount field separator")
        pos = tail.end()
        if tail[1] == b"}":
            return pos
        if raw[pos:pos+1] == b"}":
            return pos + 1
    raise ValueError("incomplete Recount table")


def table_fields(raw):
    """Return top-level values verbatim. Numeric keys and byte-string keys stay distinct."""
    raw = raw.strip()
    if not raw.startswith(b"{"):
        raise ValueError("expected Recount table")
    fields = {}
    if _scan_table(raw, 1, 0, fields) != len(raw):
        raise ValueError("unexpected content after Recount table")
    return fields


def lua_string(text, encoding):
    raw = text.encode(encoding)
    raw = raw.replace(b"\\", b"\\\\").replace(b'"', b'\\"')
    return b'"' + re.sub(rb"[\x00-\x1f\x7f]", lambda m: b"\\%03d" % m[0][0], raw) + b'"'


def lua(value, encoding):
    if isinstance(value, str):
        return lua_string(value, encoding)
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if isinstance(value, (int, float)):
        return str(value).encode("ascii")
    if isinstance(value, (list, tuple)):
        return b"{" + b",".join(lua(v, encoding) for v in value) + b"}"
    return b"{" + b",".join(b"[" + lua(k, encoding) + b"]=" + lua(v, encoding) for k,v in value.items()) + b"}"
