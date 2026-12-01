"""Render JCL contribution details as a separate, native Mingyi Recount history file."""
from collections import defaultdict
from math import floor, fsum, isclose, isfinite
from pathlib import Path
import re

from data.RecountFile import (encounter_title, lua, pack_payload, parsed_recount_path, parsed_uuid,
                              read_payload, string_bytes, table_fields)
from tools.Names import getIDFromMap


_CHANNELS = (("rdps", 12, "输出"), ("rhps", 13, "治疗"), ("thps", 17, "化解"))


def _available(tracker, metric):
    data = getattr(tracker, metric, None)
    if not data or "player" not in data:
        return False
    if metric == "thps":
        return data.get("status") == "available"
    return data.get("status") not in ("unavailable", "unsupported")


def native_channels_preserved(actor):
    return tuple(label for metric, _, label in _CHANNELS if not _available(actor.combatTracker, metric))


def _integer_credits(points, total):
    """Distribute sub-point rounding across real contributions without changing their sum."""
    values = [floor(p) for p in points]
    missing = total - sum(values)
    if not missing:
        return values
    eligible = [i for i, p in enumerate(points) if p != values[i]]
    if not 0 <= missing <= len(eligible):
        raise ValueError("来源明细与警长总贡献不一致")
    eligible.sort(key=lambda i: points[i] - values[i], reverse=True)
    for i in eligible[:missing]:
        values[i] += 1
    return values


def _group(rows, index):
    groups = defaultdict(list)
    for row in rows:
        groups[row[index]].append(row)
    return groups


def _summary(rows):
    # Entry = (effect key, target ID, whole credit, originally nonzero, result or None).
    values = [row[2] for row in rows]
    nonzero = [row[2] for row in rows if row[3]]
    count, nz, total = len(values), len(nonzero), sum(values)
    lo, hi, nzlo = min(values), max(values), min(nonzero, default=-1)
    avg, nzavg = total // count, total // nz if nz else 0
    return [count, nz, hi, hi, lo, nzlo, lo, nzlo, total, total, avg, nzavg, avg, nzavg]


def _classes(rows):
    return {category: _summary(group) for category, group in _group(rows, 4).items()
            if category is not None}


def _details(rows, index):
    """The by-skill and by-target panels have symmetric Recount layouts."""
    result = {}
    for key, group in _group(rows, index).items():
        summary = _summary(group)
        counterparts = {}
        for peer, part in _group(group, 1-index).items():
            stat = _summary(part)
            categories = _classes(part)
            counts = {k: v[0] for k,v in categories.items()}
            nonzero = {k: v[1] for k,v in categories.items() if v[1]}
            counterparts[peer] = [stat[2], stat[3], stat[8], stat[9], counts, nonzero]
        result[key] = summary[:4] + summary[8:] + [_classes(group), counterparts]
    return result


class _Dictionary:
    def __init__(self, fields, info, encoding):
        self.info = info
        self.encoding = encoding
        self.native = {k: table_fields(fields.get(k, b"{}")) for k in (9,10,11,21)}
        self.new = {k: {} for k in self.native}
        self.public_ids = {}
        self.used_ids = set(self.native[9]) | set(self.native[10]) | set(self.native[21])
        self.used_ids.update(int(pid) for pid in (*info.player,*info.npc) if str(pid).isdigit())
        self.next_public = 0x40000001
        self.effect_keys = {}
        self.next_effect = 1

    def entity(self, pid):
        pid = str(pid)
        if pid.isdigit():
            value = int(pid)
            if value in self.native[9] or value in self.new[9]:
                return value
            name = self.info.getName(pid)
            occ = self.info.getOcc(pid)
            force = int(occ) if str(occ).isdigit() else 0
        elif pid.startswith("*"):
            if pid in self.public_ids:
                return self.public_ids[pid]
            while self.next_public in self.used_ids:
                self.next_public += 1
            value = self.next_public
            self.next_public += 1
            self.public_ids[pid] = value
            name, force = "公共归因·" + pid[1:], 0
        else:
            raise ValueError("茗伊统计需要可识别的角色或目标")
        self.used_ids.add(value)
        for k,v in ((9,name),(10,force),(21,name)):
            if value not in self.native[k]:
                self.new[k][value] = v
        return value

    def effect(self, metric, source):
        label = source.name or source.source_key
        cache_key = (metric, label)
        if cache_key in self.effect_keys:
            return self.effect_keys[cache_key]
        # Register a skill display entry even for buff-derived credit. Recount otherwise
        # appends (HOT) to mitigation and received-healing labels.
        meta_id, meta_level = 0, 1
        match = re.search(r"(?:^|[:, ])([12],\d+,\d+)$", source.source_key.replace('"', ''))
        if match:
            original = self.native[11].get(match[1].encode("ascii"))
            if original:
                meta = table_fields(original)
                if meta.get(3) == b"1":
                    meta_id, meta_level = int(meta[4]), int(meta[5])
                if re.fullmatch(r"[#\d, ]+", label) and 1 in meta:
                    label = string_bytes(meta[1]).decode(self.encoding)
        key = f"1,0,{self.next_effect}"
        while key.encode("ascii") in self.native[11]:
            self.next_effect += 1
            key = f"1,0,{self.next_effect}"
        self.next_effect += 1
        self.effect_keys[cache_key] = key
        self.new[11][key] = [label, False, 1, meta_id, meta_level]
        return key

    def append_to(self, fields):
        for k, extras in self.new.items():
            if extras:
                original = fields.get(k, b"{}").rstrip()
                sep = b"," if self.native[k] and original[:-1].rstrip()[-1:] not in (b",", b";") else b""
                fields[k] = original[:-1] + sep + lua(extras, self.encoding)[1:]


def _player_record(metric, events, credited, dictionary):
    sources = defaultdict(list)
    for event in events:
        sources[dictionary.effect(metric,event)].append(event)
    if not sources:
        if credited:
            raise ValueError("警长已计分，但缺少对应的来源明细")
        return [0,0,{},{},{}]
    raw = [fsum(e.amount for e in group) for group in sources.values()]
    if not isclose(fsum(raw), credited, rel_tol=1e-9, abs_tol=1e-5):
        raise ValueError("来源明细与个人统计不一致")
    total = round(credited)
    rows = []
    for (key, group), budget in zip(sources.items(), _integer_credits(raw, total)):
        amounts = _integer_credits([e.amount for e in group], budget)
        for e, amount in zip(group, amounts):
            rows.append((key, dictionary.entity(e.target), amount, e.amount != 0, e.result))
    return [total, total, _classes(rows), _details(rows,0), _details(rows,1)]


def _channel_time(fields, channel):
    raw = fields.get(channel, b"{}")
    first = re.match(rb"\{\s*(?:\[1\]\s*=\s*)?(\d+(?:\.\d+)?)\s*[,}]", raw)
    value = first[1] if first else table_fields(raw).get(1, fields[6])
    seconds = float(value)
    if not isfinite(seconds) or seconds < 0:
        raise ValueError("无效的茗伊频道计时")
    return int(seconds) if seconds.is_integer() else seconds


def _validate_encounter(info, fields):
    markers = getattr(info, "recountMarkers", ())
    ids = {m[1].strip('"') for m in markers}
    ends = [m[5] for m in markers if not m[0]]
    if len(ids) != 1 or not any(m[0] for m in markers) or not ends:
        raise ValueError("JCL 缺少单场茗伊战斗起止标记")
    expected = ids.pop()
    encoding, title = encounter_title(fields[1], fields[2], expected)
    if abs(int(fields[7]) - ends[-1]) >= 1000:
        raise ValueError("茗伊存档与 JCL 的战斗时长不符")
    map_id = str(info.map) if str(info.map).isdigit() else getIDFromMap(info.map)
    if str(map_id).isdigit() and 20 in fields and int(fields[20]) != int(map_id):
        raise ValueError("茗伊存档与 JCL 地图不符")
    return encoding, expected, title


def render_recount(source_path, actor):
    """Build a separate derived file. The caller publishes these bytes without replacing any history."""
    from replayer.RecountCredits import iter_recount_credits

    fields = table_fields(read_payload(Path(source_path))[7:])
    encoding, uuid, title = _validate_encounter(actor.bld.info, fields)
    tracker = actor.combatTracker
    metrics = {metric: index for metric,index,_ in _CHANNELS if _available(tracker,metric)}
    if not metrics:
        raise ValueError("这场战斗没有可回写的贡献统计")
    dictionary = _Dictionary(fields, actor.bld.info, encoding)
    rows = {metric: {} for metric in metrics}
    for metric, pid, events in iter_recount_credits(actor):
        owners = rows.get(metric)
        if owners is None:
            continue
        total = getattr(tracker,metric)["player"][pid]["sum"]
        owner = dictionary.entity(pid)
        owners[owner] = _player_record(metric,events,total,dictionary)
    clocks = {metric: _channel_time(fields, 12 if metric == "rdps" else 13) for metric in metrics}
    for metric, index in metrics.items():
        owners = rows[metric]
        expected = getattr(tracker,metric)["player"]
        if any(row["sum"] and dictionary.entity(pid) not in owners for pid,row in expected.items()):
            raise ValueError("部分队员缺少可回写的贡献明细")
        total = sum(row[0] for row in owners.values())
        fields[index] = lua([clocks[metric], total, total, owners], encoding)
    dictionary.append_to(fields)
    # The native recorder stores UUID and boss as the first two positional fields.
    other = [b"[%d]=" % key + value for key,value in fields.items() if key not in (1,2)]
    prefix = [lua(parsed_uuid(uuid), encoding), lua(title, encoding)]
    return pack_payload(b"return {" + b",".join(prefix + other) + b"}")
