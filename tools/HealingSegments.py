"""Comparable Tian Chengsi healing intervals with independent target and time scopes."""
import math
import re

from replayer.HealingIntervals import interval_presets, interval_stats
from tools.HealingRank import axis_group, recorded_axis_revision, sword_healing_encounter
from tools.ReplayRevision import SWORD_ANALYSIS_REVISION


SEGMENT_REVISION = 1
_SEGMENT = re.compile(r'(?:Sword[12]|CriticalAll|Critical[1-9][0-9]?|Phase[1-5]Part[1-9][0-9]?)\Z')
_PHASES = {'交战': 1, '全军准备': 2, '天陨巨剑': 3, '巨剑击破后': 4, '天陨一剑准备': 5}


def ranked_presets(data, detail):
    """Return the preset's persistent identity along with the exact ranges shown in Qt."""
    counts = {}
    for label, spans in interval_presets(data, detail):
        key = None
        if label == '首领关键段合计':
            key = 'CriticalAll'
        elif label.startswith('关键段 ') and label[4:].isdigit():
            key = 'Critical' + label[4:]
        elif label in _PHASES:
            number = _PHASES[label]
            counts[number] = counts.get(number, 0) + 1
            key = f'Phase{number}Part{counts[number]}'
        yield key, label, spans


def interval_models(tracker):
    """Fingerprint the calculation when the event ledger is generated."""
    rhps, axis = (tracker.get(key, {}) for key in ('rhps', 'thps'))
    return {'revision': SEGMENT_REVISION, 'rhpsRevision': rhps.get('modelRevision'),
            'timing': {k: axis[k] for k in ('halfLifeSeconds', 'share', 'modelRevision') if k in axis}}


def comparable_ledger_metrics(data, tracker):
    stored = data.get('rankModels') or {}
    current = interval_models(tracker)
    if stored.get('revision') != current['revision']:
        return set()
    return {metric for metric, field in (('rhps', 'rhpsRevision'), ('thps', 'timing'))
            if current[field] and stored.get(field) == current[field]}


def collect_segments(tracker, detail, map_name, boss):
    """Calculate each fixed interval once per battle. Store no names, events or times."""
    if not sword_healing_encounter(map_name, boss):
        return {}
    data = tracker.get('healingIntervals', {})
    rhps, thps = (tracker.get(key, {}) for key in ('rhps', 'thps'))
    models = interval_models(tracker)
    eligible = comparable_ledger_metrics(data, tracker)
    players = {}

    def add(pid, key, metric, value):
        if type(value) not in (int, float) or not math.isfinite(value):
            return
        score = players.setdefault(pid, {}).setdefault(key, {})
        score[metric] = value

    if eligible and data.get('players'):
        for key, _, spans in ranked_presets(data, detail):
            if key:
                for pid, row in interval_stats(data, spans)['players'].items():
                    for metric in eligible:
                        add(pid, key, metric, row['perSecond'][metric])
    for field, metric in (('rhps', rhps), ('thps', thps)):
        if metric.get('swordAnalysisRevision') not in range(1, SWORD_ANALYSIS_REVISION + 1):
            continue
        for row in metric.get('displayPlayers', {}).values():
            n, pid = row.get('swordNumber'), row.get('sourcePlayer')
            if type(n) is int and n in (1,2) and pid:
                add(pid, f'Sword{n}', field, row.get('hps'))
    return {pid: {**models, 'scores': scores} for pid, scores in players.items()}


def segment_samples(block, map_name, boss, *, complete=True):
    """Yield validated segment IDs and exact cohort/value pairs used on both ends."""
    if not isinstance(block, dict) or type(block.get('revision')) is not int or block['revision'] != SEGMENT_REVISION:
        return
    if not sword_healing_encounter(map_name, boss) or not isinstance(block.get('scores'),dict):
        return
    rhps = block.get('rhpsRevision')
    timing = recorded_axis_revision(block.get('timing'), map_name, boss)
    for segment, row in block['scores'].items():
        if not isinstance(segment,str) or not _SEGMENT.fullmatch(segment) or not isinstance(row,dict):
            continue
        for metric, value in row.items():
            if type(value) not in (int,float) or not math.isfinite(value):
                continue
            if metric == 'rhps' and type(rhps) is int and rhps > 1 and complete:
                model = f'Window{rhps}'
            elif metric == 'thps' and timing:
                model = axis_group(map_name,boss,timing)
            else:
                continue
            yield segment, metric, f'segment{block["revision"]}{segment}{model}', value



def segment_label(key):
    if key.startswith("Sword"):
        return "剑" + key[5:] + " · 巨剑目标"
    if key == "CriticalAll":
        return "首领关键段合计"
    if key.startswith("Critical"):
        return "关键段 " + key[8:]
    match = re.fullmatch(r"Phase([1-5])Part([1-9][0-9]?)",key)
    if match:
        phase, part = map(int,match.groups())
        label = next(name for name,number in _PHASES.items() if number == phase)
        return f"{label} · 第 {part} 段"
    return key
