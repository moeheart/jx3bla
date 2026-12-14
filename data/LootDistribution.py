"""Reconcile masked-chat distributions. Only public item counts go into battle records."""
from collections import Counter, defaultdict
from dataclasses import replace

from data.LootCatalog import BOSSES, REGULAR, battle_id, catalog, expected, regular_counts, sources
from tools.Names import LUOYANG_FIRST_NERF

# Observed allocation gaps are 2, 13 or 28 in a boss batch, and at least 65
# between batches. A close link alone never identifies a boss.
MAX_LINK_GAP = 32


def _known_recipient(person):
    # A shared mask cannot establish that two messages refer to one player.
    return bool(person.strip('[] ….*＊'))


def pair_obtains(events):
    """Match after shard deduplication, before raid_sessions drops personal rewards."""
    assignments = defaultdict(list)
    obtains = defaultdict(list)
    for i, event in enumerate(events):
        if (event.kind not in ('assign', 'pickup') or event.ts < LUOYANG_FIRST_NERF
                or not _known_recipient(event.person)):
            continue
        key = event.ts, event.name, event.person
        if event.kind == 'assign':
            assignments[key].append(i)
        else:
            obtains[key].append(event.qty)
    for key, indices in assignments.items():
        quantities = obtains.get(key, ())
        # Never guess which of several different stacks belongs to which link.
        if len(indices) != len(quantities) or len(set(quantities)) != 1:
            continue
        quantity = quantities[0]
        if quantity < 1 or any(events[i].qty not in (1, quantity) for i in indices):
            continue
        if quantity > 1 and catalog()[key[1]]['kind'] != '材料':
            continue
        for i in indices:
            events[i] = replace(events[i], qty=quantity, paired=True)


def _anchors(rows, mid):
    # Count distinct names, not repeated copies of one item.
    return Counter(src[0] for name in {e.name for e in rows}
                   if len(src := sources(name, mid)) == 1)


def _settlements(rows, mid):
    waves = defaultdict(list)
    for e in rows:
        if _known_recipient(e.person):
            waves[e.ts, e.person].append(e)
    result = {}
    for key, group in waves.items():
        counts = _anchors(group, mid)
        if len(counts) == 1:
            boss, count = next(iter(counts.items()))
            if count >= 2 and all(boss in sources(e.name, mid) for e in group):
                result[key] = boss
    return result


def _link_groups(rows):
    frequency = Counter(e.handle for e in rows)
    groups = []
    for e in sorted(rows, key=lambda x: x.handle):
        if not e.handle or frequency[e.handle] != 1:
            # Keep ambiguous links for other evidence only.
            yield [e]
            continue
        if not groups or e.handle - groups[-1][-1].handle > MAX_LINK_GAP:
            groups.append([])
        groups[-1].append(e)
    yield from groups


def _quantities(rows):
    counts = Counter()
    for e in rows:
        counts[e.name] += e.qty
    return counts


def _group_assignments(rows, mid, has_stage):
    waves = _settlements(rows, mid)
    assigned = defaultdict(list)
    batches = defaultdict(list)
    stage, mixed, unresolved = Counter(), Counter(), Counter()
    for group in _link_groups(rows):
        counts = _anchors(group, mid)
        strong = [b for b, count in counts.items() if count >= 3]
        boss = strong[0] if len(strong) == 1 else None
        if boss:
            first = group[0]
            # A separate stage chest precedes the fourth regular allocation.
            # Neither its timing nor the catalog proves the actual contents.
            if (boss == 4 and catalog()[first.name]['ranged'] and boss not in sources(first.name, mid)
                    and all(boss in sources(e.name, mid) for e in group[1:])):
                (stage if has_stage else unresolved)[first.name] += first.qty
                group = group[1:]
            if (all(boss in sources(e.name, mid) for e in group)
                    and all(waves.get((e.ts, e.person), boss) == boss for e in group)):
                assigned[boss].extend(group)
                batches[boss].append(group)
                continue
        # Several conflicting sources, or a foreign item in an otherwise
        # identifiable batch, can indicate an extra chest. Keep it local.
        if len(counts) > 1 or (len(group) > 1 and any(not sources(e.name, mid) for e in group)):
            mixed.update(_quantities(group))
            continue
        for e in group:
            candidates = sources(e.name, mid)
            b = candidates[0] if len(candidates) == 1 else waves.get((e.ts, e.person))
            if b:
                assigned[b].append(e)
            else:
                unresolved[e.name] += e.qty
    return assigned, batches, stage, mixed, unresolved


def reconcile(rows, mid, old_records, has_stage):
    """Keep incomplete groups out of the denominator and all observed units in local totals."""
    assigned, batches, stage, mixed, loose = _group_assignments(rows, mid, has_stage)
    loose.update(stage)
    loose.update(mixed)
    previous = {rec['boss']: rec for rec in old_records}
    records, incomplete = [], []
    tails, shared = {}, {}
    for b, group in sorted(assigned.items()):
        counts = _quantities(group)
        required = Counter(expected(mid, b))
        core = Counter({n: q for n, q in counts.items() if catalog()[n]['kind'] in REGULAR})
        tail = None
        if regular_counts(core) != required:
            # One additional final equipment/token was observed on normal maps.
            # It remains an estimate, never an increase in the regular quota.
            extra_kind = {828: '装备', 835: '套装牌'}.get(mid)
            if (len(batches[b]) == 1 and len(batches[b][0]) == len(group)
                    and catalog()[group[-1].name]['kind'] == extra_kind and group[-1].qty == 1):
                tail = group[-1].name
                core -= Counter({tail: 1})
            if regular_counts(core) != required:
                incomplete.append(BOSSES[b-1])
                loose.update(counts)
                continue
        if tail:
            tails[b] = tail
        ambiguous = {n: q for n, q in core.items() if len(sources(n, mid)) > 1}
        if ambiguous:
            shared[b] = ambiguous
        inferred, bonus = {}, {}
        for name, qty in counts.items():
            if core[name] == qty:
                continue
            if catalog()[name]['kind'] == '额外掉落' and len(sources(name, mid)) == 1:
                target = bonus
            else:
                target = inferred
            # Repeated names use the total (including any core copy). The
            # existing wire format limits a per-boss item to 20 units.
            target[name] = min(qty, 20)
            if qty > 20:
                loose[name] += qty - 20
        opened = previous[b]['opened'] if b in previous else min(e.ts for e in group)
        records.append(dict(map=mid, boss=b, opened=opened, battle=battle_id(mid,b,opened,core),
                            items=dict(core), bonus=bonus, inferred=inferred))
    detail = dict(count=len(rows), units=sum(e.qty for e in rows), paired=sum(e.paired for e in rows),
                  stage=dict(stage), mixed=dict(mixed), tails=tails, shared=shared)
    return records, incomplete, loose, detail
