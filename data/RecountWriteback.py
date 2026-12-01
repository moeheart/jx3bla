"""Pair completed JCL replays with native Recount history and publish each fight once."""
import os
import re
import sqlite3
import tempfile
import threading
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from data.PanelHealing import is_parsed_history
from data.RecountFile import HEADER, decode_text, read_payload, string_bytes
from data.ReplayLibrary import fingerprint
from tools.Attribute import CURRENT_GAME_EDITION
from tools.Names import GAMEEDITION_RAW, MAP_TRADITIONAL, getGameEditionFromTime, getIDFromMap, getJclEncounter


def scope_allowed(map_name, config, started):
    general = config.item['general']
    if not general.get('recountwriteback', 0):
        return False
    if general.get('recountwritebacknoncurrent', 0):
        return True
    name = str(map_name)
    map_id = name if name.isdigit() else getIDFromMap(MAP_TRADITIONAL.get(name, name))
    if not started or map_id not in GAMEEDITION_RAW[str(CURRENT_GAME_EDITION)][1]:
        return False
    # Several periods (including the test server) share the very same map IDs.
    current = getGameEditionFromTime(map_id, time.time())
    return current != '0' and getGameEditionFromTime(map_id, started) == current


def encounter_identity(info):
    markers = getattr(info, 'recountMarkers', ())
    ids = {m[1] for m in markers}
    if len(ids) == 1 and any(not m[0] and m[5] > 0 for m in markers):
        for opened, uuid, started, *_ in markers:
            if opened and uuid:
                return uuid, started
    return None


def _jcl_start(path):
    """Older cached reports have no recording UUID. Read the native start marker only."""
    with path.open('rb') as stream:
        for line in stream:
            cols = line.split(b'\t', 5)
            if len(cols) == 6 and cols[4] == b'1':
                match = re.match(br'\{(?:true|1),"([^"]+)"', cols[5])
                if match and cols[2].isdigit():
                    return decode_text(match[1]), int(cols[2])
    return None


@lru_cache(maxsize=4096)
def _file_uuid(path, stamp):
    with path.open('rb') as stream:
        header = stream.read(HEADER.size)
        if len(header) != HEADER.size:
            return None
        magic, _, payload, stored = HEADER.unpack(header)
        if magic != b'CNDK' or payload != stored or stored + HEADER.size != stamp[0]:
            return None
        match = re.match(br'return \{("[^"\\]*(?:\\.[^"\\]*)*"),', stream.read(4096))
        return string_bytes(match[1]) if match else None


@lru_cache(maxsize=4096)
def _encoded_ids(uuid):
    # Some valid GB18030 identifiers also decode as a different valid UTF-8 string.
    return tuple(dict.fromkeys((uuid.encode('utf8'), uuid.encode('gb18030'))))


@lru_cache(maxsize=64)
def _listing(directory, modified):
    by_stamp = defaultdict(list)
    for path in directory.glob('*.fstt.jx3dat'):
        if not is_parsed_history(path):
            by_stamp[path.name[:19]].append(path)
    return by_stamp


@lru_cache(maxsize=32)
def _uuid_index(directory, modified):
    # For imported/renamed files, scan headers once per directory change. A file
    # still being written can finish in place without changing the directory mtime.
    matches = defaultdict(list)
    for paths in _listing(directory, modified).values():
        for path in paths:
            try:
                uuid = _file_uuid(path, fingerprint(path))
            except (OSError, ValueError):
                uuid = None
            matches[uuid].append(path)
    return matches


@lru_cache(maxsize=256)
def _valid_payload(path, stamp):
    try:
        read_payload(path)
        return True
    except ValueError:
        return False


def _match(paths, uuid):
    for path in paths:
        try:
            stamp = fingerprint(path)
            if _file_uuid(path, stamp) in _encoded_ids(uuid) and _valid_payload(path, stamp):
                return path
        except (OSError, ValueError):
            continue
    return None


def _related_dirs(jcl, install):
    folder = jcl.parent
    if folder.name.lower() == 'combat_logs':
        yield folder.parent / 'fight_stat'
    # A backup/import may live far from the installed game. Prefer its actual game history.
    from FileLookUp import FileLookUp
    lookup = FileLookUp()
    lookup.jx3path = install
    root = lookup.getDataFolder()
    if root:
        yield from Path(root).glob('*/userdata/fight_stat')
    yield folder / 'fight_stat'
    yield folder


def find_native(jcl, identity, install):
    uuid, started = identity
    stamp = datetime.fromtimestamp(started, timezone(timedelta(hours=8))).strftime('%Y-%m-%d-%H-%M-%S')
    prefixes = (stamp, jcl.name[:19])
    # Try the usual timestamp first. UUID also identifies renamed copies and clock offsets.
    seen = set()
    for directory in _related_dirs(jcl, install):
        if directory in seen:
            continue
        seen.add(directory)
        try:
            modified = directory.stat().st_mtime_ns
            if time.time_ns() - modified < 2_000_000_000:
                # The recorder may create multiple files in one directory timestamp tick.
                modified = (modified, int(time.monotonic()))
            by_stamp = _listing(directory, modified)
            for prefix in prefixes:
                found = _match(by_stamp.get(prefix, ()), uuid)
                if found:
                    return found
            index = _uuid_index(directory, modified)
            for raw_id in (*_encoded_ids(uuid), None):
                found = _match(index.get(raw_id, ()), uuid)
                if found:
                    return found
        except (OSError, ValueError):
            continue
    return None


def _publish_new(src, dest):
    """Atomically make complete bytes visible. An existing name always wins."""
    if os.name == 'nt':
        os.rename(src, dest)  # on Windows rename refuses to replace an existing file
    else:
        os.link(src, dest)
        src.unlink()


class RecountWriteback:
    def __init__(self, db_path):
        self.path = Path(db_path)
        self.pending_hint = self.path.is_file()
        self.pending_lock = threading.Lock()
        self.failed = {}

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10)
        db.execute('''CREATE TABLE IF NOT EXISTS writes (
            uuid TEXT PRIMARY KEY, jcl TEXT NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL,
            started INTEGER NOT NULL, output TEXT, map_name TEXT)''')
        if not any(column[1] == 'map_name' for column in db.execute('PRAGMA table_info(writes)')):
            with db:
                db.execute('BEGIN IMMEDIATE')
                if not any(column[1] == 'map_name' for column in db.execute('PRAGMA table_info(writes)')):
                    db.execute('ALTER TABLE writes ADD COLUMN map_name TEXT')
        return db

    def done(self, uuid):
        if not self.path.exists():
            return False
        with closing(self._connect()) as db:
            return bool(db.execute('SELECT output FROM writes WHERE uuid=? AND output IS NOT NULL',(uuid,)).fetchone())

    def remember(self, path, stamp, identity, map_name):
        if not identity or not stamp:
            return False
        uuid, started = identity
        with closing(self._connect()) as db, db:
            db.execute('''INSERT INTO writes(uuid,jcl,size,mtime,started,map_name) VALUES (?,?,?,?,?,?)
                ON CONFLICT(uuid) DO UPDATE SET jcl=excluded.jcl,size=excluded.size,mtime=excluded.mtime,
                started=excluded.started,map_name=excluded.map_name WHERE writes.output IS NULL''',
                (uuid, str(path), *stamp, started, map_name))
            pending = db.execute('SELECT output IS NULL FROM writes WHERE uuid=?',(uuid,)).fetchone()[0]
        if pending:
            with self.pending_lock:
                self.pending_hint = True
        return bool(pending)

    def remember_cached(self, path, stamp, snapshot, config):
        identity = (snapshot.recountIdentity if hasattr(snapshot, 'recountIdentity') else _jcl_start(path))
        map_name = getattr(snapshot, 'mapDetail', None)
        if not map_name or map_name == '未知':
            map_name = getJclEncounter(path)[0]
        if not identity or not scope_allowed(map_name, config, identity[1]):
            return False
        return self.remember(path, stamp, identity, map_name)

    def complete(self, path, stamp, actor, config):
        identity = encounter_identity(actor.bld.info)
        map_name = getattr(actor.bld.info, 'map', None)
        if not identity or not scope_allowed(map_name, config, identity[1]):
            return None
        if self.remember(path, stamp, identity, map_name):
            native = find_native(path, identity, config.item['general'].get('jx3path', ''))
            if native is not None:
                return self._write(native, actor, path, stamp, identity[0],
                                   permitted=lambda: scope_allowed(map_name, config, identity[1]))
        return None

    def _write(self, native, actor, jcl, stamp, uuid, *, permitted=lambda: True):
        from data.RecountExport import parsed_recount_path, parsed_uuid, render_recount
        if self.done(uuid) or not permitted():
            return None
        native_stamp = fingerprint(native)
        dest = parsed_recount_path(native, jcl, uuid)
        output = render_recount(native, actor)
        if fingerprint(native) != native_stamp or fingerprint(jcl) != stamp:
            raise ValueError('战斗记录在回写期间发生变化，将在文件稳定后重试。')
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix='.jx3bla-', suffix='.tmp',delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(output)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            with closing(self._connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT output FROM writes WHERE uuid=?',(uuid,)).fetchone()
                if row is None or row[0] is not None or not permitted():
                    return None
                try:
                    _publish_new(tmp, dest)
                except FileExistsError:
                    existing = _file_uuid(dest, fingerprint(dest))
                    if existing in _encoded_ids(parsed_uuid(uuid)):
                        # Recover after a crash between publishing the file and committing the receipt.
                        read_payload(dest)
                    elif existing in _encoded_ids(uuid + '::JX3BLA-PROBE'):
                        # The early aggregate-only probe used the same canonical filename.
                        # Keep the verified old derivative, including when publication is interrupted.
                        read_payload(dest)
                        backup = dest.parent / '警长旧解析备份'
                        backup.mkdir(exist_ok=True)
                        _publish_new(dest, backup / dest.name)
                        try:
                            _publish_new(tmp, dest)
                        except OSError:
                            if not dest.exists():
                                _publish_new(backup / dest.name, dest)
                            raise
                    else:
                        raise ValueError(f'同名文件已存在，已保留：{dest.name}') from None
                db.execute('UPDATE writes SET output=? WHERE uuid=?',(str(dest),uuid))
            return dest
        finally:
            tmp.unlink(missing_ok=True)

    def retry(self, config, library, version, permitted, on_error):
        """Recover late sidecars and old cache hits without performing uploads or changing a desktop replay."""
        from data.ReplaySession import ReplaySession
        if not self.pending_hint or not permitted():
            return
        with closing(self._connect()) as db:
            jobs = db.execute('SELECT uuid,jcl,size,mtime,started,map_name FROM writes WHERE output IS NULL').fetchall()
        for uuid, name, size, mtime, started, map_name in jobs:
            if not permitted():
                return
            path = Path(name)
            map_name = map_name or getJclEncounter(path)[0]
            if not scope_allowed(map_name, config, started):
                continue
            key = None
            try:
                stamp = size, mtime
                if not path.is_file() or fingerprint(path) != stamp:
                    continue
                native = find_native(path, (uuid, started), config.item['general'].get('jx3path', ''))
                if native is None:
                    continue
                key = (native, fingerprint(native), stamp)
                failure = self.failed.get(uuid)
                if (failure and failure[0] == key and time.monotonic() < failure[1]) or self.done(uuid):
                    continue
                session = ReplaySession()
                session.cancel_requested = lambda: not permitted() or not scope_allowed(map_name, config, started)
                previous = library.previous_equipment(path, version)
                if previous:
                    session.playerEquipment, session.playerEquipmentAnalysed, session.playerEquipmentOwners = previous
                actor = session.analyse(path, config, recount_only=True)
                if actor is None or encounter_identity(actor.bld.info) != (uuid, started):
                    raise ValueError('复盘未能确认完整的同一场战斗。')
                actual_map = getattr(actor.bld.info, 'map', None)
                if actual_map and actual_map != map_name:
                    # Older pending rows or imported cache headers may have incomplete map metadata.
                    self.remember(path, stamp, (uuid, started), actual_map)
                self._write(native, actor, path, stamp, uuid, permitted=lambda:
                            permitted() and scope_allowed(actual_map, config, started))
                self.failed.pop(uuid, None)
            except Exception as exc:
                if permitted() and scope_allowed(map_name, config, started):
                    previous = self.failed.get(uuid)
                    self.failed[uuid] = (key, time.monotonic() + 60, str(exc))
                    if not previous or previous[0] != key or previous[2] != str(exc):
                        on_error(path.name, str(exc))
        with self.pending_lock, closing(self._connect()) as db:
            self.pending_hint = db.execute('SELECT 1 FROM writes WHERE output IS NULL LIMIT 1').fetchone() is not None
