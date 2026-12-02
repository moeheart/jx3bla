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
