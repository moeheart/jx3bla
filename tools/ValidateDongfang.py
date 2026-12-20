"""离线复核东方未暝单场机制，不生成玩家名单、开荒评分或上传队列。"""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

from data.BattleLogData import BattleLogData
from replayer.boss.futujilu.DongfangWeiming import DongfangWeimingReplayer, dongfang_encounter
from tools.Names import isFutuMap


def validate(path):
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
    assert all(start <= e["start"] <= e["start"] + e["duration"] <= replay.finalTime
               for events in [replay.bh.log["environment"], *replay.bh.log["call"].values()] for e in events)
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
    return dict(file=path.name[:19], win=replay.win, ms=duration, bodyDamage=main,
                mechanismDamage=deduction, windows=len({r["round"] for r in data["iron"]}),
                iron=sum(bool(r["index"]) for r in data["iron"]), nails=len(data["nails"]),
                adds=len(data["adds"]), collapse=len(detail["collapse"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="JCL 或所在目录")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    files = sorted({f for p in args.inputs for f in (p.glob("*(868)-*.jcl") if p.is_dir() else [p])})
    if not files:
        parser.error("没有找到浮屠寂庐日志")
    counts = Counter()
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for result in pool.map(validate, files):
            counts["skipped" if result.get("skipped") else "checked"] += 1
            print(json.dumps(result, ensure_ascii=False), flush=True)
    print(dict(counts))


if __name__ == "__main__":
    main()
