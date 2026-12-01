"""Slice the full fight's credited healing at its event time, without resetting either model."""
from bisect import bisect_left
from collections import defaultdict


METRICS = ('hps', 'rhps', 'thps')
_COLUMN = {name: column for column, name in enumerate(METRICS, 1)}


def _ranges(ranges, duration):
    """Clip and union half-open relative millisecond intervals."""
    result = []
    for start, end in sorted(ranges):
        start, end = max(0, start), min(duration, end)
        if start >= end:
            continue
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return result


def _active_periods(log, origin, duration):
    periods = []
    opened = None
    for absolute, active in log:
        if active and opened is None:
            opened = absolute - origin
        elif not active and opened is not None:
            periods.append((opened, absolute - origin))
            opened = None
    if opened is not None:
        periods.append((opened, duration))
    return _ranges(periods, duration)


def effective_healing_duration(excluded, start, end):
    duration = max(0, end - start)
    return duration - sum(b-a for a, b in _active_periods(excluded, start, duration))


class HealingIntervalRecorder:
    def __init__(self, info, bh, occupations, combat_bounds=None, panel_bounds=None):
        self.info = info
        self.bh = bh
        self.occupations = occupations
        self.combat = combat_bounds or (bh.startTime, bh.finalTime)
        self.panel = panel_bounds or self.combat
        self.start, self.end = min(self.combat[0], self.panel[0]), max(self.combat[1], self.panel[1])
        self.events = defaultdict(dict)
        self._scored = False

    def begin_scoring(self):
        """Re-exporting replays the models. Keep the panel events recorded at parse time."""
        if self._scored:
            for caster, events in self.events.items():
                self.events[caster] = {time: [time, row[1], 0, 0] for time, row in events.items() if row[1]}
        self._scored = True

    def add(self, metric, time_ms, caster, points):
        if points == 0 or caster not in self.info.player:
            return
        start, end = self.panel if metric == 'hps' else self.combat
        if time_ms < start or time_ms > end:
            return
        offset = time_ms - self.start
        row = self.events[caster].get(offset)
        if row is None:
            row = self.events[caster][offset] = [offset, 0, 0, 0]
        row[_COLUMN[metric]] += points

    def export(self, thps_available, rhps_available=True, panel_time=None, effective_time=None,
               panel_away=None, panel_totals=None, panel_mismatch=()):
        origin = self.start
        duration = self.end - origin
        combat = [t-origin for t in self.combat]
        panel = [t-origin for t in self.panel]
        def combat_periods(log):
            return [[s + combat[0], e + combat[0]]
                    for s, e in _active_periods(log, self.combat[0], combat[1]-combat[0])]
        critical = combat_periods(getattr(self.bh, 'critPeriodHealerLog', ()))
        excluded = combat_periods(self.bh.badPeriodHealerLog)
        players = {}
        away_periods = getattr(self.info, 'panelAwayPeriods', {})
        for caster in self.info.player:
            events = self.events.get(caster, {})
            players[caster] = {
                'name': self.info.getName(caster), 'occ': self.occupations.get(caster) or self.info.getOcc(caster),
                'events': [events[t] for t in sorted(events)], 'awaySeconds': (panel_away or {}).get(caster, 0),
                'awayPeriods': _ranges([(s-origin, e-origin) for s, e in away_periods.get(caster, ())], duration),
                'panelTotal': panel_totals.get(caster, 0) if panel_totals is not None else None,
                'panelMismatch': caster in panel_mismatch,
            }
        return {
            'startTime': origin, 'durationMs': duration, 'excluded': excluded,
            'combatRange': combat, 'panelRange': panel,
            'panelTimeMs': panel[1] - panel[0] if panel_time is None else panel_time,
            'effectiveTimeMs': (combat[1] - combat[0] - sum(e-s for s, e in excluded)
                                if effective_time is None else effective_time),
            'critical': critical, 'criticalDescription': getattr(self.bh, 'critPeriodDesc', ''),
            'rhpsAvailable': rhps_available, 'thpsAvailable': thps_available, 'players': players,
        }


def interval_presets(data, detail):
    """Use the parser's recorded boss phases and critical-healing segments."""
    origin, duration = data['startTime'], data['durationMs']
    critical = data['critical']
    presets = []
    if critical:
        presets.append(('首领关键段合计', critical))
        for index, span in enumerate(critical, 1):
            presets.append((f'关键段 {index}', [span]))
    for phase in detail.get('phasePeriods', ()):
        if not all(isinstance(phase.get(k), (int, float)) for k in ('start', 'end')):
            continue
        spans = _ranges([(phase['start'] - origin, phase['end'] - origin)], duration)
        if spans:
            presets.append((str(phase.get('name') or '首领阶段'), spans))
    return presets


def interval_stats(data, ranges):
    """Each metric includes its own last instant. Adjacent slices partition every event once."""
    duration = data['durationMs']
    spans = _ranges(ranges, duration)
    elapsed = sum(end - start for start, end in spans)
    def intersect(bounds):
        return [(max(start, bounds[0]), min(end, bounds[1])) for start, end in spans
                if max(start, bounds[0]) < min(end, bounds[1])]
    panel = intersect(data['panelRange'])
    combat = intersect(data['combatRange'])
    full_panel = panel == [tuple(data['panelRange'])]
    panel_ms = data['panelTimeMs'] if full_panel else sum(e-s for s, e in panel)
    if combat == [tuple(data['combatRange'])]:
        effective = data['effectiveTimeMs']
    else:
        excluded = sum(max(0, min(end, e) - max(start, s))
                       for start, end in combat for s, e in data['excluded'])
        effective = sum(e-s for s, e in combat) - excluded
    players = {}
    for caster, player in data['players'].items():
        events = player['events']
        amounts, rates = {}, {}
        for metric, col in _COLUMN.items():
            is_panel = metric == 'hps'
            bounds = data['panelRange'] if is_panel else data['combatRange']
            amount = 0.
            for start, end in (panel if is_panel else combat):
                left = bisect_left(events, [start])
                right = bisect_left(events, [end+1 if end == bounds[1] else end])
                amount += sum(events[i][col] for i in range(left, right))
            if is_panel and full_panel and player['panelTotal'] is not None:
                amount = player['panelTotal']
            ms = panel_ms if is_panel else effective
            available = data.get(metric + 'Available', True)
            amounts[metric] = amount if available else None
            if is_panel and full_panel and panel_ms > 0:
                personal_ms = max(1000, round(panel_ms) - round(player['awaySeconds'] * 1000))
                rates[metric] = int(amount * 1000 // personal_ms)
            else:
                if is_panel:
                    ms -= sum(max(0, min(end, e) - max(start, s))
                              for start, end in panel for s, e in player['awayPeriods'])
                rates[metric] = amount * 1000 / ms if ms and available else None
        players[caster] = {'sum': amounts, 'perSecond': rates,
                           'panelMismatch': bool(panel) and not full_panel and player['panelMismatch']}
    return {'elapsedMs': elapsed, 'panelTimeMs': panel_ms, 'effectiveMs': effective, 'players': players}
