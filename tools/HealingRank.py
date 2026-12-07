"""Ranking cohorts for recorded healing models and the official timing parameters."""
import math
import os
from decimal import Decimal
from functools import lru_cache

from replayer.RaidHealing import RHPS_MODEL_REVISION
from tools.THPSConfig import THPS_MODEL_REVISION, get_thps_config
from tools.RecordQuality import parse_statistics, rhps_absorb_only
from tools.ReplayRevision import SWORD_ANALYSIS_REVISION, rdps_attribution_revision


def axis_group(map_name, boss, revision=THPS_MODEL_REVISION):
    params = get_thps_config(map_name, boss)
    if params:
        b, q = (format(Decimal(str(params[k])).normalize(), "f") for k in ("halfLifeSeconds", "share"))
        return f"healerTiming{revision}B{b}Q{q}"
    return None


def window_group(group="healer", revision=RHPS_MODEL_REVISION):
    return group if revision == 1 else group + "Window" + str(revision)


PANEL_HPS_REVISION = 2


def _fields(value):
    return value if isinstance(value, dict) else {}


def panel_revision(data):
    if "act" in data:
        revision = _fields(_fields(data["act"]).get("hps")).get("modelRevision", 1)
    else:
        revision = _fields(data.get("overall")).get("panelHpsRevision", 1)
    return revision if type(revision) is int and revision >= 1 else 0


def panel_group(group, revision):
    return group if revision == 1 else group + "Panel" + str(revision)


def healing_group(group, metric, data):
    if metric == "rhps":
        return window_group(group, rhps_revision(data))
    if group in ("stat", "healer") and metric in ("hps", "healEff"):
        return panel_group(group, panel_revision(data))
    return group


def recorded_axis_revision(axis, map_name, boss):
    """Recognize separately ranked models using the frozen encounter parameters."""
    expected = get_thps_config(map_name, boss)
    revision = _fields(axis).get("modelRevision")
    if type(revision) is not int or not 7 <= revision <= THPS_MODEL_REVISION or not expected:
        return 0
    return revision if all(type(axis.get(k)) in (int, float) and axis[k] == v for k, v in expected.items()) else 0


def is_standard_axis(axis, map_name, boss):
    return recorded_axis_revision(axis, map_name, boss) == THPS_MODEL_REVISION


def recorded_standard_thps(data, map_name, boss):
    axis = _fields(data.get("healer")).get("thps")
    revision = recorded_axis_revision(axis, map_name, boss)
    value = _fields(axis).get("hps")
    if not revision or type(value) not in (int, float) or not math.isfinite(value):
        return None, 0
    return value, revision


def standard_thps(data, map_name, boss):
    value, revision = recorded_standard_thps(data, map_name, boss)
    return value if revision == THPS_MODEL_REVISION else None


def personal_healing(tracker, player):
    """Keep the same measured healing models in specialist and generic healer reports."""
    report = {}
    raid = getattr(tracker, "rhps", {})
    if revision := raid.get("modelRevision"):
        report["rhpsModelRevision"] = revision
    if revision := raid.get("swordAnalysisRevision"):
        report["swordAnalysisRevision"] = revision
    for field in ("rhps", "thps", "thpsCustom"):
        metric = getattr(tracker, field, {})
        row = metric.get("player", {}).get(player)
        if row is not None:
            report[field] = {
                **{k: metric[k] for k in ("halfLifeSeconds", "share", "effectiveTime", "modelRevision", "healthCoverage") if k in metric},
                **{k: row[k] for k in ("hps", "sum", "channels", "rawChannels", "skill", "namedSkill") if k in row},
            }
    if segments := getattr(tracker, "healingSegments", {}).get(player):
        report["segments"] = segments
    return report


def sword_healer_rows(tracker, info, player=None):
    """Compact rows for a personal report's treatment table, without creating rankable players."""
    rows = {}
    for metric in ("rhps", "thps"):
        for key, source in getattr(tracker, metric, {}).get("displayPlayers", {}).items():
            caster = source["sourcePlayer"]
            if player is None or caster == player:
                if key not in rows:
                    rows[key] = {"name": source["name"], "occ": source["occ"], "sourceName": info.getName(caster)}
                rows[key][metric] = int(source["hps"])
    return list(rows.values())


def sword_healing_encounter(map_name, boss):
    return boss == "田承嗣" and get_thps_config(map_name, boss) is not None


def _sword_revision(data, map_name, boss):
    if not sword_healing_encounter(map_name, boss):
        return 0
    metric = (_fields(data.get("act")).get("rhps") if "act" in data else data.get("healer"))
    revision = _fields(metric).get("swordAnalysisRevision")
    return revision if type(revision) is int and 1 <= revision <= SWORD_ANALYSIS_REVISION else 0


def rhps_revision(data):
    if "act" in data:
        revision = _fields(_fields(data["act"]).get("rhps")).get("modelRevision", 1)
    else:
        revision = _fields(data.get("overall")).get("rhpsModelRevision",
                                                     _fields(data.get("healer")).get("rhpsModelRevision", 1))
    return revision if type(revision) is int and revision >= 1 else 0


def _has_segment_scores(data, map_name, boss):
    if "act" in data or not sword_healing_encounter(map_name, boss):
        return False
    from tools.HealingSegments import segment_samples
    rows = segment_samples(_fields(data.get("healer")).get("segments"), map_name, boss)
    return next(rows, None) is not None


def healing_capabilities(data, map_name, boss):
    if "act" in data:
        revision = recorded_axis_revision(_fields(data["act"]).get("thps"), map_name, boss)
    else:
        _, revision = recorded_standard_thps(data, map_name, boss)
    return revision, rhps_revision(data)


def _marginal_values(row):
    if not isinstance(row, dict):
        return None, None
    def finite(key):
        value = row.get(key)
        return value if type(value) in (int, float) and math.isfinite(value) else None
    return finite("innerDps"), finite("outerDps")


def _marginal_scores(data):
    if "act" not in data:
        return _marginal_values(_fields(data.get("skill")).get("general"))
    # A team report only needs the two availability flags for upload replacement.
    marginal = _fields(data["act"]).get("marginal")
    players = marginal.get("players") if isinstance(marginal, dict) else None
    if not isinstance(players, dict):
        return None, None
    values = [_marginal_values(row) for row in players.values()]
    return tuple(0 if any(row[i] is not None for row in values) else None for i in (0, 1))


def _read_scores(path, map_name, boss):
    with open(path, encoding="utf-8-sig") as stream:
        data = parse_statistics(stream.read())
    if "act" in data:
        timing_revision, window = healing_capabilities(data, map_name, boss)
        timing = 0 if timing_revision else None
    else:
        timing, timing_revision = recorded_standard_thps(data, map_name, boss)
        window = rhps_revision(data)
    return (timing, window, panel_revision(data), *_marginal_scores(data),
            not rhps_absorb_only(data), _sword_revision(data, map_name, boss), rdps_attribution_revision(data),
            timing_revision, _has_segment_scores(data, map_name, boss))


@lru_cache(maxsize=4096)
def _cached_scores(path, signature, map_name, boss):
    return _read_scores(path, map_name, boss)


def _stored_metrics(path, map_name, boss, *, cached=True):
    try:
        if not cached:
            return _read_scores(path, map_name, boss)
        stat = os.stat(path)
        return _cached_scores(os.path.abspath(path), (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size),
                              map_name, boss)
    except (OSError, UnicodeError, ValueError, SyntaxError):
        return None, None, None, None, None, None, False, 1, 0, False


def stored_web_metrics(path, map_name, boss, *, include_coverage=False):
    """Read standard tHPS, rHPS and panel revisions, and both marginal values from one replay version."""
    values = _stored_metrics(path, map_name, boss)
    return (*values[:6], values[8]) if include_coverage else values[:5]


def stored_marginal_scores(path, map_name, boss):
    return stored_web_metrics(path, map_name, boss)[3:5]


def healing_revision_change(path, incoming, map_name, boss):
    # A replacement decision must use the stored report even when rapid atomic
    # writes recycle an inode within the same filesystem timestamp tick.
    _, old_window, old_panel, inner, outer, complete, sword, rdps, timing_revision, segments = _stored_metrics(
        path, map_name, boss, cached=False)
    incoming_complete = not rhps_absorb_only(incoming)
    old = (timing_revision, old_window if old_window is not None else 1, old_panel or 1,
           inner is not None, outer is not None, complete if old_window is not None else incoming_complete, sword, rdps, segments)
    new = (*healing_capabilities(incoming, map_name, boss), panel_revision(incoming),
           *(v is not None for v in _marginal_scores(incoming)), incoming_complete,
           _sword_revision(incoming, map_name, boss), rdps_attribution_revision(incoming),
           _has_segment_scores(incoming, map_name, boss))
    if any(a > b for a, b in zip(old, new)):
        return "downgrade"
    if any(b > a for a, b in zip(old, new)):
        return "upgrade"
    return None
