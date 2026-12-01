"""Last-resort Luoyang verdict when the recorder did not receive completion events."""
from collections import Counter, deque
from dataclasses import dataclass

from tools.Names import getIDFromMap


# Each difficulty lists only bodies whose own absolute HP bar must be depleted.
# Adds, duplicates and the other difficulty's identically named boss do not contribute.
_BODIES = {
    "突利和顺": (("137976",), ("139306",), ("139360",)),
    "田承嗣": (("139113",), ("139329",), ("139382",)),
    "伊曼双子": (("138932", "138933"), ("139319", "139322"), ("139373", "139376")),
    "阿史那承庆": (("138376",), ("139323",), ("139378",)),
    "史朝义": (("138261",), ("139312",), ("139365",)),
}
_DIFFICULTIES = ("828", "835", "836")
_DEATH_WINDOW = 12000


@dataclass
class _Body:
    hp_max: int = 0
    damage: int = 0
    healing: int = 0
    last_hit: int | None = None
    exit: int | None = None
    left_at: int | None = None
    fight_state: int | None = None
    hit_while_away: bool = False
    gap_state_changed: bool = False
    needs_return_hit: bool = False
    clipped_last_hit: bool = False
    reengaged: bool = False
    changed_hp_max: bool = False

    def battle(self, event):
        if self.left_at is not None and event.fight != self.fight_state:
            self.gap_state_changed = True
        self.fight_state = event.fight
        if event.hpMax > 255:
            self.changed_hp_max |= self.hp_max not in (0, event.hpMax)
            self.hp_max = event.hpMax
        if self.last_hit is not None:
            if event.fight and self.exit is not None:
                self.reengaged = True
            elif not event.fight and self.exit is None:
                self.exit = event.time

    def hit(self, event):
        if self.exit is not None:
            self.reengaged = True
        if self.left_at is not None:
            self.hit_while_away = True
        else:
            self.needs_return_hit = False
        self.damage += event.damageEff
        self.last_hit = event.time
        self.clipped_last_hit = event.damage > event.damageEff

    def scene(self, event, allow_short_gap):
        if self.last_hit is None:
            return
        if not event.enter:
            if self.needs_return_hit:
                self.reengaged = True
            if self.left_at is None:
                self.left_at = event.time
                self.gap_state_changed = False
        elif self.left_at is not None:
            # Heroic Shi's mid-fight disappearance still takes player damage
            # on the very same entity. Require an uninterrupted battle state
            # and a further hit after reappearance before accepting its bar.
            if not (allow_short_gap and self.exit is None and self.hit_while_away and not self.gap_state_changed
                    and 0 <= event.time - self.left_at <= 2000):
                self.reengaged = True
            self.left_at = None
            self.hit_while_away = False
            self.needs_return_hit = True


def damage_verdict(replayer, boss, map_name, start, end, recorded_end):
    """Return an explicitly inferred verdict. A conflicting or missing HP bar abstains."""
    map_id = str(map_name) if str(map_name) in _DIFFICULTIES else getIDFromMap(map_name)
    if boss not in _BODIES or map_id not in _DIFFICULTIES or replayer.detail.get("resetTime") is not None:
        return None
    required = _BODIES[boss][_DIFFICULTIES.index(map_id)]
    heroic_shi = boss == "史朝义" and map_id == "836"
    info = replayer.bld.info
    templates = {p: str(npc.templateID) for p, npc in info.npc.items() if str(npc.templateID) in required}
    if set(templates.values()) != set(required):
        return None
    bars = {p: _Body() for p in templates}
    players = info.player
    deaths = deque()
    recently_dead = Counter()
    peak_deaths = 0
    participants = set()
    for event in replayer.bld.log:
        if event.time > recorded_end:
            break
        if event.time < start:
            continue
        if event.dataType == "Death" and event.id in players and event.time <= end + _DEATH_WINDOW:
            if event.time <= end:
                participants.add(event.id)
            elif event.id not in participants:
                continue
            while deaths and deaths[0][0] < event.time - _DEATH_WINDOW:
                _, p = deaths.popleft()
                recently_dead[p] -= 1
                if not recently_dead[p]:
                    del recently_dead[p]
            deaths.append((event.time, event.id))
            recently_dead[event.id] += 1
            peak_deaths = max(peak_deaths, len(recently_dead))
        elif event.dataType == "Battle" and event.id in bars:
            bar = bars[event.id]
            if event.time <= end:
                bar.battle(event)
            elif event.fight and bar.last_hit is not None:
                return None
        elif event.dataType == "Scene" and event.id in bars:
            bars[event.id].scene(event, heroic_shi and event.time <= end)
        elif event.dataType == "Skill":
            if event.time <= end:
                if event.caster in players:
                    participants.add(event.caster)
                if event.target in players:
                    participants.add(event.target)
            bar = bars.get(event.target)
            if bar is None:
                continue
            if event.caster in players and event.damageEff > 0:
                if event.time > end:
                    return None
                bar.hit(event)
            if bar.last_hit is not None:
                bar.healing += max(0, event.healEff)
    n = min(len(participants), 10 if map_id == "828" else 25)
    if not n or peak_deaths * 10 >= 3 * n:
        return None
    evidence = []
    seen = set()
    for p, bar in bars.items():
        if bar.last_hit is None:
            continue
        template = templates[p]
        if (template in seen or not bar.hp_max or bar.changed_hp_max or bar.reengaged
                or bar.hit_while_away or bar.needs_return_hit):
            return None
        net = bar.damage - bar.healing
        visible_percent = 100
        if net * 100 < 99 * bar.hp_max:
            # Both 25-player versions of Shi end at 70% observed damage. Require
            # the clipped final hit and rapid disengage seen in the verified clears.
            if not (boss == "史朝义" and map_id in ("835", "836")
                    and 693 * bar.hp_max <= 1000 * net <= 707 * bar.hp_max
                    and bar.clipped_last_hit and bar.exit is not None
                    and 0 <= bar.exit - bar.last_hit <= 1500):
                return None
            visible_percent = 70
        seen.add(template)
        evidence.append(dict(npcID=p, template=template, playerDamage=bar.damage,
                             bossHealing=bar.healing, maxHP=bar.hp_max, visibleHPPercent=visible_percent,
                             lastMainDamage=bar.last_hit))
    if seen != set(required):
        return None
    last = max(row["lastMainDamage"] for row in evidence)
    exits = [bars[row["npcID"]].exit for row in evidence]
    near = [t for t in exits if t is not None and last <= t <= last + 5000]
    return dict(time=min(near) if near else last, rule="main_damage_99_without_mass_deaths",
                inferred=True, bodies=evidence, participants=n, maxDeathsIn12s=peak_deaths)


def apply_damage_verdict(replayer, evidence):
    from replayer.boss.luoyangzhizhan.LuoyangEvidence import set_confirmed_win
    if hasattr(replayer, "confirmWin"):
        replayer.confirmWin(evidence["time"], evidence["rule"])
    else:
        set_confirmed_win(replayer, evidence["time"], evidence["rule"])
    replayer.detail["winEvidence"][-1].update(evidence)
