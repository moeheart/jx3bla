"""Compare team-table metrics with their matching published Logs distributions."""
import json
import math

from Constants import OCC_PINYIN_DICT
from tools.HealingRank import axis_group, healing_group, recorded_axis_revision
from tools.Names import getGameEditionFromTime, getIDFromMap
from tools.Rank import percentile_rank
from tools.RecordQuality import get_record_quality, rhps_absorb_only


TEAM_METRICS = ('rdps', 'ndps', 'rhps', 'thps')


def _distribution(sample):
    if not isinstance(sample, dict):
        return None
    try:
        count = int(sample['num'])
        thresholds = sample['value']
        if isinstance(thresholds, str):
            thresholds = json.loads(thresholds)
        if (count <= 0 or not isinstance(thresholds, list) or len(thresholds) != 101
                or not all(type(x) in (int, float) and math.isfinite(x) for x in thresholds)
                or thresholds != sorted(thresholds)):
            return None
        return thresholds, count
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _rank_basis(quality, player_id, stats, direct, value, missing, official_luoyang):
    if (quality['status'] == 'unavailable' or quality.get('referenceUnavailable')
            or quality.get('targetProfileUnavailable')):
        return 'unavailable'
    if not official_luoyang:
        return 'verified' if quality['precise'] else 'unavailable'
    if value <= 0:
        return 'unavailable'
    own = missing.get(player_id, {})
    if (quality.get('unresolvedTargets') or quality.get('equipmentErrors')
            or quality.get('unparsedAttributes') or quality.get('staticAttributes') in ('missing', 'partial')
            or (isinstance(own, dict) and player_id in missing and own.get('hasReference') is not True)):
        # Match the Logs admission rule with the team contribution record already in memory.
        attributed = (type(direct) in (int, float) and math.isfinite(direct) and int(value) != int(direct))
        sources = stats.get('namedSource', {})
        if attributed or any(label != '自身伤害' and item.get('sum', 0) > 0
                             for label, item in sources.items() if isinstance(item, dict)):
            return 'partial_attribution'
        return 'unavailable'
    if quality['precise']:
        return 'verified'
    if quality['estimated'] or quality['missingEquipmentPlayerCount']:
        return 'estimated_equipment'
    return 'unmodeled_effects' if quality.get('unmodeledEffects') else 'reported'


def covers_saved_fight(result, rates):
    """Don't replace historical ranks with blanks when an update omits that raid or stage."""
    map_id = getIDFromMap(result.mapDetail)
    edition = getGameEditionFromTime(map_id, result.timestamp)
    suffix = "-" + edition
    return any(key.endswith(suffix) and key.partition("-")[2].startswith(map_id + "-")
               for key in rates)


def desktop_percentiles(result, rates):
    """Use the recorded map, encounter, specialization and season, for every role."""
    if not rates:
        return {}
    map_id = getIDFromMap(result.mapDetail)
    edition = getGameEditionFromTime(map_id, result.timestamp)
    if edition == '0':
        return {}
    tracker = result.combatTracker
    source = getattr(result, 'attributeStatus', None) or {}
    quality = get_record_quality(source)
    missing = source.get('missingEquipmentPlayers', {})
    if not isinstance(missing, dict):
        missing = {str(key): {} for key in missing or ()}
    official = map_id in ('835', '836') and edition in ('161', '162')
    players = {metric: {stats['name']: (key, stats) for key, stats in
                        tracker.get(metric, {}).get('player', {}).items() if stats.get('name')}
               for metric in TEAM_METRICS}
    direct = tracker.get('ndps', {}).get('player', {})
    axis = tracker.get('thps', {})
    timing_revision = recorded_axis_revision(axis, map_id, result.bossAnalyseName)
    standard = bool(timing_revision) and axis.get('status') == 'available'
    report = {'act': tracker}
    groups = {'rdps': 'stat', 'ndps': 'stat', 'rhps': healing_group('stat', 'rhps', report),
              'thps': axis_group(map_id, result.bossAnalyseName, timing_revision)}
    partial_rhps = rhps_absorb_only(report)
    distributions = {}
    comparisons = {}
    for row in result.statDict:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            row = {'name': row[0], 'occ': row[1]}
        name = row['name']
        specialization = OCC_PINYIN_DICT.get(str(row['occ']))
        for metric, group in groups.items():
            key = f'{specialization}-{map_id}-{result.bossAnalyseName}-{group}-{metric}-{edition}'
            if key not in distributions:
                distributions[key] = _distribution(rates.get(key))
            if distributions[key] is None:
                continue
            player_id, stats = players[metric].get(name, (None, {}))
            field = 'dps' if metric in ('rdps', 'ndps') else 'hps'
            value = stats.get(field, stats.get('sumPerSec', row.get(metric)))
            valid = type(value) in (int, float) and math.isfinite(value)
            basis = 'verified'
            if metric == 'rdps':
                basis = (_rank_basis(quality, player_id, stats, direct.get(player_id, {}).get('dps'),
                                     value, missing, official) if valid and value >= 0 else 'unavailable')
            elif metric == 'rhps' and partial_rhps:
                basis = 'absorb_only'
            elif not valid or (metric == 'thps' and (not standard or not stats)):
                continue
            thresholds, count = distributions[key]
            item = {'scope': 'logs', 'metric': metric, 'edition': edition, 'basis': basis,
                    'reference': basis != 'verified', 'num': count}
            if basis not in ('unavailable', 'absorb_only'):
                # The SQL stat columns receive integer rates. Timing uses the
                # unrounded standard-axis measurement stored in each replay.
                item['percent'] = percentile_rank(value if metric == 'thps' else int(value), thresholds)
            comparisons.setdefault(name, {})[metric] = item
    return comparisons


def refresh_personal_percentiles(result, rates):
    """Refresh saved skill and interval comparisons using the same edition as the team table."""
    from replayer.ReplayerBase import RankCalculator
    from tools.HealingSegments import collect_segments, segment_samples

    map_id, boss = getIDFromMap(result.mapDetail), result.bossAnalyseName
    edition = getGameEditionFromTime(map_id, result.timestamp)
    tracker = result.combatTracker
    blocks = collect_segments(tracker, getattr(result,"detail",{}), map_id, boss)
    info = tracker.get("healingIntervals",{}).get("players",{})
    sources = {player:row for key in ("rhps","thps") for player,row in tracker.get(key,{}).get("player",{}).items()}
    by_name = {}
    result.segmentScores = {}
    result.segmentRanks = {}
    for player, block in blocks.items():
        row = info.get(player) or sources.get(player,{})
        name, occ = row.get("name"), OCC_PINYIN_DICT.get(str(row.get("occ")))
        if not name or not occ:
            continue
        by_name[name]=block
        for part, metric, group, value in segment_samples(block,map_id,boss,complete=not rhps_absorb_only({"act":tracker})):
            sample = _distribution(rates.get(f"{occ}-{map_id}-{boss}-{group}-{metric}-{edition}"))
            if sample:
                thresholds, count = sample
                result.segmentRanks.setdefault(name,{}).setdefault(part,{})[metric] = {
                    "num":count, "percent":percentile_rank(value,thresholds)}
    for name,entry in getattr(result,"occResult",{}).items():
        data = entry.get("result",entry)
        overall = data.get("overall",{})
        occ = OCC_PINYIN_DICT.get(str(entry.get("occ")))
        if not (occ and overall.get("map") and overall.get("boss") and overall.get("playerID") and isinstance(data.get("skill"),dict)):
            continue
        if name in by_name and not data.get("healer",{}).get("segments"):
            result.segmentScores[name] = by_name[name]["scores"]
            data = dict(data,healer={**data.get("healer",{}),"segments":by_name[name]})
        rc = RankCalculator(data,rates,edition)
        fresh = rc.getRankFromStat(occ)
        if "review" in data:
            fresh.setdefault("stat",{}).update(rc.getScoreRankFromStat(occ))
        entry["rank"] = fresh
