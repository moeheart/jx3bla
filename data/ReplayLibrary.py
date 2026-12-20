"""Discover recorder directories and store completed desktop reports outside game folders."""
import hashlib
import json
import os
import sqlite3
import zlib
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from ConfigTools import get_custom_thps
from data.PanelHealing import panel_fingerprint
from data.RecorderProfiles import RecorderProfile, recorder_profiles
from replayer.RaidHealing import RHPS_MODEL_REVISION
from tools.HealingRank import sword_healing_encounter
from tools.Names import getIDFromMap, getGameEditionFromTime
from tools.ReplayRevision import (DONGFANG_REVISION, RDPS_ATTRIBUTION_REVISION, SWORD_ANALYSIS_REVISION,
                                  in_scope as is_luoyang_boss)
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config


def signature(config):
    # Source selection, network identity and window preferences do not change a replay.
    options = {k: v for k, v in config.item.items() if k not in ('general', 'user')}
    # The two old keys represent the same analysis. Keep both in the new key
    # so a reopened library can find either archive without rewriting it.
    hashes = [hashlib.sha256(json.dumps(dict(options, mask=flag), sort_keys=True).encode()).hexdigest()
              for flag in (0, 1)]
    base = 'desktop-9-' + '+'.join(hashes)
    custom = get_custom_thps(config)
    if custom:
        return base + '~thps-' + hashlib.sha256(json.dumps(custom, sort_keys=True).encode()).hexdigest()
    return base


def _version_keys(version):
    base, separator, custom = version.partition('~thps-')
    if base.startswith('desktop-9-') and '+' in base:
        old_plain, old_masked = base.split('+', 1)
        suffix = separator + custom
        return version, old_plain + suffix, 'desktop-9-' + old_masked + suffix
    return version, version, version


def find_recorder_root(installation):
    from FileLookUp import FileLookUp
    lookup = FileLookUp()
    lookup.jx3path = installation
    root = lookup.getDataFolder()
    return Path(root).resolve() if root else None


def discover_recorder_profiles(installation, *, include_missing=False):
    root = find_recorder_root(installation)
    if root is None:
        return []
    roles = recorder_profiles(root, include_missing=include_missing)
    return [role for role in roles if role.folder.is_dir() or
            (role.uid and role.folder.parent.parent.name.partition('@')[0] == role.uid)]


def discover_recorders(installation):
    return [(role.name, role.folder) for role in discover_recorder_profiles(installation)]


def fingerprint(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def same_raid(first, second):
    if first is None or first.parent != second.parent:
        return False
    a, b = first.name.split('-', 7), second.name.split('-', 7)
    return len(a) == len(b) == 8 and a[:3] == b[:3] and a[6] == b[6]


def list_logs(folder):
    result = {}
    for path in folder.iterdir():
        if path.suffix.lower() == '.jcl':
            try:
                if path.is_file():
                    result[path] = fingerprint(path)
            except FileNotFoundError:
                continue
    return dict(sorted(result.items(), key=lambda item: item[0].name, reverse=True))


def log_labels(path, stamp):
    from tools.Names import getJclEncounter
    map_name, boss = getJclEncounter(path.name) if path.suffix.lower() == '.jcl' else ('未知', '未知')
    try:
        # JCL filenames use game time; the catalog displays local time consistently.
        game = datetime.strptime(path.name[:19], '%Y-%m-%d-%H-%M-%S')
        when = game.replace(tzinfo=timezone(timedelta(hours=8))).astimezone()
    except ValueError:
        when = datetime.fromtimestamp(stamp[1] / 1e9)
    return (when.strftime('%Y-%m-%d %H:%M'), path.name if boss == '未知' else boss, map_name)


def _notes(result):
    return dict(potList=result.potList,
                links={name:entry['result']['overall']['shortID']
                       for name,entry in getattr(result,'occResult',{}).items()
                       if entry.get('result',{}).get('overall',{}).get('shortID')})


def header(result):
    tracker = getattr(result, 'combatTracker', {})
    axis = tracker.get('thps', {})
    healing = tracker.get('rhps')
    return dict(bossAnalyseName=result.bossAnalyseName, mapDetail=result.mapDetail, server=result.server,
                timestamp=result.timestamp, battleTime=result.battleTime, win=result.win,
                gameEdition=getGameEditionFromTime(getIDFromMap(result.mapDetail), result.timestamp or 0),
                dongfangRevision=getattr(result, 'detail', {}).get('dongfangRevision'),
                winInferred=bool(getattr(result, 'detail', {}).get('winInferred')),
                panelFingerprint=json.dumps(getattr(result, 'panelFingerprint', ())),
                rdpsAttributionRevision=tracker['rdps'].get('attributionRevision', 1) if tracker.get('rdps') else None,
                rhpsCalculatorRevision=healing.get('calculatorRevision', 1) if healing else None,
                swordAnalysisRevision=healing.get('swordAnalysisRevision') if healing else None,
                thpsParameters={k: axis.get(k) for k in ('halfLifeSeconds', 'share', 'modelRevision')}
                               if axis.get('status') == 'available' else None,
                statDict=[{'name':row['name'],'occ':row.get('occ','0')} for row in result.statDict],
                **_notes(result))


def _needs_victory_check(meta):
    if not isinstance(meta, dict):
        raise TypeError('Expected a replay header')
    checked = meta.get('luoyangVictoryRevision')
    if checked == 3:
        return False
    boss, map_name = meta.get('bossAnalyseName'), meta.get('mapDetail')
    if boss == '田承嗣' and (str(map_name) == '828' or getIDFromMap(map_name) == '828'):
        return bool(meta.get('winInferred') or meta.get('win') in (None, 0, '0'))
    if checked == 2:
        return False
    if meta.get('win') in (None, 0, '0'):
        return is_luoyang_boss(map_name, boss)
    # Older historical analyzers treated an unrecognized map name as zero boss HP.
    historic_map = {'叶葵': '会战弓月城', '尹雪尘': '会战弓月城', '年勒': '太极宫'}.get(boss)
    return bool(historic_map and map_name not in (historic_map, '25人普通' + historic_map,
                                                  '25人英雄' + historic_map))


def _needs_reanalysis(meta, path=None):
    if (getIDFromMap(meta.get('mapDetail')) == '868' and meta.get('bossAnalyseName') == '东方未暝'
            and (meta.get('dongfangRevision') or 0) in range(DONGFANG_REVISION)):
        return True
    # A cached 9.0.7 replay may have the old defense, mechanic verdict or ranking stage.
    if (getGameEditionFromTime(getIDFromMap(meta.get('mapDetail')), meta.get('timestamp') or 0) == '162'
            and meta.get('gameEdition') != '162'):
        return True
    params = get_thps_config(meta.get('mapDetail'), meta.get('bossAnalyseName'))
    expected = dict(params, modelRevision=THPS_MODEL_REVISION) if params else None
    old_rhps = meta.get('rhpsCalculatorRevision', 1) not in (None, RHPS_MODEL_REVISION)
    old_rdps = bool(meta.get('statDict')) and meta.get('rdpsAttributionRevision', 1) not in (None, RDPS_ATTRIBUTION_REVISION)
    old_swords = (meta.get('rhpsCalculatorRevision', 1) is not None
                  and sword_healing_encounter(meta.get('mapDetail'), meta.get('bossAnalyseName'))
                  and meta.get('swordAnalysisRevision') != SWORD_ANALYSIS_REVISION)
    changed_panel = path is not None and meta.get('panelFingerprint', '[]') != json.dumps(panel_fingerprint(path))
    return _needs_victory_check(meta) or meta.get('thpsParameters') != expected or old_rdps or old_rhps or old_swords or changed_panel


def _packed(value):
    return zlib.compress(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode(), 3)


def _unpack(data):
    return json.loads(zlib.decompress(data))


class ReplayLibrary:
    def __init__(self, path):
        self.path = Path(path)

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=8)
        db.execute('''CREATE TABLE IF NOT EXISTS replay (
                    path TEXT PRIMARY KEY, folder TEXT, size INTEGER, stamp INTEGER, version TEXT,
                    summary BLOB, result BLOB, equipment BLOB)''')
        db.execute('CREATE INDEX IF NOT EXISTS replay_folder ON replay(folder,version)')
        return db

    def summaries(self, folder, files, version):
        if not self.path.is_file():
            return {}
        output = {}
        with closing(self._connect()) as db:
            for name, size, stamp, data in db.execute(
                'SELECT path,size,stamp,summary FROM replay WHERE folder=? AND version IN (?,?,?)',
                    (os.path.normcase(str(folder)), *_version_keys(version))):
                path = Path(name)
                if files.get(path) == (size, stamp):
                    try:
                        meta = _unpack(data)
                        if not _needs_reanalysis(meta, path):
                            meta.pop('mask', None)
                            output[path] = SimpleNamespace(**meta)
                    except (TypeError, ValueError, zlib.error):
                        continue
        return output

    def save(self, path, stamp, version, result, session):
        payload = vars(result).copy()
        payload.pop('mask', None)
        history = payload.get('bh')
        if history is not None and not isinstance(history, dict):
            payload['bh'] = {k:getattr(history,k,None) for k in (
                'startTime','finalTime','log','badPeriodDpsLog','badPeriodHealerLog')}
        equipment = [session.playerEquipment, session.playerEquipmentAnalysed, session.playerEquipmentOwners]
        meta = header(result)
        if _needs_victory_check(meta):
            meta['luoyangVictoryRevision'] = 3
        args = (os.path.normcase(str(path)),os.path.normcase(str(path.parent)),*stamp,version,
                _packed(meta),_packed(payload),_packed(equipment))
        with closing(self._connect()) as db, db:
            db.execute('INSERT OR REPLACE INTO replay VALUES (?,?,?,?,?,?,?,?)', args)

    def load(self, path, stamp, version):
        if not self.path.is_file():
            return None
        with closing(self._connect()) as db:
            record = db.execute('SELECT summary,result,equipment FROM replay WHERE path=? AND size=? AND stamp=? AND version IN (?,?,?)',
                                (os.path.normcase(str(path)), *stamp, *_version_keys(version))).fetchone()
        if record:
            try:
                meta = _unpack(record[0])
                if _needs_reanalysis(meta, path):
                    return None
                payload, equipment = map(_unpack, record[1:])
                payload.pop('mask', None)
                for entry in payload.get('occResult', {}).values():
                    entry.get('result', {}).get('overall', {}).pop('mask', None)
                payload['potList'] = meta['potList']
                for name, short_id in meta.get('links', {}).items():
                    if name in payload.get('occResult', {}):
                        payload['occResult'][name]['result']['overall']['shortID'] = short_id
                if isinstance(payload.get('bh'), dict):
                    payload['bh'] = SimpleNamespace(**payload['bh'])
                equipment[2] = {k:tuple(owner) for k,owner in equipment[2].items()}
                return SimpleNamespace(**payload), equipment
            except (KeyError, ValueError, TypeError, zlib.error):
                return None

    def annotations(self, path, stamp):
        """Recover user notes and report links when a new analysis supersedes a saved result."""
        if not self.path.is_file():
            return None
        with closing(self._connect()) as db:
            row = db.execute('SELECT summary FROM replay WHERE path=? AND size=? AND stamp=?',
                             (os.path.normcase(str(path)), *stamp)).fetchone()
        if row:
            try:
                meta = _unpack(row[0])
                if not isinstance(meta, dict):
                    return None
                meta.pop('mask', None)
                return SimpleNamespace(**meta)
            except (TypeError, ValueError, zlib.error):
                return None

    def previous_equipment(self, path, version, after=None):
        if not self.path.is_file() or not same_raid(path, path):
            return None
        # Pre-9 signatures include retired settings. Only the gear observations and their
        # owner/spec evidence survive a migration; current panels are computed on replay.
        legacy_pattern = 'desktop-[678]-*' if version.startswith('desktop-9-') else ''
        # Display-only tHPS parameters do not affect equipment inference within the raid.
        base_versions = _version_keys(version.partition('~thps-')[0])
        custom_patterns = [v + '~thps-*' if v.startswith('desktop-9-') else '' for v in base_versions]
        with closing(self._connect()) as db:
            rows = db.execute('''SELECT path,size,stamp,version FROM replay WHERE folder=? AND
                                 (version IN (?,?,?) OR version GLOB ? OR version GLOB ? OR version GLOB ? OR version GLOB ?)
                                 AND path<? AND path>? ORDER BY path DESC''',
                              (os.path.normcase(str(path.parent)), *base_versions, *custom_patterns, legacy_pattern, os.path.normcase(str(path)),
                               os.path.normcase(str(after)) if after else ''))
            for name, size, stamp, previous_version in rows:
                source = Path(name)
                if source.name[:10] != path.name[:10]:
                    break
                if not same_raid(source, path):
                    continue
                try:
                    if fingerprint(source) == (size, stamp):
                        data = db.execute('SELECT equipment FROM replay WHERE path=?',(name,)).fetchone()
                        equipment = _unpack(data[0])
                        equipment[2] = {k: tuple(owner) for k, owner in equipment[2].items()}
                        if previous_version.partition('~thps-')[0] not in base_versions:
                            equipment[1] = {
                                player: {k: details[k] for k in ('gearOccupations', 'score', 'equipmentScore') if k in details}
                                for player, details in equipment[1].items()
                            }
                        return equipment
                except (OSError, ValueError, TypeError, zlib.error):
                    continue
        return None

    def save_notes(self, path, stamp, version, result):
        key = (os.path.normcase(str(path)), *stamp, *_version_keys(version))
        with closing(self._connect()) as db, db:
            # An edit can race with reanalysis. Preserve the header of the saved analysis.
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT summary FROM replay WHERE path=? AND size=? AND stamp=? AND version IN (?,?,?)',
                             key).fetchone()
            if row:
                meta = _unpack(row[0])
                meta.pop('mask', None)
                meta.update(_notes(result))
                db.execute('UPDATE replay SET summary=? WHERE path=? AND size=? AND stamp=? AND version IN (?,?,?)',
                           (_packed(meta), *key))
