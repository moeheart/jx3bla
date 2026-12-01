"""Optional per-hit and per-settlement detail for the in-game Recount export."""
from collections import defaultdict, namedtuple
from itertools import groupby
from operator import itemgetter

from replayer.HealingSkills import healing_credit_key


RecountCredit = namedtuple("RecountCredit", "source_key name target amount result hit")


class RecountCredits:
    def __init__(self):
        self.hit = 0
        self.time = None
        self.result = None
        self.damage = defaultdict(list)
        self.healing = {k: defaultdict(list) for k in ("legacy", "rhps", "thps")}
        self.direct_results = {}

    def observe(self, event):
        self.hit += 1
        self.time = event.time
        critical = getattr(event, "isCritical", None)
        self.result = None if critical is None else (5 if critical else 0)
        if event.heal > 0:
            key = (event.caster, event.target, event.time, event.full_id.strip('"'))
            # Several packets can have the same identity and timestamp. Only
            # attach a result if all of their native crit flags agree.
            previous = self.direct_results.get(key, self.result)
            self.direct_results[key] = self.result if previous == self.result else None

    def record_damage(self, owner, skill, target, amount):
        self.damage[owner].append((self.hit, skill, target, amount, self.result))

    def record_healing(self, metric, time, caster, target, channel, skill, points):
        key = healing_credit_key(skill, channel)
        self.healing[metric][caster].append((key, target, time, points))

    def record_thps(self, time, caster, target, channel, skill, points):
        self.record_healing("thps", time, caster, target, channel, skill, points)

    def damage_rows(self, skills, entries):
        # A single JCL hit may receive several credits with the same display
        # name, e.g. different levels of one Buff or multiple instances.
        for hit, portions in groupby(entries, itemgetter(0)):
            combined = {}
            for _, skill, target, amount, result in portions:
                name = skills[skill]["name"]
                group = name, target
                if group in combined:
                    combined[group][1] += amount
                else:
                    combined[group] = [skill, amount, result]
            for (name, target), (skill, amount, result) in combined.items():
                yield RecountCredit(skill.replace('"', ''), name, target, amount, result, hit)

    def healing_rows(self, caster, skills, entries):
        for skill, target, time, amount in entries:
            native = skill.split(",", 1)[1] if skill.startswith(("needleFirst,", "needlePulse,")) else skill
            native = native.strip('"')
            result = self.direct_results.get((caster, target, time, native)) if native.startswith(("1,", "2,")) else None
            yield RecountCredit(skill.replace('"', ''), skills[skill]["name"], target, amount, result, None)


def iter_recount_credits(actor):
    """Yield (metric, owner, iterable of RecountCredit) from the completed scoring pass."""
    tracker = actor.combatTracker
    credits = getattr(tracker, "recountCredits", None)
    if credits is None:
        raise ValueError("该次复盘未采集游戏统计面板明细")
    for metric in ("rdps", "rhps", "thps"):
        production = getattr(tracker, metric, None)
        if not production or "player" not in production:
            continue
        if metric == "thps" and production.get("status") != "available":
            continue
        source = "legacy" if metric == "rhps" and production.get("status") == "legacyNoHealth" else metric
        for owner, row in production["player"].items():
            if metric == "rdps":
                events = credits.damage_rows(row["skill"], credits.damage.get(owner, ()))
            else:
                events = credits.healing_rows(owner, row["skill"], credits.healing[source].get(owner, ()))
            yield metric, owner, events
