# Created by moeheart at 06/07/2022
# 更新复盘的数据排行，用于刷新复盘中各项数据的百分位数并存在数据库中。

import numpy as np
import pymysql
import configparser
import argparse
import json
import time
import math
import re
from itertools import islice
import urllib.request
from tools.Names import *
from tools.Functions import parseEdition
from tools.HealingSegments import segment_samples
from tools.Rank import percentile_rank, rank_metric_value
from tools.HealingRank import axis_group, healing_group, panel_group, panel_revision, recorded_standard_thps, rhps_revision, window_group
from tools.OfficialRdps import ranking_quality
from tools.RecordQuality import is_metric_rank_eligible, SENSITIVE_METRICS, parse_statistics

# 数据库的屎山
STAT_ID = {"score": 3, "rhps": 18, "hps": 20, "rdps": 22, "ndps": 24, "mrdps": 26, "mndps": 28}
RANK_ID = {"score": 17, "rhps": 19, "hps": 21, "rdps": 23, "ndps": 25, "mrdps": 27, "mndps": 29}

DEFAULT_MIN_RANK_CLIENT = "8.13.0"
MIN_RANK_CLIENT_BY_GAME_EDITION = {
    "160": "8.16.0",
    "161": "8.16.0",
    "162": "8.16.0",
}

RANK_MAP_IDS = LUOYANG_MAP_IDS
RANK_GAME_EDITIONS = ("161", "162")
# Numeric and traditional aliases share the same difficulty. JCL also uses
# the bare raid name for map 828.
_DAILY_MAP_NAMES = {name: map_id for map_id in RANK_MAP_IDS for name in (map_id, MAP_DICT[map_id])}
_DAILY_MAP_NAMES.update({name: MAP_DICT_REVERSE[canonical] for name, canonical in MAP_TRADITIONAL.items()
                         if MAP_DICT_REVERSE.get(canonical) in RANK_MAP_IDS})
_DAILY_MAP_NAMES["洛阳之战"] = "828"
_DAILY_SOURCE = "mapdetail IN %s AND gameEdition=%s AND editionFull>=%s"


def _daily_edition(timestamp):
    stages = {getGameEditionFromTime(map_id, timestamp) for map_id in RANK_MAP_IDS}
    if len(stages) != 1 or not stages.issubset(RANK_GAME_EDITIONS):
        raise ValueError("No active official Luoyang ranking period")
    return stages.pop()


def isReplayRankEligible(record):
    """Keep uncalibrated older clients out of Cangsheng percentile samples."""
    edition = record[10]
    minimum = MIN_RANK_CLIENT_BY_GAME_EDITION.get(str(record[31]), DEFAULT_MIN_RANK_CLIENT)
    if not isinstance(edition, str) or "beta" in edition.lower():
        return False
    try:
        return parseEdition(edition) >= parseEdition(minimum)
    except (ValueError, IndexError):
        return False


def _read_replay(row):
    try:
        with open("database/ReplayProStat/%d" % row[8], encoding="utf-8-sig") as stream:
            return stream.read()
    except (FileNotFoundError, UnicodeError):
        return None


def _parse_replay(record, text, *, strict):
    try:
        d = parse_statistics(text) if text is not None else None
    except (ValueError, SyntaxError):
        d = None
    if d is None and strict:
        raise ValueError("Cannot read percentile source replay %s" % record[8])
    return d


def _sample(record, text):
    return _sample_data(record, _parse_replay(record, text, strict=False), record[16])


def _sample_data(record, d, battle_id):
    """Derive all sample metrics and SQL rank eligibility from committed source evidence."""
    if d is None:
        return {}, frozenset()
    key2 = _DAILY_MAP_NAMES.get(str(record[5])) or getIDFromMap(record[5])
    quality = ranking_quality(d, key2, record[31], stored_rdps=record[22], battle_id=battle_id)
    allowed = frozenset(metric for metric in SENSITIVE_METRICS if quality["rankEligible"][metric])
    # An estimated rDPS can receive a percentile against measured records.
    # It must not move the thresholds used to rank itself or other players.
    sample_allowed = (allowed - {"rdps"} if quality["estimated"] or quality["missingEquipmentPlayerCount"]
                      else allowed)
    key1 = record[2]
    key3 = record[6]
    key6 = record[31]
    if key2 not in MAP_DICT_RECORD_LOGS or key3 not in BOSS_RAW:
        return {}, allowed
    res = {}
    playerIDloaded = d["overall"]["playerID"]
    if "·" in playerIDloaded:
        playerIDloaded = playerIDloaded.split("·")[0]
    if record[1] != playerIDloaded:
        return {}, frozenset()

    timing, timing_revision = recorded_standard_thps(d, key2, key3)
    if timing is not None:
        res[f"{key1}-{key2}-{key3}-{axis_group(key2, key3, timing_revision)}-thps-{key6}"] = timing
    for _, metric, group, value in segment_samples((d.get("healer") or {}).get("segments"),key2,key3,
                                                  complete=quality["rankEligible"]["rhps"]):
        res[f"{key1}-{key2}-{key3}-{group}-{metric}-{key6}"] = value
    if MAP_DICT_RECORD_LOGS[key2] == 1:
        return res, allowed
    revision = rhps_revision(d)
    if revision != 1:
        allowed = allowed | {window_group("stat", revision)}
    if panel_revision(d) != 1:
        allowed = allowed | {panel_group("stat", panel_revision(d))}
    skillStat = d["skill"]
    for skill_name, skill in skillStat.items():
        skill_allowed = sample_allowed if skill_name == "general" else (
            SENSITIVE_METRICS if quality["precise"] else frozenset())
        for metric, raw_value in skill.items():
            if metric in ("thps", "thpsCustom", "ahps", "chps", "innerDps", "outerDps"):
                continue
            if metric in SENSITIVE_METRICS and metric not in skill_allowed:
                continue
            value = rank_metric_value(metric, raw_value, skill)
            if value is not None:
                group = healing_group(skill_name, metric, d)
                key = "%s-%s-%s-%s-%s-%s" % (key1, key2, key3, group, metric, key6)
                res[key] = value
    healer = d.get("healer")
    if isinstance(healer, dict):
        for line in healer.get("table") or ():
            if isinstance(line, dict) and line.get("name") in (record[1], d["overall"]["playerID"]):
                key4 = "healer"
                for key5 in ("heal", "healEff", "rhps", "hps", "ohps"):
                    if not is_metric_rank_eligible(quality, key5):
                        continue
                    if key5 not in line:
                        continue
                    group = healing_group(key4, key5, d)
                    key = "%s-%s-%s-%s-%s-%s" % (key1, key2, key3, group, key5, key6)
                    if not isinstance(line[key5], (int, float)) or not math.isfinite(line[key5]):
                        continue
                    res[key] = line[key5]

    for id in STAT_ID:
        if id in SENSITIVE_METRICS and id not in sample_allowed:
            continue
        value = record[STAT_ID[id]]
        if id == "score" and value == -1:
            continue
        if value is not None and math.isfinite(value):
            group = healing_group("stat", id, d)
            key = "%s-%s-%s-%s-%s-%s" % (key1, key2, key3, group, id, key6)
            res[key] = value
    if not quality["rankEligible"]["rhps"]:
        # Keep the observed value in SQL/JSON and remove every distribution and SQL rank for this metric.
        res = {key: value for key, value in res.items() if not key.endswith(f"-rhps-{key6}")}
        allowed = allowed | {"incompleteRhps"}
    return res, allowed


def getSingleStat(record):
    if not isReplayRankEligible(record):
        return {}
    return _sample(record, _read_replay(record))[0]


def _merge_player_best(best, record, values):
    player = (record[0], record[1])
    for key, value in values.items():
        scores = best.setdefault(key, {})
        if player not in scores or value > scores[player]:
            scores[player] = value


def getAllStat(records):
    """Group a fixed offline set of replay files by metric and player."""
    best = {}
    for record in records:
        _merge_player_best(best, record, getSingleStat(record))
    return {key: list(scores.values()) for key, scores in best.items()}


def getPercent(records):
    return _percentiles(getAllStat(records).items())


def _percentiles(groups):
    percentResults = {}
    percentile_marks = list(range(101))
    for key, scores in groups:
        res_percent = []
        percentile_values = np.percentile(list(scores), percentile_marks)
        round_down = math.floor if key.rsplit("-", 2)[-2] in ("thps", "rhps", "hps", "healEff") else int
        for num in percentile_values:
            num = round_down(num * 100000) / 100000
            if num > 1000000000:
                num = 1000000000
            res_percent.append(num)
        percentResults[key] = {"num": len(scores), "value": str(res_percent)}
    return percentResults


def _collect_snapshot(reader, edition, report=None):
    """Take a per-replay committed SQL/file pair; release shared locks after each batch."""
    best = {}
    candidates = []
    cursor = reader.cursor()
    scope = (tuple(_DAILY_MAP_NAMES), edition, parseEdition(MIN_RANK_CLIENT_BY_GAME_EDITION[edition]))
    cursor.execute("SELECT hash FROM ReplayProStat WHERE " + _DAILY_SOURCE + " ORDER BY battleID, shortID", scope)
    hashes = cursor.fetchall()
    reader.rollback()
    for start in range(0, len(hashes), 32):
        keys = tuple(item[0] for item in hashes[start:start + 32])
        placeholders = ", ".join(["%s"] * len(keys))
        try:
            # Uploads lock the same primary key FOR UPDATE before replacing the file,
            # and restore it before releasing that lock on a failed transaction.
            cursor.execute("SELECT * FROM ReplayProStat FORCE INDEX (PRIMARY) WHERE hash IN (" + placeholders + ") AND "
                           + _DAILY_SOURCE + " ORDER BY hash LOCK IN SHARE MODE", (*keys, *scope))
            paired = [(row, _read_replay(row)) for row in cursor.fetchall()
                      if str(row[5]) in _DAILY_MAP_NAMES and str(row[31]) == edition and isReplayRankEligible(row)]
        finally:
            reader.rollback()  # Read-only transaction. Parsing takes place outside the lock.
        parsed = [(row, _parse_replay(row, text, strict=True)) for row, text in paired]
        if report is not None:
            report["readRows"] += len(parsed)
        battle_ids = tuple(sorted({row[16] for row, _ in parsed if row[16]}))
        try:
            # Actor uploads can replace the team file before a commit, or restore it on rollback.
            # Only a committed, locked ActorStat row may supply the optional team rDPS evidence.
            committed = set()
            if battle_ids:
                cursor.execute("SELECT hash FROM ActorStat FORCE INDEX (PRIMARY) WHERE hash IN %s "
                               "ORDER BY hash LOCK IN SHARE MODE", (battle_ids,))
                committed = {battle_id for battle_id, in cursor.fetchall()}
            for row, data in parsed:
                values, allowed = _sample_data(row, data, row[16] if row[16] in committed else None)
                _merge_player_best(best, row, values)
                if row[30] == 1 and _DAILY_MAP_NAMES[str(row[5])] != "828":
                    candidates.append((row, allowed))
        finally:
            if battle_ids:
                reader.rollback()
    return _percentiles((key, scores.values()) for key, scores in best.items()), candidates


def _rank_changes(records, percentiles, edition):
    """Yield changed rows with a snapshot of the inputs used to calculate them."""
    thresholds = {}
    for row, allowed in records:
        map_id = _DAILY_MAP_NAMES.get(str(row[5]))
        if map_id is None or str(row[31]) != edition:
            continue
        ranks = {metric: row[index] for metric, index in RANK_ID.items()}
        for metric, column in STAT_ID.items():
            prefix = {"rhps": "statWindow", "hps": "statPanel"}.get(metric)
            group = next((key for key in allowed if key.startswith(prefix)), "stat") if prefix else "stat"
            key = "%s-%s-%s-%s-%s-%s" % (row[2], map_id, row[6], group, metric, edition)
            if (key not in percentiles or row[column] is None or
                    (metric == "score" and row[column] == -1) or
                    (metric == "rhps" and "incompleteRhps" in allowed) or
                    (metric in SENSITIVE_METRICS and metric not in allowed)):
                ranks[metric] = -1
            else:
                if key not in thresholds:
                    thresholds[key] = json.loads(percentiles[key]["value"])
                ranks[metric] = percentile_rank(row[column], thresholds[key])
        if any(ranks[m] != row[i] for m, i in RANK_ID.items()):
            yield (row[7], *(row[column] for column in _RANK_INPUTS.values()), *ranks.values())


# Protect a replay that was re-uploaded while percentile sampling was in progress.
_RANK_INPUTS = {"server": 0, "id": 1, "occ": 2, "mapdetail": 5, "boss": 6, "shortID": 8,
                "edition": 10, "editionfull": 11, "battletime": 14, "submittime": 15, "battleID": 16, "gameEdition": 31,
                "hold": 30, **STAT_ID, **{m + "Rank": i for m, i in RANK_ID.items()}}


def updatePercent(percentiles, cursor, candidates, edition):
    """Stage only changed ranks, then apply them in one joined update."""
    changes = _rank_changes(candidates, percentiles, edition)
    batch = list(islice(changes, 500))
    if not batch:
        return 0
    outputs = [m + "Rank" for m in RANK_ID]
    fields = ["hash", *_RANK_INPUTS] + [f"{field} AS new_{field}" for field in outputs]
    cursor.execute("CREATE TEMPORARY TABLE PendingReplayRanks (PRIMARY KEY (hash)) ENGINE=InnoDB AS SELECT "
                   + ", ".join(fields) + " FROM ReplayProStat WHERE 1=0")
    insert = "INSERT INTO PendingReplayRanks VALUES (" + ", ".join(["%s"] * len(fields)) + ")"
    expected = 0
    while batch:
        cursor.executemany(insert, batch)
        expected += len(batch)
        batch = list(islice(changes, 500))
    unchanged = " AND ".join(f"r.{field} <=> p.{field}" for field in _RANK_INPUTS)
    assignments = ", ".join(f"r.{field} = p.new_{field}" for field in outputs)
    cursor.execute("UPDATE PendingReplayRanks p STRAIGHT_JOIN ReplayProStat r FORCE INDEX(PRIMARY) ON r.hash = p.hash "
                   + "SET " + assignments + " WHERE r.mapdetail IN %s AND r.gameEdition=%s AND " + unchanged,
                   (tuple(_DAILY_MAP_NAMES), edition))
    if cursor.rowcount != expected:
        raise RuntimeError("Replay changed since percentile sampling; previous publication retained")
    return expected


def _publish_percentiles(db, connection_options, edition, dry_run=False):
    report = {"edition": edition, "readRows": 0, "dryRun": dry_run}
    cursor = db.cursor()
    cursor.execute("SELECT GET_LOCK('jx3bla.refresh_replay_rank', 0)")
    if cursor.fetchone()[0] != 1:
        raise RuntimeError("Another replay rank refresh is already running")
    # Bootstrap a new installation before starting the publishing transaction.
    if not dry_run:
        cursor.execute("CREATE TABLE IF NOT EXISTS ReplayProStatRank (name VARCHAR(128), number INT, "
                       "records TEXT) ENGINE=InnoDB DEFAULT CHARSET utf8mb4")
    cursor.execute("SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
                   "AND TABLE_NAME IN ('ReplayProStat', 'ActorStat', 'ReplayProStatRank', 'PreloadInfo')")
    engines = {name.lower(): engine for name, engine in cursor.fetchall()}
    if len(engines) != 4 or any(engine != "InnoDB" for engine in engines.values()):
        raise RuntimeError("Replay rank publication requires transactional InnoDB tables")
    cursor.execute("SELECT COLUMN_TYPE FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                   "AND TABLE_NAME = 'ReplayProStatRank' AND COLUMN_NAME = 'records'")
    records_type = cursor.fetchone()
    if not dry_run and records_type and records_type[0].lower() == "varchar(1280)":
        # The 8.16 publisher could exceed this limit with 101 percentile values.
        # ALTER commits implicitly. Run it under the refresh lock before any rank writes.
        cursor.execute("ALTER TABLE ReplayProStatRank MODIFY COLUMN records TEXT")
    reader = pymysql.connect(**connection_options)
    try:
        percentiles, candidates = _collect_snapshot(reader, edition, report)
    finally:
        reader.close()
    # The map is the second field and the game stage is the last field.
    # Keep a same-named boss in another raid and all frozen stage keys intact.
    key_pattern = r"^[^-]+-((835|836)-[^-]+-.+-.+|828-[^-]+-(healerTiming[0-9]+B[0-9.]+Q[0-9.]+-thps|segment[0-9]+[A-Za-z0-9.]+-(rhps|thps)))-%s$" % edition
    if any(not re.fullmatch(key_pattern, key) for key in percentiles):
        raise ValueError("Percentile sample outside the active official Luoyang scope")
    entries = [(key, data["num"], data["value"]) for key, data in percentiles.items()]
    scope = (key_pattern,)
    cursor.execute("SELECT name, number, records FROM ReplayProStatRank WHERE name REGEXP %s", scope)
    published = cursor.fetchall()
    previous_groups = {key: (num, value) for key, num, value in published}
    if len(previous_groups) != len(published):
        raise RuntimeError("Duplicate published Luoyang percentile key")
    if published and not entries:
        raise RuntimeError("No eligible samples; previous publication retained")
    desired = {key: (num, value) for key, num, value in entries}
    changed = sorted(key for key in previous_groups.keys() | desired.keys() if previous_groups.get(key) != desired.get(key))
    report.update(groups=len(desired), changedGroups=len(changed))
    if dry_run or not changed:
        cursor.execute("SELECT datavalue FROM PreloadInfo WHERE datakey='rateEdition'")
        generation = cursor.fetchone()
        report["rateEdition"] = str(generation[0]) if generation else None
    if dry_run:
        report["changedPersonalRows"] = sum(1 for _ in _rank_changes(candidates, percentiles, edition))
        return report
    report["changedPersonalRows"] = updatePercent(percentiles, cursor, candidates, edition)
    if not changed:
        return report
    if published:
        cursor.execute("CREATE TEMPORARY TABLE PendingGroupChanges (name VARBINARY(512) PRIMARY KEY) ENGINE=InnoDB")
        cursor.executemany("INSERT INTO PendingGroupChanges VALUES (%s)", [(key.encode(),) for key in changed])
        cursor.execute("DELETE r FROM ReplayProStatRank r STRAIGHT_JOIN PendingGroupChanges p ON p.name=BINARY r.name "
                       "WHERE r.name REGEXP %s", scope)
        if cursor.rowcount != sum(key in previous_groups for key in changed):
            raise RuntimeError("Published percentile rows changed during refresh")
    inserts = [(key, *desired[key]) for key in changed if key in desired]
    if inserts:
        cursor.executemany("INSERT INTO ReplayProStatRank (name, number, records) VALUES (%s, %s, %s)", inserts)
    cursor.execute("SELECT COUNT(*), COALESCE(SUM(OCTET_LENGTH(name) + OCTET_LENGTH(records)), 0) "
                   "FROM ReplayProStatRank WHERE name REGEXP %s", scope)
    expected_bytes = sum(len(key.encode()) + len(value.encode()) for key, _, value in entries)
    if tuple(cursor.fetchone()) != (len(entries), expected_bytes):
        raise ValueError("Incomplete or truncated replay percentile publication")
    cursor.execute("SELECT datavalue FROM PreloadInfo WHERE datakey = 'rateEdition' FOR UPDATE")
    previous = cursor.fetchone()
    generation = max(int(time.time()), int(previous[0]) + 1 if previous else 0)
    cursor.execute("DELETE FROM PreloadInfo WHERE datakey = 'rateEdition'")
    cursor.execute("INSERT INTO PreloadInfo (datakey, datavalue) VALUES ('rateEdition', %s)", (str(generation),))
    report["rateEdition"] = str(generation)
    return report


def connection_settings():
    config = configparser.RawConfigParser()
    with open("settings.cfg", encoding="utf-8-sig") as stream:
        config.read_file(stream)
    return dict(host="127.0.0.1", user=config.get("jx3bla", "username"),
                password=config.get("jx3bla", "password"), database="jx3bla",
                port=3306, charset="utf8mb4", autocommit=False)


def RefreshStat(dry_run=False, *, rebuild_initial=False):
    start = time.monotonic()
    active_edition = "161" if rebuild_initial else _daily_edition(time.time())
    connection_options = connection_settings()
    db = pymysql.connect(**connection_options)
    try:
        report = _publish_percentiles(db, connection_options, active_edition, dry_run=dry_run)
        if dry_run:
            return report
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()  # Also releases the refresh lock and the connection-local staging table.

    if report["changedGroups"]:
        with urllib.request.urlopen("http://localhost:8009/refreshRateData", timeout=30) as response:
            if json.load(response).get("result") != "success":
                raise RuntimeError("Percentiles committed, but API cache refresh failed")
    report["cacheRefreshed"] = bool(report["changedGroups"])
    report["seconds"] = round(time.monotonic() - start, 3)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Refresh current Luoyang percentiles")
    parser.add_argument("--dry-run", action="store_true", help="Compare the next generation without publishing it")
    parser.add_argument("--rebuild-initial", action="store_true",
                        help="Recompute only the initial Luoyang cohort after correcting misclassified records")
    options = parser.parse_args()
    verdict = RefreshStat(dry_run=options.dry_run, rebuild_initial=options.rebuild_initial)
    if verdict is not None:
        print(json.dumps(verdict, ensure_ascii=False), flush=True)
