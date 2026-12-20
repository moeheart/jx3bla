"""离线复核东方未暝单场机制，不生成玩家名单、开荒评分或上传队列。"""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import contextlib
from functools import partial
import io
import json
from pathlib import Path
from types import SimpleNamespace

from data.BattleLogData import BattleLogData
from replayer.boss.futujilu.DongfangWeiming import DongfangWeimingReplayer, dongfang_encounter
from tools.Names import isFutuMap


def validate_equipment(path, bld):
    """Use a fresh actor for every pull so missing gear cannot be filled from another pull."""
    from replayer.ActorReplayPro import ActorProReplayer
    from tools.ValidateLuoyang import ValidationWindow, make_config

    window = ValidationWindow()
    window.equipmentTableCache = _equipment_tables
    with contextlib.redirect_stdout(io.StringIO()):
        actor = ActorProReplayer(make_config(), [str(path), 0, 1], "", {str(path): bld}, window)
        if actor.FirstStageAnalysis() != 0:
            raise ValueError("无法读取战斗信息")
    bases = list(actor.baseAttribDict.values())
    return dict(players=len(bases), missing=len(actor.attributeStatus.get("missingEquipmentPlayers", {})),
                estimated=sum(bool(b and b.get("_estimated")) for b in bases),
                unmodeled=sum(bool(b and b.get("_unmodeledEffects")) for b in bases),
                warnings=sum(bool(b and b.get("_warnings")) for b in bases),
                errors=len(actor.attributeStatus.get("equipmentErrors", {})))


_equipment_tables = {}


def validate(path, *, equipment=False):
    bld = BattleLogData()
    with contextlib.redirect_stdout(io.StringIO()):
        bld.loadFromJcl(str(path))
    info = bld.info
    if not isFutuMap(info.map) or not dongfang_encounter(bld, info.boss):
        return {"file": path.name[:19], "skipped": True}
    start, end = bld.log[0].time, bld.log[-1].time
    replay = DongfangWeimingReplayer(bld, {k: p.occ for k, p in info.player.items()},
                                    start, end, end - start, "东方未暝",
                                    SimpleNamespace(item={"actor": {"filter": ""}}))
    replay.initBattle()
    for event in bld.log:
        replay.analyseSecondStage(event)
    replay.countFinal()
    detail = replay.detail
    json.dumps(detail, allow_nan=False)
    data = detail["dongfang"]
    duration = replay.finalTime - start
    assert 0 < duration <= end - start
    environment = replay.bh.log["environment"]
    anchors = {(e["start"], e["skillname"]) for e in environment}
    for events in [environment, *replay.bh.log["call"].values()]:
        for e in events:
            assert start <= e["start"] <= e["start"] + e["duration"] <= replay.finalTime
            assert not e["duration"] or e["skillid"] == "35843"
            assert not e["skillname"].startswith(("操控飞刃台", "操作飞刃台", "星尘共鸣", "覆灭中止"))
            if "teamStart" in e:
                assert (e["teamStart"], e["teamName"]) in anchors and e["teamStart"] <= e["start"]
    assert [e["start"] - start for e in environment if e["skillid"] == "45679"] == [
        c["start"] for c in detail["collapse"] if c["start"] is not None]
    assert len(replay.potList) == len(data["nails"])
    assert all(len(p) == 7 and p[2] == 2 and p[6] == 0 and p[5] for p in replay.potList)
    for name, items in data.items():
        for row in items:
            assert 0 <= row["start"] <= row["end"] <= duration, (path.name, name, row["round"], row["start"], row["end"])
    for row in data["nails"]:
        assert row["absorbed"] == sum(h["absorbed"] for h in row["heals"])
        assert row["split"] is None or row["before"] + row["after"] == row["absorbed"]
        assert row["total"] == row["heal"] + row["absorbed"]
    for row in data["iron"]:
        assert all(0 <= e["time"] <= duration for e in row["events"])
    for row in data["adds"]:
        assert row["damage"] == sum(r["damage"] for r in row["players"].values())
        assert row["damage"] == sum(r["damage"] for r in row["targets"])
        assert len(row["targets"]) <= row["expected"]
    main = sum(s["battle"]["bodyDamage"] for s in replay.statDict.values())
    deduction = sum(c["damage"] for c in detail["collapse"])
    assert detail["bodyDamageSummary"] == {"players": main, "mechanism": deduction}
    result = dict(file=path.name[:19], win=replay.win, ms=duration, bodyDamage=main,
                mechanismDamage=deduction, windows=len({r["round"] for r in data["iron"]}),
                iron=sum(bool(r["index"]) for r in data["iron"]), nails=len(data["nails"]),
                adds=len(data["adds"]), collapse=len(detail["collapse"]),
                deductions=[{"raw": c.get("rawDamage"), "effective": c["damage"]}
                            for c in detail["collapse"] if c["result"] == "本体扣血"])
    if equipment:
        result["equipment"] = validate_equipment(path, bld)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="JCL 或所在目录")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--equipment", action="store_true", help="逐场独立检查装备，统计缺件、估算与特效告警人次")
    args = parser.parse_args()
    files = sorted({f for p in args.inputs for f in (p.glob("*(868)-*.jcl") if p.is_dir() else [p])})
    if not files:
        parser.error("没有找到浮屠寂庐日志")
    counts = Counter()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for result in pool.map(partial(validate, equipment=args.equipment), files):
            counts["skipped" if result.get("skipped") else "checked"] += 1
            counts.update(result.get("equipment", {}))
            print(json.dumps(result, ensure_ascii=False), flush=True)
    print(dict(counts))


if __name__ == "__main__":
    main()
