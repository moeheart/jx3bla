"""Audit only the two 14 Dec Luoyang runs using 9.0.7 code and public 10121 tables.

Run from the 9.0.7 checkout. No network or uploads. The output omits chat messages, recipient identifiers,
prices, account names and absolute item handles.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone, timedelta
from itertools import product
import json
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path.cwd()))
from data import LootScanner as scanner
from data.RecorderProfiles import _recording
from tools.BuildLootCatalog import MENU, table

BJ = timezone(timedelta(hours=8))
CUT = int(datetime(2026, 12, 14, 7, tzinfo=BJ).timestamp())
END = int(datetime(2026, 12, 14, 13, 32, tzinfo=BJ).timestamp())
MAPS = (828, 835)
EXTRA_MARK = "秘境宝藏·武林通鉴"


def clock(ts):
    return datetime.fromtimestamp(ts, BJ).strftime("%H:%M:%S")


def load_sources(src):
    menu = src / "loot/unpack_result/ui/Scheme/Case"
    hd = src / "hd/unpack_result/ui/Scheme/Case/cyclopaedia"
    assert all(json.loads((src / name / "manifest.json").read_text(encoding="utf-8"))["version"]
               == "1.6.0.10121" for name in ("loot", "hd"))
    rows = defaultdict(lambda: defaultdict(set))

    def add(key, mid, boss, source):
        if mid not in MAPS:
            return
        boss = "伊曼双子" if boss.startswith("伊曼") else boss
        if boss in scanner.BOSSES:
            rows[mid, key][source].add(1 + scanner.BOSSES.index(boss))

    for mid in MAPS:
        text = (menu / f"DungeonBossItem/MapID{mid}.lua").read_text(encoding="gb18030")
        for tab, idx, variant, boss in MENU.findall(text):
            add(f"{tab}/{idx}", mid, boss, "map")
    indices = {(int(x["MapID"]), int(x["BossIndex"])): x["BOSS"] for x in table(hd / "DungeonBoss.txt")
               if x["MapID"].isdigit() and x["BossIndex"].isdigit()}
    for tab in (5, 6, 7, 8):
        for row in table(menu / f"ItemSourceList_{tab}.txt"):
            if row["ItemIndex"].isdigit():
                for mid, idx in re.findall(r"(\d+)-(\d+)", row["SourceBoss"]):
                    add(f"{tab}/{row['ItemIndex']}", int(mid), indices.get((int(mid), int(idx)), ""), "source")
    for row in table(hd / "DungeonDrop.txt"):
        if all(row[k].isdigit() for k in ("BelongMapID", "TabType", "ID")):
            for boss in row["Get_Desc"].removeprefix("{[").removesuffix("]}").split(","):
                add(f"{row['TabType']}/{row['ID']}", int(row["BelongMapID"]), boss, "drop")
    templates = {}
    for tab, name in ((5, "Other"), (6, "Custom_Weapon"), (7, "Custom_Armor"), (8, "Custom_Trinket")):
        for row in table(src / f"hd/unpack_result/settings/item/{name}.tab"):
            templates[f"{tab}/{row['ID']}"] = row["Name"]
    return rows, templates


def inspect_source(name, mid, tables):
    rows, templates = tables
    variants = [v["template"] for v in scanner.catalog()[name]["variants"] if mid in v["maps"]]
    assert variants and all(templates[k] == name for k in variants)
    expected = set(scanner.sources(name, mid))
    matching = [key for key in ("map", "source", "drop")
                if set().union(*(rows[mid, v][key] for v in variants)) == expected]
    return matching


def item_handle(msg):
    blocks = [x for x in re.findall(r"<text>(.*?)</text>", msg, re.S) if 'name="itemlink"' in x]
    assert len(blocks) == 1
    return int(re.search(r"\buserdata=(\d+)", blocks[0])[1])


def selected(root):
    choices = []
    for p in root.glob("*/userdata/chat_log/chatlog*.db"):
        if p.stat().st_mtime < CUT:
            continue
        with closing(sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            if con.execute("SELECT 1 FROM ChatLog WHERE time BETWEEN ? AND ? LIMIT 1", (CUT, END)).fetchone():
                choices.append(p)
    assert len(choices) == 1, "Pass the MY#DATA root for this two-raid sample"
    shard = choices[0]
    account = shard.parents[2]
    uid = account.name.split("@")[0]
    day_logs = {}
    for path in (account / "userdata/combat_logs").glob("*.jcl"):
        if path.stat().st_mtime < CUT:
            continue
        info = _recording(path, True)
        if info and info[0] == uid and CUT <= info[1] <= END:
            day_logs[info[1]] = (path, info[2])

    class DayOnly:
        def glob(self, pattern):
            assert pattern == "*.jcl"
            return [p for p, _ in day_logs.values()]

    fights = scanner.encounters(DayOnly(), uid, CUT, END)
    events = scanner.read_chat([shard], CUT, END)
    return shard, day_logs, fights, events


def jcl_observations(paths, mid, handles, names):
    markers, stacks, hits = [], [], 0
    keys = set().union(*scanner.BOSS_CHESTS[mid])
    needles = [w.encode(codec) for w in (*names, "开始拍卖", "分配给", "以[0金]记录给了")
               for codec in ("gbk", "utf8")]
    test = re.compile(rb"(?<!\d)(?:" + b"|".join(str(x).encode() for x in handles) + rb")(?!\d)")
    for path in paths:
        raw = path.read_bytes()
        hits += sum(x in raw for x in needles)
        assert not test.search(raw), "Numeric match requires context"
        for stamp, template in scanner.CHEST_EVENT.findall(raw):
            if int(template) in keys:
                markers.append([clock(int(stamp)), int(template)])
        found = set()
        for line in re.findall(rb"\t13\t\{([^}\r\n]+)", raw):
            p = line.split(b",")
            if len(p) > 8 and p[4] == b"3220" and p[8] == b"10" and p[1] == b"false":
                found.add(int(p[5]))
        stacks.append(sorted(found))
    return {"file_count": len(paths), "chest_template_registrations": sorted(markers),
            "buff_3220_10_stacks_by_file": stacks, "literal_loot_markers": hits, "exact_handle_hits": 0}


def match_distribution(rows):
    assigned, pickup = [], defaultdict(list)
    for t, channel, _, plain, rich in rows:
        if channel != "MSG_ITEM":
            continue
        if m := scanner.ASSIGN.fullmatch(plain.strip()):
            assigned.append((item_handle(rich), t, m[1], m[3], int(m[2] or 1)))
        elif m := scanner.OBTAIN.fullmatch(plain.strip()):
            pickup[t, m[2], m[1]].append((item_handle(rich), int(m[3] or 1)))
    mismatches, output = Counter(), []
    for h, ts, name, person, qty in assigned:
        candidates = pickup[ts, name, person]
        assert len(set(q for _, q in candidates)) == 1
        other, actual = candidates.pop()
        assert h != other
        if qty != actual:
            mismatches[f"{name} ×{actual}"] += 1
        output.append((h, ts, name, person == "你", actual))
    assert len({e[0] for e in output}) == len(output)
    return sorted(output), mismatches


def logical_counts(records, mid, assigned):
    fixed, multi = Counter(), []
    for h, ts, name, _, _ in assigned:
        if scanner.catalog()[name]["kind"] != "装备":
            continue
        bosses = scanner.sources(name, mid)
        if len(bosses) == 1:
            fixed[bosses[0]] += 1
        else:
            multi.append((name, bosses, clock(ts)))
    target = []
    for record in sorted(records, key=lambda x: x["boss"]):
        all_items = Counter(record["items"]) | Counter(record["inferred"]) | Counter(record["bonus"])
        target.append(sum(q for n, q in all_items.items() if scanner.catalog()[n]["kind"] == "装备"))
    alternatives = 0
    for candidate in product(*(x[1] for x in multi)):
        totals = fixed + Counter(candidate)
        alternatives += [totals[k] for k in range(1, 6)] == target
    return {"shared_equipment": multi, "scanner_total_equipment_by_boss": target,
            "possibilities_at_fixed_equipment_counts": alternatives}


def clusters(assigned, mid):
    groups = []
    for item in assigned:
        if not groups or item[0] - groups[-1][-1][0] > 32:
            groups.append([])
        groups[-1].append(item)
    offset = assigned[0][0]
    out = []
    for pack in groups:
        fixed = Counter()
        categories = Counter()
        for h, ts, n, own, qty in pack:
            categories[scanner.catalog()[n]["kind"]] += 1
            if len(src := scanner.sources(n, mid)) == 1:
                fixed[src[0]] += 1
        anchor = fixed.most_common(1)[0][0] if fixed and max(fixed.values()) >= 3 else None
        conflicts = [n for _, _, n, _, _ in pack if anchor and anchor not in scanner.sources(n, mid)]
        out.append({"span": [pack[0][0]-offset, pack[-1][0]-offset], "records": len(pack),
                    "units": sum(x[4] for x in pack), "counts": categories, "unique_sources": fixed,
                    "candidate": anchor, "outside_candidate": conflicts,
                    "shared_equipment": [n for _, _, n, _, _ in pack if len(scanner.sources(n, mid)) > 1
                                         and scanner.catalog()[n]["kind"] == "装备"]})
    return out


def summarize(shard, day_logs, fights, mid, session, raid, tables):
    local = [f for f in fights if (f[2], f[3]) == (mid, session)]
    lo, hi = min(f[0] for f in local), max(e.ts for e in raid if e.kind == "assign")
    last = max(f[1] for f in local if f[4] == 5)
    owners = {day_logs[f[0]][1] for f in local}
    assert len(owners) == 1 and "" not in owners
    paths = [day_logs[f[0]][0] for f in local]
    with closing(sqlite3.connect(shard.resolve().as_uri() + "?mode=ro", uri=True)) as con:
        counts = dict(con.execute("SELECT type,count(*) FROM ChatLog WHERE time BETWEEN ? AND ? GROUP BY type",
                                  (lo, hi)))
        auction = con.execute("""
            SELECT count(*) FROM ChatLog WHERE time BETWEEN ? AND ? AND
              (instr(text,'开始拍卖')>0 OR instr(msg,'开始拍卖')>0 OR
               instr(text,'以[0金]记录给了')>0 OR instr(msg,'以[0金]记录给了')>0)
        """, (lo, hi)).fetchone()[0]
        rows = list(con.execute("SELECT time,type,talker,text,msg FROM ChatLog "
                                "WHERE time BETWEEN ? AND ? AND type IN ('MSG_ROOM','MSG_TEAM','MSG_ITEM') "
                                "ORDER BY time,rowid", (lo, hi)))
    channels = {}
    for ch in ("MSG_ROOM", "MSG_TEAM"):
        sample = [(who, txt, msg) for _, kind, who, txt, msg in rows if kind == ch]
        others = [txt for who, txt, _ in sample if who == "……"]
        mine = [(txt, msg) for who, txt, msg in sample if who.split("·")[0] in owners]
        assert len(others) + len(mine) == len(sample)
        channels[ch] = {"self": len(mine), "others_ellipsis": len(others),
                        "others_star_only": sum(txt.split("：", 1)[-1].strip() == "*" for txt in others),
                        "own_item_price": sum("itemlink" in msg and bool(re.search(r"\[\d+金", txt))
                                              for txt, msg in mine)}
    assignments, mismatches = match_distribution(rows)
    groups = clusters(assignments, mid)
    support = sum(g["records"] - len(g["outside_candidate"]) for g in groups if g["candidate"])
    self_room = [msg for _, ch, who, _, msg in rows
                 if ch == "MSG_ROOM" and who.split("·")[0] in owners and "itemlink" in msg]
    shared_names = sum(any(f'text="[{n}]"' in msg for _,_,n,_,_ in assignments) for msg in self_room)
    shared_links = sum(item_handle(msg) in {x[0] for x in assignments} for msg in self_room)
    assert len(assignments) == sum(e.kind == "assign" for e in raid)
    records, missing, loose, ranged = scanner.analyse_session(raid, mid, local)
    assert len(records) == 5 and not missing
    sources, tags = Counter(), defaultdict(Counter)
    kinds = defaultdict(Counter)
    cards = defaultdict(list)
    for handle, ts, name, own, qty in assignments:
        kind = scanner.catalog()[name]["kind"]
        kinds["self" if own else "others"][kind] += 1
        if kind in scanner.REGULAR:
            verified = inspect_source(name, mid, tables)
            sources["+".join(verified)] += 1
            assert "map" in verified and "source" in verified and ts > last
            bosses = scanner.sources(name, mid)
            if len(bosses) == 1:
                tags[bosses[0]][kind] += 1
                if kind == "套装牌":
                    assert "drop" in verified
                    cards[bosses[0]].append(name)
    return {
        "map": mid, "from": clock(lo), "through": clock(hi), "last_boss_end": clock(last),
        "channels": counts, "masking": channels, "open_or_clear_text_any_channel": auction,
        "assignments_total": len(assignments), "assignments_by_recipient": kinds,
        "own_room_links_also_assigned_by_name": shared_names, "own_room_links_matching_handle": shared_links,
        "weekly_chest_messages": sum(ch == "MSG_ITEM" and EXTRA_MARK in txt for _,ch,_,txt,_ in rows),
        "matched_same_second_item_recipient": len(assignments), "stack_corrections": mismatches,
        "units_from_paired_obtain": sum(x[4] for x in assignments),
        "assigned_after_last_boss": sum(t > last for h,t,n,p,q in assignments),
        "regular_source_crosscheck": sources, "single_source_regular_by_boss": tags,
        "distinct_set_token_names_by_boss": {b:len(set(names)) for b, names in cards.items()},
        "scanner_core_bosses": len(records), "scanner_loose": loose, "scanner_ranged_times": len(ranged),
        "equipment_constraints": logical_counts(records, mid, assignments),
        "handle_groups": groups, "candidate_and_catalog_compatible": support,
        "jcl": jcl_observations(paths, mid, {x[0] for x in assignments}, {x[2] for x in assignments})
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("recorder_root", type=Path)
    p.add_argument("source", type=Path, help="Path to the 10121 extract with hd and loot stages")
    args = p.parse_args()
    shard, day_logs, fights, events = selected(args.recorder_root)
    groups = scanner.raid_sessions(events, fights)
    tables = load_sources(args.source)
    assert sorted(m for m,t in groups) == list(MAPS)
    print(json.dumps({"date":"2026-12-14", "zone":"UTC+08:00", "source":"1.6.0.10121",
                      "runs":[summarize(shard, day_logs, fights, mid, session, raid, tables)
                              for (mid, session), raid in sorted(groups.items())]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
