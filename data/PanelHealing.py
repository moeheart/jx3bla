"""Use the same encounter's Recount panel to verify HPS, with a JCL-only fallback."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
import re
import struct
import time

from tools.LoadData import LuaTableAnalyserToDict
from data.RecountFile import HEADER as _HEADER, read_payload, decode_text


_STAMP = re.compile(r"^\d{4}(?:-\d{2}){5}")
_PARSED_HISTORY = re.compile(r"（解析(?:·[^）]*)?）_[\d.]+\.fstt\.jx3dat$", re.I)


def is_parsed_history(path):
    return bool(_PARSED_HISTORY.search(path.name))


@lru_cache(maxsize=8)
def _directory_index(directory, modified):
    """The recorder stores all sidecars flat. Index each directory once per change."""
    files = defaultdict(list)
    for path in directory.glob("*.fstt.jx3dat"):
        if not is_parsed_history(path):
            files[path.name[:19]].append(path)
    return files


def _candidates(jcl_path):
    if not jcl_path:
        return []
    path = Path(jcl_path)
    stamp = _STAMP.match(path.name)
    if not stamp:
        return []
    directory = path.parent.parent / "fight_stat" if path.parent.name.lower() == "combat_logs" else path.parent
    try:
        modified = directory.stat().st_mtime_ns
        # Recorder writes can share a directory timestamp on Windows. Do not cache a
        # directory listing during the filesystem's timestamp granularity window.
        if time.time_ns() - modified < 2_000_000_000:
            return sorted(p for p in directory.glob(stamp[0] + "*.fstt.jx3dat") if not is_parsed_history(p))
        return sorted(_directory_index(directory, modified).get(stamp[0], ()))
    except OSError:
        return []


def panel_fingerprint(jcl_path):
    """Small cache signature, including the recorder's checksum of the companion."""
    found = []
    for path in _candidates(jcl_path):
        try:
            stat = path.stat()
            with path.open("rb") as stream:
                header = stream.read(_HEADER.size)
            found.append((path.name, stat.st_size, stat.st_mtime_ns, header.hex()))
        except OSError:
            continue
    return tuple(found)


def _read_sidecar(path, uuid):
    text = decode_text(read_payload(path))
    if not text.startswith('return {"' + uuid + '",'):
        raise ValueError("different encounter")
    # This parser reads Lua table literals as data and never runs a Lua interpreter.
    return LuaTableAnalyserToDict().analyse(text)


def _ledger(channel):
    result, targets = {}, {}
    for player, row in channel["4"].items():
        skills = {key.strip('"'): int(detail["6"]) for key, detail in row["4"].items()}
        if sum(skills.values()) != int(row["2"]):
            raise ValueError("incomplete player healing ledger")
        result[player] = skills
        if isinstance(row.get("5"), dict):
            target_rows = row["5"]
            by_target = {target: int(detail["6"]) for target, detail in target_rows.items()
                         if isinstance(detail, dict) and re.fullmatch(r"-?\d+", str(detail.get("6", "")))}
            if len(by_target) == len(target_rows) and sum(by_target.values()) == int(row["2"]):
                targets[player] = by_target
    if sum(sum(skills.values()) for skills in result.values()) != int(channel["3"]):
        raise ValueError("incomplete raid healing ledger")
    return result, targets


def _jcl_spans(bld, wall, tick):
    spans = defaultdict(list)
    dead = {}
    for event in bld.log:
        if event.dataType == "Death":
            down = True
        elif (event.dataType == "Battle" and getattr(event, "isPlayerState", False)
              and getattr(event, "hpMax", 0) > 0):
            down = event.hp == 0
        else:
            continue
        if event.id not in bld.info.player:
            continue
        when = getattr(event, "timestamp", None)
        if when is None:
            when = wall + (event.time - tick) // 1000
        if down:
            dead.setdefault(event.id, when)
        elif event.id in dead and when >= dead[event.id]:
            spans[event.id].append((dead.pop(event.id), when))
    for player, start in dead.items():
        spans[player].append((start, None))
    return spans


def _away(spans, wall, tick, duration):
    periods, absence = {}, {}
    for player, intervals in spans.items():
        remaining = duration
        ticks = []
        for start, end in intervals:
            left = max(0, start - wall) * 1000
            if left >= duration or (end is not None and end <= wall):
                continue
            right = duration if end is None else min(duration, (end - wall) * 1000)
            if right > left:
                ticks.append((tick + left, tick + right))
            if end is None:
                # GeneFightTime ends the personal clock at the open away record.
                remaining = left
                break
            if end < start:
                raise ValueError("reversed Recount away interval")
            remaining -= (end - wall) * 1000 - left
        if ticks:
            periods[player] = ticks
        if remaining < duration:
            absent = duration - max(0, remaining)
            absence[player] = absent / 1000 if absent % 1000 else absent // 1000
    return periods, absence


def _merged_away(markers, spans):
    # Split the life history at each pull so time between pulls never enters a rate.
    starts = {m[1]: m for m in markers if m[0]}
    periods, totals = defaultdict(list), defaultdict(int)
    for end in markers:
        if end[0] or end[1] not in starts or end[5] <= 0:
            continue
        start = starts.pop(end[1])
        duration = max(1000, end[5] // 1000 * 1000)
        wall, tick = start[2:4]
        until = wall + duration // 1000
        clipped = {pid: [(max(left, wall), right if right is not None and right <= until else None)
                         for left, right in intervals if left < until and (right is None or right > wall)]
                   for pid, intervals in spans.items()}
        part, away = _away(clipped, wall, tick, duration)
        for pid, values in part.items():
            periods[pid].extend(values)
        for pid, seconds in away.items():
            totals[pid] += seconds
    return dict(periods), dict(totals)


def panel_timing(bld, jcl_path):
    """Return default panel milliseconds and personal away seconds by player ID.

    Closed away records have whole-second precision. An open record ends at the
    fractional panel timer. Absolute JCL ticks of each period and verified
    per-skill and per-target healing ledgers are retained on battle info.
    """
    info = bld.info
    info.panelFingerprint = panel_fingerprint(jcl_path)
    info.panelTimingSource = "jcl"
    info.panelHealingLedger = None
    info.panelHealingTargets = {}
    markers = getattr(info, "recountMarkers", ())
    merged = len({m[1] for m in markers}) > 1
    opened = next((m for m in markers if m[0]), None)
    closed = next((m for m in reversed(markers) if not m[0] and (not opened or m[1] == opened[1])), None)
    tick = opened[3] if opened else (bld.log[0].time if bld.log else 0)
    wall = opened[2] if opened else getattr(info, "battleTime", 0)
    duration = getattr(info, "sumTime", 0) if merged or not closed else closed[5]
    if duration <= 0 and bld.log:
        duration = bld.log[-1].time - tick
    duration = max(1000, duration // 1000 * 1000)

    if opened and closed and not merged:
        for path in _candidates(jcl_path):
            try:
                data = _read_sidecar(path, opened[1].strip('"'))
                # The two callbacks sample the fight timer separately. A partial
                # recording a second or more away from the matching JCL is ambiguous.
                if abs(int(data["7"]) - closed[5]) >= 1000:
                    continue
                panel_ms = int((Decimal(data["6"]) * 1000).to_integral_value())
                if panel_ms <= 0:
                    continue
                ledger, targets = _ledger(data["13"])
                spans = {player: [(int(r["1"]), int(r["2"]) if "2" in r else None)
                                  for _, r in sorted(records.items(), key=lambda item: int(item[0]))]
                         for player, records in data["8"].items()}
                periods, absence = _away(spans, int(data["4"]), tick, panel_ms)
            except (OSError, ValueError, InvalidOperation, struct.error, OverflowError, IndexError, KeyError,
                    TypeError, AttributeError, RecursionError):
                continue
            info.panelTimingSource = "fstt"
            info.panelHealingLedger = ledger
            info.panelHealingTargets = targets
            info.panelAwayPeriods = periods
            return panel_ms, absence

    spans = _jcl_spans(bld, wall, tick)
    if merged:
        info.panelAwayPeriods, absence = _merged_away(markers, spans)
    else:
        info.panelAwayPeriods, absence = _away(spans, wall, tick, duration)
    return duration, absence
