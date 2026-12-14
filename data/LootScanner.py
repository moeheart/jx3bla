"""Read local MY chat and encounter markers. Only allowlisted item counts leave this module."""
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import time
import mmap

from data.LootCatalog import BOSSES, MAPS, REGULAR, SEASON_START, battle_id, can_replace_previous, catalog, expected, regular_counts, sources
from data.LootDistribution import pair_obtains, reconcile
from data.RecorderProfiles import _file_time
from tools.Names import LUOYANG_FIRST_NERF

CHESTS={'秘境宝藏·洛阳之战':828,'秘境宝藏·普通洛阳之战':835,'秘境宝藏·英雄洛阳之战':836}
# Official NPC templates for encounter chests. The fourth boss also spawns a separate stage chest.
BOSS_CHESTS={
    828: ((140026,), (140029,), (140032,), (141646,), ()),
    835: ((140044,), (140050,), (140056,), (*range(140057,140063),141647), tuple(range(140063,140069))),
    836: ((140085,), (140091,), (140097,), (*range(140098,140104),141651), tuple(range(140104,140110)))}
STAGE_CHESTS={141646,141647,141651}
BOSS_BODIES={
    828: ((137976,), (139113,), (138932,138933), (138376,), (138261,)),
    835: ((139306,), (139329,), (139319,139322), (139323,), (139312,)),
    836: ((139360,), (139382,), (139373,139376), (139378,), (139365,))}
CHEST_EVENT=re.compile(rb'\t(\d{10})\t\d+\t8\t\{\d+,"[^"\r\n]*",(14\d{4}),')
NPC=re.compile(rb'\t8\t\{(\d+),"[^"\r\n]*",(\d+),')
HIT=re.compile(rb'\t21\t\{(\d+),(\d+),[^\r\n]*?\[13\]=([1-9]\d*)')
AUCTION=re.compile(r'\[(?:房间|团队)\]\[([^\]]+)\][：:]\s*\[([^\]]+)\]开始拍卖(?:，起步价为\[[^\]]+\]，单次最少加价为\[[^\]]+\])?')
ASSIGN=re.compile(r'分配者将：\[([^\]]+)\](?:\s*×\s*(\d+))?分配给(.+?)。')
OBTAIN=re.compile(r'(.+?)获得：\[([^\]]+)\](?:\s*×\s*(\d+))?。')
FREE=re.compile(r'\[(?:房间|团队)\]\[([^\]]+)\][：:]\s*\[[^\]]+\]将\[([^\]]+)\]以\[0金\]记录给了\[([^\]]+)\]')
MARK=re.compile(rb'\t(\d{10})\t\d+\t1\t\{(?:true|false|0|1),"[^"\r\n]+::(\d{10})::[^":]*::[^":]*::U(\d+)/\d+",\d+,(\d+)\}')
CHAT_QUERY="""WITH messages AS (
 SELECT time,hash,{channel} AS chat_type,talker,text,msg,rowid AS seq
 FROM ChatLog WHERE time BETWEEN ? AND ?
)
SELECT time,hash,chat_type,talker,text,msg,seq FROM messages
WHERE (chat_type IN ('MSG_TEAM','MSG_ROOM') AND (instr(text,'开始拍卖')>0 OR instr(text,'以[0金]记录给了')>0))
 OR (chat_type='MSG_ITEM' AND (instr(text,'分配给')>0 OR instr(text,'获得：')>0)) ORDER BY time,seq"""

# Older MY shards store numeric channels. Channel 1 includes both team and room
# messages, whose logged prefixes identify the original channel.
LEGACY_CHANNEL="""CASE
 WHEN channel=13 THEN 'MSG_ITEM'
 WHEN channel IN (1,3) AND text LIKE '[团队][%' THEN 'MSG_TEAM'
 WHEN channel IN (1,3) AND text LIKE '[房间][%' THEN 'MSG_ROOM'
END"""


@dataclass(frozen=True)
class Event:
    ts:int
    kind:str
    name:str
    person:str
    seq:int
    handle:int=0
    qty:int=1
    paired:bool=False


def item_handle(rich, name):
    blocks = [block for block in re.findall(r'<text>(.*?)</text>', rich or '', re.S)
              if 'name="itemlink"' in block and f'text="[{name}]"' in block]
    if len(blocks) == 1 and (match := re.search(r'\buserdata=(\d{1,20})\b', blocks[0])):
        return int(match[1])
    return 0


def read_chat(paths,lo,hi):
    seen=set()
    result=[]
    for path in paths:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=4)) as con:
            columns={row[1].lower() for row in con.execute('PRAGMA table_info(ChatLog)')}
            if 'type' in columns:
                channel_column='type'
            elif 'channel' in columns:
                channel_column=LEGACY_CHANNEL
            else:
                raise ValueError(f'无法识别茗伊聊天库 {path.name} 的 ChatLog 频道列（需要 type 或 channel）。')
            query=CHAT_QUERY.format(channel=channel_column)
            for ts,key,channel,who,plain,rich,seq in con.execute(query,(lo,hi)):
                key=(ts,key) if key not in ('',None) else (ts,channel,who,plain,rich,seq)
                if key in seen:continue
                seen.add(key)
                text=plain.strip()
                if channel!='MSG_ITEM':
                    m=AUCTION.fullmatch(text)
                    if m and m[1]==who and m[2] in catalog():
                        result.append(Event(ts,'open',m[2],who,seq,item_handle(rich,m[2])))
                    elif (free:=FREE.fullmatch(text)) and free[1]==who and free[2] in catalog():
                        result.append(Event(ts,'clear',free[2],(who,free[3]),seq))
                elif m:=ASSIGN.fullmatch(text):
                    if m[1] in catalog():
                        handle = item_handle(rich,m[1]) if ts >= LUOYANG_FIRST_NERF else 0
                        result.append(Event(ts,'assign',m[1],m[3],seq,handle,int(m[2] or 1)))
                elif m:=OBTAIN.fullmatch(text):
                    if m[2] in CHESTS or m[2] in catalog():
                        result.append(Event(ts,'chest' if m[2] in CHESTS else 'pickup',m[2],m[1],seq,qty=int(m[3] or 1)))
    pair_obtains(result)
    return sorted(result,key=lambda e:(e.ts,e.seq))


def damaged_boss(sample,mid):
    templates={template:boss for boss,group in enumerate(BOSS_BODIES[mid],1) for template in group}
    enemies={entity:templates[int(template)] for entity,template in NPC.findall(sample) if int(template) in templates}
    if not enemies:
        return 0
    players=set(re.findall(rb'\t4\t\{(\d+),',sample))
    damage=Counter()
    for source,target,amount in HIT.findall(sample):
        if source in players and target in enemies:
            damage[enemies[target]]+=int(amount)
    return damage.most_common(1)[0][0] if damage else 0


def encounters(directory,uid,lo,hi):
    rows=[]
    for p in directory.glob('*.jcl'):
        stamp=_file_time(p)
        if stamp is not None and not lo-14400<=stamp<=hi+60:continue
        with p.open('rb') as f:
            head=f.read(196608)
            if len(head)==196608:
                f.seek(max(f.tell(),p.stat().st_size-131072))
            sample=head+b'\n'+f.read()
            marks=list(MARK.finditer(sample))
        if not marks:continue
        m=marks[-1]
        if uid.isdigit() and m[3].decode()!=uid:continue
        start=int(m[2]);end=max(start,int(m[1]))
        if b'{true,' in m[0] or b'{1,' in m[0]:
            stamps=re.findall(rb'(?m)^\d+\t\d+\t(\d{10})\t',sample)
            end=max([end]+[int(s) for s in stamps])
        mid=int(m[4])
        title=p.name.partition(')-')[2].rsplit('(',1)[0]
        boss=3 if title.startswith('伊曼') else BOSSES.index(title)+1 if title in BOSSES else 0
        if not boss and mid in MAPS:
            boss=damaged_boss(sample,mid)
        boxes=()
        if mid in MAPS and boss:
            allowed=BOSS_CHESTS[mid][boss-1]
            boxes=tuple((int(t),int(template)) for t,template in CHEST_EVENT.findall(sample)
                        if start<=int(t)<=end and int(template) in allowed)
            if boss==4 and not any(tmp in STAGE_CHESTS for _,tmp in boxes):
                # Large logs may place the NPC registration outside the sampled tail.
                # Search for the fixed template bytes before parsing a single matching line.
                stage={828:141646,835:141647,836:141651}[mid]
                needle=f',{stage},'.encode()
                with p.open('rb') as stream, mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_READ) as raw:
                    at=raw.find(needle)
                    while at>=0:
                        begin=raw.rfind(b'\n',0,at)+1
                        match=CHEST_EVENT.search(raw,begin,at+len(needle))
                        if match and start<=int(match[1])<=end:
                            boxes+=((int(match[1]),stage),)
                        at=raw.find(needle,at+len(needle))
        rows.append((start,end,mid,boss,boxes))
    groups=[];current=None;finished=False
    for start,end,mid,boss,boxes in sorted(set(rows)):
        if current is None or mid!=current[0] or start-current[2]>5400 or boss==1 and finished:
            current=[mid,start,end];finished=False
        current[2]=max(current[2],end)
        if boss==5:finished=True
        groups.append((start,end,mid,current[1],boss,boxes))
    return groups


def by_gap(rows,seconds):
    groups=[]
    for e in sorted(rows,key=lambda x:(x.ts,x.seq)):
        if not groups or e.ts-groups[-1][-1].ts>seconds:groups.append([])
        groups[-1].append(e)
    return groups


def raid_sessions(events,fights, *, auction_maps=True):
    """A foreign map overrides coincident seasonal items. Chests cover roles without JCL."""
    if auction_maps:
        fights = with_auction_maps(events, fights)
    starts=[f[0] for f in fights]
    parts=by_gap([e for e in events if e.kind not in ('pickup','clear')],1800)
    groups=defaultdict(list)
    for part in parts:
        chests=[e for e in part if e.kind=='chest']
        for e in part:
            i=bisect_right(starts,e.ts)-1
            if i>=0 and e.ts-fights[i][1]<=2100:
                mid,session=fights[i][2:4]
                if mid not in MAPS:continue
            else:
                candidates={CHESTS[x.name] for x in chests if abs(x.ts-e.ts)<=4200}
                if (auction_maps and not candidates and i+1 < len(fights)
                        and 0 <= fights[i+1][0]-e.ts <= 120 and e.kind in ('open','assign')
                        and catalog()[e.name]['kind'] in REGULAR and sources(e.name, fights[i+1][2])):
                    # A separately offered regular item can immediately precede the first full display.
                    groups[fights[i+1][2:4]].append(e)
                    continue
                if len(candidates)!=1:continue
                mid=candidates.pop();session=part[0].ts
                nearby={f[3] for f in fights if f[2]==mid and f[0]-120<=e.ts<=f[1]+2100}
                if len(nearby)==1:session=nearby.pop()
            groups[mid,session].append(e)
    # Rejoin a late payout to the last raid in this character's history. A new
    # map (even an unsupported one) or a new run takes precedence immediately.
    anchors = [(f[0], (f[2], f[3])) for f in fights]
    located = set()
    for key, rows in groups.items():
        located.update(rows)
        anchors.extend((e.ts, key) for e in rows)
    anchors.sort(key=lambda pair: pair[0])
    times = [t for t, _ in anchors]
    for e in events:
        if e in located or e.kind not in ('open', 'assign', 'clear'):
            continue
        i = bisect_right(times, e.ts) - 1
        if i >= 0:
            key = anchors[i][1]
            if key[0] in MAPS and sources(e.name, key[0]):
                groups[key].append(e)
    for rows in groups.values():
        rows.sort(key=lambda e: (e.ts, e.seq))
    return groups


def display_blocks(opens):
    """Split same-host broadcasts on link allocation, including one-second rollovers."""
    hosts=defaultdict(list)
    for e in opens:hosts[e.person].append(e)
    result=[]
    for rows in hosts.values():
        for wave in by_gap(rows,1):
            # A single compatible wave may span disjoint handle numbers if other links were allocated.
            by_handle=sorted(wave,key=lambda e:e.handle)
            pieces=[]
            for e in by_handle:
                if not pieces or not e.handle or e.handle-pieces[-1][-1].handle>2:
                    pieces.append([])
                pieces[-1].append(e)
            result.append((wave,pieces))
    return result


def with_auction_maps(events, fights):
    """Add map evidence from a host displaying distinct regular drops of one difficulty."""
    starts = [f[0] for f in fights]
    boundaries = sorted([(f[0], f[2]) for f in fights] +
                        [(e.ts, CHESTS[e.name]) for e in events if e.kind == 'chest'])
    boundary_times = [ts for ts, _ in boundaries]
    markers = []
    displays = []
    parts = by_gap([e for e in events if e.kind not in ('clear', 'pickup')], 1800)
    for part in parts:
        chest_maps = {CHESTS[e.name] for e in part if e.kind == 'chest'}
        opens = [e for e in part if e.kind == 'open' and catalog()[e.name]['kind'] in REGULAR]
        for wave, _ in display_blocks(opens):
            displays.append((wave[0].ts, part[0].ts, chest_maps, wave))
    last_time = last_map = last_session = None
    last_chest_part = None
    seen_bosses = set()
    first_boss_items = None
    for ts, part_start, chest_maps, wave in sorted(displays, key=lambda row: row[0]):
        names = {e.name for e in wave}
        if len(names) < 2:
            continue
        maps = set.intersection(*(set(catalog()[name]['sources']) for name in names))
        if len(maps) != 1:
            continue
        mid = int(maps.pop())
        boss = identify(wave, mid)
        if chest_maps and mid not in chest_maps and not boss:
            continue
        first_items = Counter(e.name for e in wave) if boss == 1 else None
        i = bisect_right(starts, ts) - 1
        if i >= 0 and ts <= fights[i][1] + 2100:
            if fights[i][2] != mid:
                continue
            session = fights[i][3]
        else:
            # Match the 90-minute break used for recorded fights. Boss five
            # followed by a fresh first boss also separates adjacent runs. A
            # reoffer of the same first-boss lots at payout is still one run.
            restarted = boss == 1 and 5 in seen_bosses and (
                first_boss_items is None or bool(first_items - first_boss_items))
            same_run = last_map == mid and ts - last_time <= 5400 and not restarted
            if boss and mid in chest_maps and last_chest_part not in (None, part_start) and boss in seen_bosses:
                same_run = False
            if same_run:
                crossed = boundaries[bisect_right(boundary_times, last_time):bisect_right(boundary_times, ts)]
                same_run = all(other_map == mid for _, other_map in crossed)
            session = last_session if same_run else ts
        if (mid, session) != (last_map, last_session):
            seen_bosses.clear()
            last_chest_part = None
            first_boss_items = None
        if mid in chest_maps:
            last_chest_part = part_start
        if boss:
            seen_bosses.add(boss)
        if boss == 1 and first_boss_items is None:
            first_boss_items = first_items
        markers.append((ts, wave[-1].ts, mid, session, 0, ()))
        last_time, last_map, last_session = ts, mid, session
    # Prefer the real JCL when the two timestamps coincide.
    return sorted(markers + list(fights), key=lambda f: f[0])


def identify(rows,mid):
    candidates=set(range(1,6));counts=Counter()
    for e in rows:
        candidates.intersection_update(sources(e.name,mid))
        counts[e.name]+=1
    if len(candidates)!=1 or len(counts)<2:return None
    boss=candidates.pop()
    fixed=regular_counts(counts);standard=expected(mid,boss)
    if fixed['装备']<1 or any(fixed[k]>standard[k] for k in REGULAR):return None
    return boss


def first_displays(rows,mid):
    selected={}
    for wave,pieces in sorted(display_blocks(rows),key=lambda x:min(e.ts for e in x[0])):
        options=[wave] if identify(wave,mid) else pieces
        for block in options:
            boss=identify(block,mid)
            if boss and boss not in selected:
                selected[boss]=sorted(block,key=lambda e:(e.ts,e.seq))
    return selected


def distribution_evidence(events):
    """Independent observations of the same loot: use the largest supported count."""
    assigned = defaultdict(Counter)
    cleared = defaultdict(lambda: defaultdict(Counter))
    hosts = defaultdict(list)
    for e in events:
        if e.kind == 'assign':
            assigned[e.name][e.ts] += e.qty
        elif e.kind == 'clear':
            cleared[e.name][e.person[0]][e.ts] += e.qty
        elif e.kind == 'open':
            hosts[e.person].append(e)

    # The same host can reopen a lot repeatedly. Only copies offered together
    # prove multiplicity without a corresponding distribution.
    waves = defaultdict(list)
    for rows in hosts.values():
        for wave in by_gap(rows, 1):
            times = defaultdict(Counter)
            for e in wave:
                times[e.name][e.ts] += 1
            for name, stamps in times.items():
                waves[name].append(stamps)

    evidence = {}
    for name in assigned.keys() | cleared.keys() | waves.keys():
        observations = [assigned[name], *waves[name], *cleared[name].values()]
        evidence[name] = max(observations, key=lambda stamps: sum(stamps.values())).copy()
    return evidence


def unmatched_times(stamps, observed):
    """Match existing copies to the closest evidence before allocating a surplus."""
    remaining = stamps.copy()
    for opened, quantity in observed:
        for ts in sorted(remaining, key=lambda t: (abs(t - opened), t)):
            taken = min(quantity, remaining[ts])
            quantity -= taken
            remaining[ts] -= taken
            if remaining[ts] == 0:
                del remaining[ts]
            if quantity == 0:
                break
    return remaining


def clearance_sources(events, packs, mid):
    """Use known companions in a single host's settlement batch to identify its boss."""
    locations = defaultdict(set)
    for boss, pack in packs.items():
        for e in pack:
            locations[e.name].add(boss)
    parties = defaultdict(list)
    for e in events:
        if e.kind == 'clear':
            parties[e.person].append(e)
    stamps = defaultdict(lambda: defaultdict(list))
    for (host, _), rows in parties.items():
        for wave in by_gap(rows, 1):
            if wave[-1].ts - wave[0].ts > 2:
                continue
            peers = {e.name for e in wave if len(locations[e.name]) == 1}
            if len(peers) < 2 or not any(catalog()[n]['kind'] in REGULAR[:2] for n in peers):
                continue
            bosses = set.union(*(locations[n] for n in peers))
            if len(bosses) == 1:
                boss = bosses.pop()
                for e in wave:
                    if e.name not in peers and boss in sources(e.name, mid) and catalog()[e.name]['kind'] == '材料':
                        stamps[boss, e.name][host].append(e.ts)
    return {key: max(hosts.values(), key=len) for key, hosts in stamps.items()}


def _legacy_session(events, mid, fights=()):
    opens = [e for e in events if e.kind == 'open']
    packs = first_displays(opens, mid)
    counted = defaultdict(Counter, {b: Counter(e.name for e in p) for b, p in packs.items()})
    anchors = {b: p[0].ts for b, p in packs.items()}
    # A single-source regular item can identify a boss even if there was no
    # opening broadcast. Prefer the original display time whenever one exists.
    for e in events:
        if e.kind in ('open', 'assign', 'clear') and catalog()[e.name]['kind'] in REGULAR:
            candidates = sources(e.name, mid)
            if len(candidates) == 1:
                anchors.setdefault(candidates[0], e.ts)
    for f in fights:
        if f[4] and f[5]:
            anchors.setdefault(f[4], min(t for t, _ in f[5]))

    evidence = distribution_evidence(events)
    surplus = {}
    for name, stamps in evidence.items():
        observed = sorted((anchors[b], obs[name]) for b, obs in counted.items() if obs[name])
        surplus[name] = unmatched_times(stamps, observed)

    slots = {b: Counter(expected(mid, b)) - regular_counts(counted[b]) for b in anchors}
    # Fill constrained slots first. Later opens can supply an unseen item;
    # seeing one item reopened cannot supply a second copy.
    def regular_priority(name):
        possible = [anchors[b] for b in sources(name, mid) if b in anchors]
        distance = min((abs(ts - t) for ts in surplus[name] for t in possible), default=float('inf'))
        return len(sources(name, mid)), catalog()[name]['ranged'], distance, name
    regular = sorted((n for n in surplus if catalog()[n]['kind'] in REGULAR), key=regular_priority)
    for name in regular:
        kind = catalog()[name]['kind']
        for ts, qty in sorted(surplus[name].items()):
            possible = sorted((b for b in sources(name, mid) if b in slots and slots[b][kind]),
                              key=lambda b: (abs(anchors[b] - ts), b))
            for b in possible:
                take = min(qty, slots[b][kind])
                counted[b][name] += take
                slots[b][kind] -= take
                qty -= take
                if not qty:
                    break
            surplus[name][ts] = qty

    complete = {b for b in slots if not any(slots[b].values())}
    extras = defaultdict(Counter)
    inferred = defaultdict(Counter)
    loose = Counter()
    resolved = defaultdict(list)
    for (b, name), times in clearance_sources(events, packs, mid).items():
        quantity = min(20, len(times))
        additional = quantity - counted[b][name]
        if b in complete and additional > 0:
            inferred[b][name] = quantity
            resolved[name].extend((t, 1) for t in times[:additional])
    for name, identified in resolved.items():
        surplus[name] = unmatched_times(surplus[name], identified)

    # A separate offer shortly after one boss's display can locate an already
    # supported copy even when the actual payout is delayed until the last boss.
    # It is a timing hint only: reoffers cannot increase the observed quantity.
    offers = defaultdict(dict)
    for e in opens:
        nearby = [b for b in sources(e.name, mid) if b in complete and -5 <= e.ts - anchors[b] <= 90]
        if len(nearby) == 1:
            b = nearby[0]
            if not counted[b][e.name] and not inferred[b][e.name]:
                offers[e.name].setdefault(b, e.ts)
    for name, by_boss in offers.items():
        remaining = surplus[name]
        hints = sorted(by_boss.values())[:sum(remaining.values())]
        if hints:
            surplus[name] = unmatched_times(remaining, [(t, 1) for t in hints]) + Counter(hints)
    for name, stamps in surplus.items():
        candidates = [b for b in sources(name, mid) if b in complete]
        unique_extra = catalog()[name]['kind'] == '额外掉落' and len(sources(name, mid)) == 1
        for ts, qty in sorted(stamps.items()):
            # In 25-player Luoyang each boss drops one iron. Spread actually
            # observed copies across empty bosses before considering repeats.
            while qty:
                possible = [b for b in candidates if max(counted[b][name], extras[b][name], inferred[b][name]) < 20]
                if not possible:
                    loose[name] += qty
                    break
                def rank(b):
                    filled = name == '泽天陨铁' and mid in (835, 836) and bool(counted[b][name] or inferred[b][name])
                    return filled, abs(anchors[b] - ts), b
                boss = min(possible, key=rank)
                if unique_extra:
                    target = counted[boss] if name in counted[boss] else extras[boss]
                    target[name] += 1
                else:
                    # inferred includes the confirmed copies if another one of
                    # the same name is assigned here. Consumers take the maximum.
                    inferred[boss][name] = max(inferred[boss][name], counted[boss][name]) + 1
                qty -= 1

    used = {e for p in packs.values() for e in p}
    stage = [t for f in fights for t, template in f[5] if template in STAGE_CHESTS]
    ranged = []
    for e in opens:
        if e not in used and catalog()[e.name]['ranged'] and not any(
                x.name == e.name and x.person == e.person and x.ts <= e.ts for x in used):
            distance = e.ts - min(stage, key=lambda t: abs(t - e.ts)) if stage else None
            ranged.append((e.name, distance))
    battles = []
    for b in sorted(complete):
        ts = anchors[b]
        battles.append(dict(map=mid, boss=b, opened=ts, battle=battle_id(mid,b,ts,counted[b]),
                            items=dict(counted[b]), bonus=dict(extras[b]), inferred=dict(inferred[b])))
    incomplete = [BOSSES[b-1] for b in sorted(set(anchors) - complete) if counted[b]]
    return battles, incomplete, loose, ranged


def analyse_session(events, mid, fights=(), *, distribution=None):
    """Keep legacy displays authoritative and use their old identities for upgrades."""
    legacy = _legacy_session(events, mid, fights)
    assignments = [e for e in events if e.kind == 'assign']
    if (not assignments or any(e.kind in ('open', 'clear') for e in events)
            or min((f[0] for f in fights), default=min(e.ts for e in events)) < LUOYANG_FIRST_NERF):
        return legacy
    old_records = legacy[0]
    has_stage = any(template in STAGE_CHESTS for f in fights for _, template in f[5])
    records, missing, loose, detail = reconcile(assignments, mid, old_records, has_stage)
    if distribution is not None:
        distribution.update(detail)
    # Attach a single verified v3 identity when attribution changes the core.
    # No private player, link or chat data is included in the alias.
    old_by_boss = {r['boss']: r for r in old_records}
    for rec in records:
        old = old_by_boss.get(rec['boss'])
        if (old and old['battle'] != rec['battle'] and can_replace_previous(
                rec['opened'], rec['items'], old['opened'], old['items'], mid=mid, boss=rec['boss'])):
            rec['previous'] = dict(battle=old['battle'], opened=old['opened'],
                                   items={n:q for n,q in old['items'].items() if catalog()[n]['kind'] in REGULAR})
    return records, missing, loose, []


def previous_battles(events, fights, groups):
    """Locate a revision-2 anchor in the corrected run using the very same chat events."""
    owners = {event: key for key, rows in groups.items() for event in rows}
    previous = defaultdict(list)
    for (mid, session), rows in raid_sessions(events, fights, auction_maps=False).items():
        if rows == groups.get(owners.get(rows[0])):
            continue
        relocated = defaultdict(set)
        for event in rows:
            key = owners.get(event)
            if key and key[0] == mid and event.kind in ('open', 'clear', 'assign'):
                for boss in sources(event.name, mid):
                    relocated[event.ts, boss].add(key)
        old_fights = [f for f in fights if (f[2], f[3]) == (mid, session)]
        records, _, _, _ = _legacy_session(rows, mid, old_fights)
        for record in records:
            keys = relocated[record['opened'], record['boss']]
            if len(keys) == 1:
                previous[keys.pop(), record['boss']].append(record)
    return previous


def scan(root,checkpoint=0,*,until=None,progress=lambda text:None):
    root=Path(root)
    paths=sorted(root.glob('*/userdata/chat_log/chatlog*.db'))
    if not paths:raise ValueError('未找到茗伊聊天库，请检查游戏路径和聊天记录设置。')
    now=int(time.time()) if until is None else until
    start=max(SEASON_START,checkpoint);watermark=now
    accounts=defaultdict(list)
    for path in paths:accounts[path.parents[2]].append(path)
    for directory in root.glob('*/userdata/combat_logs'):
        accounts.setdefault(directory.parents[1],[])
    result={};incomplete=[];unassigned=Counter();local_sessions=[];combat_only=[]
    for idx,(account,shards) in enumerate(accounts.items(),1):
        progress(f'正在检查角色目录 {idx} / {len(accounts)}')
        events=read_chat(shards,start,now)
        # A new settlement can refer to a raid even before yesterday's scan.
        # Only active characters need their earlier raid context reconstructed.
        context_start = start
        if start > SEASON_START and any(e.kind != 'pickup' for e in events):
            context_start = SEASON_START
            events = read_chat(shards,context_start,start-1) + events
        fights=encounters(account/'userdata/combat_logs',account.name.split('@')[0],context_start,now)
        groups=raid_sessions(events,fights)
        previous=previous_battles(events,fights,groups)
        sessions=sorted(groups.items(),key=lambda entry:entry[1][0].ts)
        with_auctions={key for key,rows in sessions if any(e.kind in ('open','assign','clear') for e in rows)}
        silent=defaultdict(set)
        for first,end,mid,session,boss,_ in fights:
            if mid in MAPS and boss and max(SEASON_START,checkpoint)<=end<=now-600 and (mid,session) not in with_auctions:
                silent[mid,session].add(boss)
        for (mid,first),bosses in silent.items():
            combat_only.append({'map':mid,'start':first,'bosses':sorted(bosses)})
        for (mid,session),rows in sessions:
            last=rows[-1].ts
            if last<checkpoint:continue
            if last>now-600:
                watermark=min(watermark,rows[0].ts-1)
                continue
            nearby_fights=[f for f in fights if f[2]==mid and f[3]==session]
            distribution = {}
            records,missing,loose,ranged=analyse_session(rows,mid,nearby_fights,distribution=distribution)
            incomplete.extend(missing);unassigned.update(loose)
            if records or missing or loose:
                detail={'map':mid,'start':rows[0].ts,'records':records,
                        'incomplete':missing,'unassigned':dict(loose),'ranged':ranged}
                if distribution:
                    detail['distribution']=distribution
                local_sessions.append(detail)
            for rec in records:
                predecessors = [r for r in previous[(mid, session), rec['boss']] if
                                can_replace_previous(rec['opened'], rec['items'], r['opened'], r['items'])]
                if 'previous' not in rec and len(predecessors) == 1 and predecessors[0]['battle'] != rec['battle']:
                    old = predecessors[0]
                    rec['previous'] = dict(battle=old['battle'], opened=old['opened'],
                                           items={n:q for n,q in old['items'].items() if catalog()[n]['kind'] in REGULAR})
                saved=result.get(rec['battle'])
                if saved is None:
                    result[rec['battle']]=dict(rec)
                else:
                    if 'previous' in rec:
                        saved.setdefault('previous', rec['previous'])
                    for field in ('items','bonus','inferred'):
                        saved[field]=dict(Counter(saved[field]) | Counter(rec[field]))
                    for name in saved['items'].keys() & saved['bonus'].keys():
                        saved['items'][name]=max(saved['items'][name],saved['bonus'].pop(name))
                    for name, limit in (*saved['items'].items(), *saved['bonus'].items()):
                        if saved['inferred'].get(name, 0) <= limit:
                            saved['inferred'].pop(name, None)
    return {'battles':sorted(result.values(),key=lambda r:(r['opened'],r['boss'])),
            'checkpoint':max(checkpoint,watermark),'incomplete':incomplete,'unassigned':dict(unassigned),
            'sessions':local_sessions,'combat_only':combat_only}
