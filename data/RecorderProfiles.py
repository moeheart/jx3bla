"""Resolve recorder roles and their most recent fights from the game's local files."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from data.RecountFile import decode_text


_RESERVED = frozenset("audio cache config export font temporary userdata logs decode curl".split())
_UID_FOLDER = re.compile(r"(\d+)@zhcn(?:_\w+)?", re.I)
_INFO_FIELD = re.compile(r'(?:\{|,)\s*(uid|name|server)\s*=\s*(?:"([^"]*)"|(\d+))')
_STAMP = re.compile(r"\d{4}(?:-\d{2}){5}")
_GAME_TZ = timezone(timedelta(hours=8))
_JCL_MARKER = re.compile(rb'\t1\t\{(?:true|false|1|0),"([^"\r\n]+)"')
_HISTORY_MARKER = re.compile(rb'return \{"([^"\r\n]+)"')
_UID_MARKER = re.compile(rb'^[^:]+::[^:]*::(\d+)::[^"]*::U(\d+)/(\d+)$')


@dataclass(frozen=True)
class RecorderProfile:
    name: str
    folder: Path
    uid: str
    server: str
    last_battle: int | None
    aliases: tuple[str, ...]


def has_futu_record(paths, uid=''):
    """Match the map field and skip imported records with a different known recorder."""
    for path in paths:
        if path.suffix.lower() != ".jcl":
            continue
        parts = path.stem.split("-", 7)
        if len(parts) != 8:
            continue
        name, _, number = parts[6].partition("(")
        if number != "868)" and not name.endswith(("浮屠寂庐", "浮屠寂廬")):
            continue
        if uid:
            try:
                recorder = _recording(path, False)
            except (OSError, ValueError):
                continue
            if recorder and recorder[0] != uid:
                continue
        return True
    return False


def _role_info(path):
    try:
        with path.open('rb') as stream:
            text = decode_text(stream.read(8192))
    except (OSError, UnicodeError):
        return {}
    return {key: quoted or number for key, quoted, number in _INFO_FIELD.findall(text)}


def _file_time(path):
    stamp = _STAMP.match(path.name)
    if stamp:
        try:
            when = datetime.strptime(stamp[0], '%Y-%m-%d-%H-%M-%S')
            return int(when.replace(tzinfo=_GAME_TZ).timestamp())
        except ValueError:
            pass
    return None


def _recording(path, need_name):
    """Only inspect the recorder marker and its own entity; party member names cannot identify a recorder."""
    with path.open('rb') as stream:
        if path.suffix.lower() == '.jcl':
            sample = stream.read(256 * 1024)
            match = _JCL_MARKER.search(sample)
            if not match and len(sample) == 256 * 1024:
                stream.seek(-len(sample), os.SEEK_END)
                sample += b'\n' + stream.read()
                match = _JCL_MARKER.search(sample)
        else:
            header = stream.read(16)
            sample = stream.read(4096) if header.startswith(b'CNDK') else b''
            match = _HISTORY_MARKER.match(sample)
    fields = _UID_MARKER.match(match[1]) if match else None
    if not fields:
        return None
    name = ''
    if need_name:
        player = re.search(rb'\t4\t\{' + fields[3] + rb',"([^"\r\n]+)"', sample)
        if player:
            name = decode_text(player[1]).rsplit('·', 1)[0]
    return fields[2].decode('ascii'), int(fields[1]), name


def _last_fights(account, uid, names):
    times = {}
    identities = {name: set() for name in names}
    files = []
    for directory, pattern in (('combat_logs', '*.jcl'), ('fight_stat', '*.fstt.jx3dat')):
        for path in (account / 'userdata' / directory).glob(pattern):
            if '（解析' not in path.name:
                files.append((_file_time(path), path))
    # Renamed files need their marker read. Native files can be visited newest first.
    files.sort(key=lambda pair: (pair[0] is None, pair[0] or 0, pair[1].name), reverse=True)
    for stamp, path in files:
        if uid and stamp is not None and times and stamp <= times[names[0]]:
            break
        try:
            record = _recording(path, not uid)
        except (OSError, ValueError):
            continue
        if record:
            file_uid, stamp, author = record
            if uid and file_uid != uid:
                continue  # Imported JCLs in another role's directory do occur.
            if author in identities:
                identities[author].add(file_uid)
        else:
            author = ''
        if stamp is None:
            continue
        owner = author or (names[0] if len(names) == 1 else '')
        if owner in names:
            times[owner] = max(times.get(owner, 0), stamp)
    return times, identities


def _profiles(account, folder_name, include_missing):
    folder = account / 'userdata' / folder_name
    if not include_missing and not folder.is_dir():
        return []
    roles = {item.name: item.stat().st_mtime_ns for item in account.iterdir()
             if item.name.casefold() not in _RESERVED and item.is_dir()}
    info = _role_info(account / 'info.jx3dat')
    match = _UID_FOLDER.fullmatch(account.name)
    uid = match[1] if match and info.get('uid', match[1]) == match[1] else ''
    if not roles and not (uid and info.get('name')):
        return []
    if uid:
        # A numeric MY#DATA directory is keyed by the cross-server role UID.
        # Its empty role-name directories can survive multiple moves and renames.
        current = max(roles, key=lambda n: (roles[n], n == info.get('name'), n)) if roles else info['name']
        aliases = tuple(sorted((set(roles) | {info.get('name', '')}) - {'', current}))
        latest, _ = _last_fights(account, uid, [current])
        return [RecorderProfile(current, folder, uid, info.get('server', ''), latest.get(current), aliases)]
    # An arbitrary account/backup folder can contain genuinely different characters.
    latest, identities = _last_fights(account, '', list(roles))
    if info.get('name') in roles and info.get('uid', '').isdigit():
        identities[info['name']].add(info['uid'])
    groups = {}
    for name, ids in identities.items():
        role_uid = next(iter(ids)) if len(ids) == 1 else ''
        groups.setdefault((role_uid, '' if role_uid else name), []).append(name)
    results = []
    for (role_uid, _), names in groups.items():
        current = max(names, key=lambda n: (roles[n], n == info.get('name'), n))
        last = max((latest[n] for n in names if n in latest), default=None)
        server = info.get('server', '') if info.get('name') in names else ''
        results.append(RecorderProfile(current, folder, role_uid, server, last,
                                       tuple(sorted(n for n in names if n != current))))
    return results


def recorder_profiles(root, folder_name='combat_logs', include_missing=False):
    records = []
    try:
        root = Path(root).resolve()
        accounts = os.listdir(root)
    except OSError:
        return []
    for entry in accounts:
        account = root / entry
        if account.is_dir():
            try:
                records.extend(_profiles(account, folder_name, include_missing))
            except OSError:
                continue
    return sorted(records, key=lambda role: (role.last_battle is None, -(role.last_battle or 0),
                                             role.name, role.uid, str(role.folder)))
