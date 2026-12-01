"""Inspect and update the on-disk MY options used by raid replay."""
from __future__ import annotations

import os
import re
import sqlite3
import struct
import uuid
import zlib
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from data.RecountFile import HEADER, decode_text, string_bytes, table_fields
from tools.ResourcePath import get_writable_path


# Same-build MY_CombatLogs / MY_Recount registrations. Missing keys inherit these defaults.
_OPTIONS = {
    'MY_CombatLogs.bEnable': ('战斗事件记录', False),
    'MY_CombatLogs.bEnableInDungeon': ('在秘境地图中启用', False),
    'MY_CombatLogs.bNearbyAll': ('保存所有角色记录', True),
    'MY_Recount.bEnable': ('记录战斗统计数据', False),
    'MY_Recount.bSaveHistoryOnExFi': ('脱离战斗时保存数据', False),
}
_SAVE = 'MY_Recount.bSaveHistoryOnExFi'
_ROLE = re.compile(r'([0-9]+)@([a-z][a-z0-9_]*)', re.I)
_INFO = re.compile(r'(?:[,{])\s*(uid|name|server|region|server_origin|region_origin)\s*=\s*(?:"([^"]*)"|(\d+))')
_SCHEMA = 'CREATE TABLE data (key NVARCHAR(256) NOT NULL, value BLOB, PRIMARY KEY (key))'
# EncodeByteData({v='', d=true}): two string-keyed fields. Lua may enumerate them in either order.
_TABLE = b't\x02\x00'
_VERSION = b's\x01\x00vs\x00\x00'
_DATA = b's\x01\x00db'
_TRUE = _TABLE + _VERSION + _DATA + struct.pack('<i', 1)
_BOOL = {}
for _value in (False, True):
    _field = _DATA + struct.pack('<i', _value)
    _BOOL[_TABLE + _VERSION + _field] = _value
    _BOOL[_TABLE + _field + _VERSION] = _value


@dataclass(frozen=True)
class RoleStatus:
    ok: bool
    missing: tuple[str, ...] = ()
    error: str = ''


@dataclass(frozen=True)
class ApplyResult:
    roles: int
    updated_files: int
    changed_keys: int
    errors: tuple[str, ...]
    backup_dir: str


def _roles(root):
    return sorted(p for p in root.iterdir() if _ROLE.fullmatch(p.name) and p.is_dir())


def _info(role):
    path = role / 'info.jx3dat'
    if not path.is_file():
        return {}
    text = decode_text(path.read_bytes())
    info = {k: s or n for k, s, n in _INFO.findall(text)}
    if info.get('uid', role.name.split('@')[0]) != role.name.split('@')[0]:
        raise ValueError('角色资料中的 UID 与目录不一致')
    return info


def _selector(path):
    raw = path.read_bytes()
    if raw.startswith(b'CNDK') and len(raw) >= HEADER.size:
        _, crc, size, stored = HEADER.unpack_from(raw)
        payload = raw[HEADER.size:]
        if len(payload) != stored or size != stored or crc != zlib.crc32(payload):
            raise ValueError(f'无法读取共享设置文件 {path.name} 的编码或校验值')
        raw = payload
    raw = raw.removeprefix(b'\xef\xbb\xbf').strip()
    content = re.fullmatch(rb'return\s*(.+?)\s*;?', raw, re.S)
    if content is None:
        raise ValueError(f'无法识别共享设置文件 {path.name} 的编码')
    return content[1]


def _component(value):
    if (not value or value.endswith(('.', ' ')) or re.search(r'[<>:"/\\|?*\x00-\x1f]', value)
            or re.fullmatch(r'(CON|AUX|PRN|NUL|COM[1-9]|LPT[1-9])(\..*)?', value, re.I)):
        raise ValueError('配置使用了无效的目录名')
    return value


def _exists(path):
    # A permissions error must never look like a missing selector and change the chosen database.
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def _routes(root, role, writeback):
    info = _info(role)
    edition = role.name.split('@')[1]
    global_config = root / ('!all-users@' + edition) / 'config'
    local_config = role / 'config'
    selector = local_config / 'usersettings-preset.jx3dat'
    if not _exists(selector):
        selector = global_config / selector.name
    preset = decode_text(string_bytes(_selector(selector))) if _exists(selector) else ''
    preset_db = local_config / 'settings.db'
    if preset:
        directory = global_config / 'settings' / _component(preset)
        preset_db = directory / 'role' / 'settings.db'
        legacy = directory / 'role.db'  # MY moves this file when the preset is next loaded.
        if _exists(legacy):
            if _exists(preset_db):
                raise ValueError('共享方案同时存在新版及旧版角色库')
            preset_db = legacy
    redirects = local_config / 'usersettings-location-override.jx3dat'
    overrides = table_fields(_selector(redirects)) if _exists(redirects) else {}
    by_file = defaultdict(list)
    for key in _OPTIONS:
        if key == _SAVE and not writeback:
            continue
        location = overrides.get(key.encode('ascii'), b'0')
        if location == b'0':
            target = preset_db
        elif location == b'1':
            target = local_config / 'settings.db'
        elif location == b'2':
            # Storage.Path.lua stores the origin region in server_origin and vice versa.
            region = info.get('server_origin') or info.get('region')
            server = info.get('region_origin') or info.get('server')
            if not region or not server:
                raise ValueError('缺少定位区服共享配置所需的区服资料')
            target = root / f'#{_component(region)}_{_component(server)}@{edition}' / 'config' / 'settings.db'
        elif location == b'3':
            target = global_config / 'settings.db'
        else:
            raise ValueError(f'无法识别「{_OPTIONS[key][0]}」的存储位置')
        target = target.resolve()
        if not target.is_relative_to(root):
            raise ValueError('配置路径超出了茗伊数据目录')
        by_file[target].append(key)
    return by_file


def _database(path, mode):
    return sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True, timeout=1.5)


def _missing(conn, keys):
    if conn is None:
        values = {}
    else:
        params = ','.join('?' for _ in keys)
        values = dict(conn.execute(f'SELECT key,value FROM data WHERE key IN ({params})', tuple(keys)))
    missing = []
    for key in keys:
        label, default = _OPTIONS[key]
        if key in values and values[key] not in _BOOL:
            raise ValueError(f'无法识别「{label}」的存储格式')
        if not (_BOOL[values[key]] if key in values else default):
            missing.append(key)
    return missing


def _read_missing(path, keys):
    if not _exists(path):
        return _missing(None, keys)
    with closing(_database(path, 'ro')) as db:
        if not db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
            return _missing(None, keys)
        return _missing(db, keys)


def _select(root, role):
    uid = getattr(role, 'uid', '')
    folder = getattr(role, 'folder', None)
    if folder is not None:
        owner = Path(folder).resolve().parent.parent
        identity = _ROLE.fullmatch(owner.name)
        if identity and owner.parent == root and (not uid or uid == identity[1]):
            return owner
    value = str(uid or getattr(role, 'name', role))
    if isinstance(role, (str, Path)) and Path(role).is_absolute():
        owner = Path(role).resolve()
        if owner.parent != root:
            raise ValueError('角色目录不属于当前茗伊数据目录')
        value = owner.name
    choices = _roles(root)
    found = [p for p in choices if p.name == value or p.name.split('@')[0] == value]
    if not found and value and not re.search(r'[/\\]', value):
        found = [p for p in choices if _info(p).get('name') == value or (p / value).is_dir()]
    if len(found) != 1:
        raise ValueError('无法确定当前角色对应的茗伊配置目录')
    return found[0]


def check_role(root, role, writeback=False):
    """Check the selected character's effective disk settings without opening a writer."""
    try:
        if not root or not role:
            raise ValueError('尚未定位茗伊数据目录或角色')
        base = Path(root).resolve()
        routes = _routes(base, _select(base, role), writeback)
        missing = tuple(_OPTIONS[key][0] for path, keys in routes.items() for key in _read_missing(path, keys))
        return RoleStatus(not missing, missing)
    except (OSError, sqlite3.Error, ValueError) as exc:
        return RoleStatus(False, error=str(exc))


def _enable(conn, keys):
    conn.executemany('INSERT INTO data(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     [(key, _TRUE) for key in keys])


def _publish_new(path, keys, backup):
    marker = backup.with_suffix('.db.absent')
    marker.touch(exist_ok=False)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=path.parent, prefix='.jx3bla-') as stage:
            tmp = Path(stage) / 'settings.db'
            missing = _missing(None, keys)
            with closing(_database(tmp, 'rwc')) as conn, conn:
                conn.execute(_SCHEMA)
                _enable(conn, missing)
                if _missing(conn, keys):
                    raise ValueError('新设置库未通过回读')
            # Both operations fail if a concurrent game or helper has already published a file.
            if os.name == 'nt':
                os.rename(tmp, path)
            else:
                os.link(tmp, path)
        return len(missing)
    except Exception:
        marker.unlink()
        raise


def _apply_database(base, path, keys, batch):
    if not _read_missing(path, keys):
        return 0
    backup = batch / path.relative_to(base)
    backup.parent.mkdir(parents=True, exist_ok=True)
    if not _exists(path):
        try:
            return _publish_new(path, keys, backup)
        except FileExistsError:
            if not _exists(path):
                raise
    with closing(_database(path, 'rw')) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        # A new SQLite file has no tables. An existing unrelated database must not be repurposed.
        objects = conn.execute("SELECT type,name FROM sqlite_master WHERE type IN ('table','trigger')").fetchall()
        if objects and (('table', 'data') not in objects or any(kind == 'trigger' for kind, name in objects)):
            raise ValueError('配置库的结构与茗伊设置库不符')
        missing = _missing(conn if objects else None, keys)
        if not missing:
            return 0
        # A separate reader snapshots the committed pre-change database, including a live WAL.
        # BEGIN IMMEDIATE above excludes intervening writers without blocking the snapshot reader.
        with closing(_database(path, 'ro')) as src, closing(_database(backup, 'rwc')) as dest:
            src.backup(dest)
            if dest.execute('PRAGMA quick_check').fetchone() != ('ok',):
                raise ValueError('设置库备份未通过完整性检查')
        if not objects:
            conn.execute(_SCHEMA)
        _enable(conn, missing)
        if _missing(conn, keys):
            raise ValueError('设置写入后未通过回读')
    return len(missing)


def apply_all(root, writeback=False, *, backup_root=None):
    """Update each effective SQLite database once; keep completed databases recoverable on partial failure."""
    errors = []
    count = updated = changed = 0
    backup_dir = ''
    try:
        if not root:
            raise ValueError('尚未定位茗伊数据目录')
        base = Path(root).resolve()
        roles = _roles(base)
        if not roles:
            raise ValueError('没有找到茗伊的本地角色配置')
        count = len(roles)
        backup_parent = Path(backup_root or get_writable_path('backups/mingyi-settings')).resolve()
        batch = backup_parent / (datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8])
        by_file = defaultdict(set)
        for role in roles:
            try:
                for path, keys in _routes(base, role, writeback).items():
                    by_file[path].update(keys)
            except (OSError, ValueError) as exc:
                errors.append(f'{role.name}：{exc}')
        for path, keys in by_file.items():
            try:
                changes = _apply_database(base, path, sorted(keys), batch)
                changed += changes
                updated += bool(changes)
            except (OSError, sqlite3.Error, ValueError) as exc:
                errors.append(f'{path.relative_to(base)}：{exc}')
        if batch.exists():
            backup_dir = str(batch)
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
    return ApplyResult(count, updated, changed, tuple(errors), backup_dir)
