"""东方未暝场地轴。个人点名保留实际时间，团队轴按对应的读条起点分组。"""
from collections import defaultdict

from replayer.boss.futujilu.Iron import INNER
from replayer.boss.futujilu.Names import CALLS, CASTS

CAST_SHOUTS = {"千锋裂骨": "45646", "离殇舞": "45650", "命轨相连": "45667",
               "想走，没那么容易": "45665", "飞剪回环": "46933"}
SHOUTS = {"且入星盘": CALLS[INNER], "且入星盤": CALLS[INNER], "就拿你来": "索命链·机傀",
          "杀了他们": "召唤工匠", "双锋逐影": "猎影刺", "剔命判死": "剔命刃"}

# 10132 实录中，连环上锁和骨钉刺约迟 4 秒，碎钉刺约迟 7 秒，机傀牵引约迟 8 秒。
# 仅把同一轮的点名收进团队轴明细，不能据此把最初点名和最终被牵引者一一配对。
CALL_ANCHORS = {
    "34291": (CASTS["45646"], 1000), "35909": (CASTS["45646"], 8000),
    "34564": (CASTS["45667"], 1000), "34487": (CASTS["45667"], 5000),
    "36002": (CASTS["45665"], 1000), "36088": (CASTS["45665"], 5000),
    "34416": ("索命链·机傀", 1000), "34311": ("索命链·机傀", 10000),
    "35910": (CASTS["45680"], 1000), INNER: (CALLS[INNER], 4000),
}


def _inner_windows(shouts, calls, final):
    # 和陨铁复盘使用相同的 4 秒分轮间隔。喊话早于进场，只有缺少进场气劲才用喊话。
    entries = [(t, None) for t in shouts] + [(c["start"], c) for c in calls]
    rounds = []
    for time, target in sorted(entries, key=lambda pair: pair[0]):
        if not rounds or time - rounds[-1][0] > 4000:
            rounds.append((time, []))
        if target:
            rounds[-1][1].append(target)
    for i, (time, targets) in enumerate(rounds):
        if not targets:
            yield time, INNER, CALLS[INNER], 0, "shout", "#336699"
            continue
        start = targets[0]["start"]
        limit = rounds[i+1][0] if i+1 < len(rounds) else final
        # 重伤只结束本人的内场，团灭时多人同时重伤也不能作全队退场依据。
        exits = sorted(c["start"] + c["duration"] for c in targets if c["endReason"] == "remove")
        batches = []
        for end in exits:
            if not batches or end - batches[-1][0] > 500:
                batches.append([])
            batches[-1].append(end)
        batch = max(batches, key=lambda b: (len(b), b[-1]), default=[])
        stop = limit
        if not any(c["endReason"] == "missing" for c in targets):
            stop = min(stop, max(c["start"] + c["duration"] for c in targets))
        elif len(batch) >= 2:
            stop = min(stop, batch[-1])
        for call in targets:
            if call["endReason"] == "death":
                call["description"] = "重伤离场"
            elif call["endReason"] == "missing":
                call["duration"] = max(0, stop - call["start"])
                call["description"] = "未见移除，按同轮退场或记录边界截断"
        yield start, INNER, CALLS[INNER], stop - start, "buff", "#336699"


def build_timeline(history, points, blacklist):
    calls = defaultdict(list)
    for rows in history.log["call"].values():
        rows.sort(key=lambda item: item["start"])
        for row in rows:
            calls[row["skillid"]].append(row)
    casts = defaultdict(list)
    shouts, spin_starts = [], []
    for t, skill, name, _, kind, _ in points:
        if kind == "cast":
            casts[skill].append(t)
        elif name == CALLS[INNER]:
            shouts.append(t)
        if skill == "45650":
            spin_starts.append(t)
    events = list(_inner_windows(shouts, calls[INNER], history.finalTime))
    for point in points:
        t, skill, name, _, kind, color = point
        if name == CALLS[INNER]:
            continue
        if kind == "shout" and any(abs(t - cast) <= 500 for cast in casts[skill]):
            continue
        # 旋舞剪的持续段另有读条，起手存在时只标第一次。
        if skill == "45651":
            if any(0 <= t - start <= 5000 for start in spin_starts):
                continue
            point = (t, skill, CASTS["45650"], 0, kind, color)
        events.append(point)

    anchors = defaultdict(list)
    for t, skill, name, duration, kind, color in sorted(events):
        if kind[0] + skill in blacklist:
            continue
        history.setEnvironment(skill, name, "4516" if kind == "skill" else "2031",
                               t, duration, 1, name, kind, color)
        anchors[name].append(t)
    for skill, (name, delay) in CALL_ANCHORS.items():
        for call in calls[skill]:
            for start in reversed(anchors[name]):
                if 0 <= call["start"] - start <= delay:
                    call.update(teamStart=start, teamName=name)
                    break
