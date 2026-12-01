"""固定 3T4N18D 的九种换人和全部 75 种换人。仓库根目录运行：

python -X utf8 docs/9.0/换人前后边际排序探针.py

模拟参数不对应具体技能。百分比都是全团有效乘区的增量，采用万分位，
同区加法、跨区乘法。防御列指穿过防御后的等效伤害提升。固定时长、
动作、存活和目标，所有增益同时作用于所有人的直伤，包括提供者自己。
"""
from dataclasses import dataclass, replace
from itertools import combinations


BPS = 10000
SCALE = BPS ** 3


@dataclass(frozen=True)
class Player:
    name: str
    base: int
    strain: int = 0
    defense: int = 0
    vulnerability: int = 0


# 3T、4N 的三列依次为无双、防御、易伤。除角色直伤外没有额外触发。
RAID = (
    Player("T1", 14500, 280, 90, 0),
    Player("T2", 12000, 100, 200, 110),
    Player("T3", 16000, 0, 200, 120),
    Player("N1", 0, 230, 40, 240),
    Player("N2", 0, 120, 120, 320),
    Player("N3", 0, 0, 300, 150),
    Player("N4", 0, 250, 160, 120),
) + tuple(Player(f"D{i + 1}", 43000 + 1000 * i) for i in range(18))
CANDIDATES = (
    Player("T′", 14500, 140, 140, 60),
    Player("N′", 0, 280, 0, 310),
    Player("D′", 48500),
)


def multiplier(raid):
    """返回分母为 SCALE 的整数乘数，最后展示 DPS 时才舍入。"""
    return ((BPS + sum(p.strain for p in raid))
            * (BPS + sum(p.defense for p in raid))
            * (BPS + sum(p.vulnerability for p in raid)))


def raid_dps(raid):
    """前向计算整队伤害，同样以 SCALE 为分母。"""
    return sum(p.base for p in raid) * multiplier(raid)


def marginal(raid, removed):
    """从逐个受益者重算单撤，分别累加本人直伤和队友伤害变化。"""
    full = multiplier(raid)
    remaining = tuple(p for p in raid if p != removed)
    after = multiplier(remaining)
    return removed.base * full + sum(p.base * (full - after) for p in remaining)


@dataclass(frozen=True)
class Swap:
    outgoing: str
    incoming: str
    old_loss: int
    reference_gain: int
    new_loss: int
    raid_change: int

    @property
    def pre_swap_estimate(self):
        return self.reference_gain - self.old_loss


def pair_counts(rows, *, cross_role_only=False):
    same = reversed_order = split_tie = 0
    for first, second in combinations(rows, 2):
        if cross_role_only and first.outgoing[0] == second.outgoing[0]:
            continue
        predicted = first.pre_swap_estimate - second.pre_swap_estimate
        actual = first.raid_change - second.raid_change
        if predicted * actual < 0:
            reversed_order += 1
        elif (predicted == 0) != (actual == 0):
            split_tie += 1
        else:
            same += 1
    return same, reversed_order, split_tie


def show_attribution():
    """T1 的两种增益先整体试撤，再对其在队友上的交互平分。"""
    tank = RAID[0]
    rest = RAID[1:]
    # 四个世界中保留相同队友，T1 作为只提供指定增益的零伤害来源。
    neither = raid_dps(rest)
    strain_only = raid_dps(rest + (replace(tank, base=0, defense=0),))
    defense_only = raid_dps(rest + (replace(tank, base=0, strain=0),))
    both = raid_dps(rest + (replace(tank, base=0),))
    # 两种加入顺序取平均。暂存双倍分子以保留全部整数精度。
    strain_twice = (strain_only - neither) + (both - defense_only)
    defense_twice = (defense_only - neither) + (both - strain_only)
    direct = tank.base * multiplier(RAID)
    assert 2 * direct + strain_twice + defense_twice == 2 * marginal(RAID, tank)
    print("\nT1 的两种假设直伤技能裸 DPS 分别为 9,000、5,500。")
    for base in (9000, 5500):
        print(f"直伤技能（裸 {base:,}）  {base * multiplier(RAID) / SCALE:,.2f}")
    print(f"给队友的无双增益       {strain_twice / (2 * SCALE):,.2f}")
    print(f"给队友的防御乘区增益   {defense_twice / (2 * SCALE):,.2f}")
    print(f"两种增益的共同增量     {(both - strain_only - defense_only + neither) / SCALE:,.2f}（已各分一半）")
    print(f"T1 边际 DPS 合计       {marginal(RAID, tank) / SCALE:,.2f}")


def main():
    original = raid_dps(RAID)
    benchmark = tuple(p for p in RAID if p.name != "D9")
    assert len(RAID) == 25 and len(benchmark) == 24
    print(f"旧团 3T4N18D，团队 DPS {original / SCALE:,.2f}。")
    print("候补参考边际统一在原阵容空出 D9 后评价，单位均为 DPS。")
    rows = []
    for candidate in CANDIDATES:
        reference_gain = marginal(benchmark + (candidate,), candidate)
        print(f"候补 {candidate.name} 参考边际 {reference_gain / SCALE:,.2f}")
        for outgoing in RAID:
            rest = tuple(p for p in RAID if p != outgoing)
            changed = rest + (candidate,)
            old_loss = marginal(RAID, outgoing)
            new_loss = marginal(changed, candidate)
            raid_change = raid_dps(changed) - original
            assert new_loss - old_loss == raid_change
            rows.append(Swap(outgoing.name, candidate.name, old_loss,
                             reference_gain, new_loss, raid_change))
    demo = [r for name in ("T1", "N1", "D3") for r in rows if r.outgoing == name]
    print("\n出场→入场  出场者旧边际  入场者新边际     事前估计差     前后边际差       团伤变化")
    for r in demo:
        print(f"{r.outgoing:2} → {r.incoming:2} {r.old_loss / SCALE:13,.2f}"
              f" {r.new_loss / SCALE:13,.2f} {r.pre_swap_estimate / SCALE:+14,.2f}"
              f" {(r.new_loss - r.old_loss) / SCALE:+14,.2f} {r.raid_change / SCALE:+14,.2f}")
    print("\n比较事前估计差和真实团伤变化的成对排序，分别列同序、逆序、单边平局。")
    print("固定三个出场位的九种换法", pair_counts(demo))
    for candidate in CANDIDATES:
        options = [r for r in rows if r.incoming == candidate.name]
        print(f"固定 {candidate.name}，开放全部出场位", pair_counts(options),
              "其中跨职责比较", pair_counts(options, cross_role_only=True))
    print("全部 75 种换法", pair_counts(rows))
    print("75 次换人均精确满足：当事人前后边际差 = 团伤变化。")
    show_attribution()


if __name__ == "__main__":
    main()
