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

from data.LootCatalog import BOSSES, MAPS, REGULAR, SEASON_START, battle_id, catalog, expected, regular_counts, sources
from data.RecorderProfiles import _file_time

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
QUERY="""SELECT time,hash,type,talker,text,msg,rowid FROM ChatLog WHERE time BETWEEN ? AND ?
 AND ((type IN ('MSG_TEAM','MSG_ROOM') AND (instr(text,'开始拍卖')>0 OR instr(text,'以[0金]记录给了')>0))
 OR (type='MSG_ITEM' AND (instr(text,'分配给')>0 OR instr(text,'获得：')>0))) ORDER BY time,rowid"""


@dataclass(frozen=True)
class Event:
    ts:int
    kind:str
    name:str
    person:str
    seq:int
    handle:int=0
    qty:int=1


def read_chat(paths,lo,hi):
    seen=set()
    result=[]
    for path in paths:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=4)) as con:
            for ts,key,channel,who,plain,rich,seq in con.execute(QUERY,(lo,hi)):
                key=(ts,key) if key not in ('',None) else (ts,channel,who,plain,rich,seq)
                if key in seen:continue
                seen.add(key)
                text=plain.strip()
                if channel!='MSG_ITEM':
                    m=AUCTION.fullmatch(text)
                    if m and m[1]==who and m[2] in catalog():
                        handle=re.search(r'\buserdata=(\d+)',next((block for block in re.findall(r'<text>(.*?)</text>',rich or '',re.S)
                                         if 'name="itemlink"' in block and f'text="[{m[2]}]"' in block),''))
                        result.append(Event(ts,'open',m[2],who,seq,int(handle[1]) if handle else 0))
                    elif (free:=FREE.fullmatch(text)) and free[1]==who and free[2] in catalog():
                        result.append(Event(ts,'clear',free[2],(who,free[3]),seq))
                elif m:=ASSIGN.fullmatch(text):
                    if m[1] in catalog():
                        result.append(Event(ts,'assign',m[1],m[3],seq,qty=int(m[2] or 1)))
                elif m:=OBTAIN.fullmatch(text):
                    if m[2] in CHESTS or m[2] in catalog():
                        result.append(Event(ts,'chest' if m[2] in CHESTS else 'pickup',m[2],m[1],seq,qty=int(m[3] or 1)))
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


def raid_sessions(events,fights):
    """A foreign map overrides coincident seasonal items. Chests cover roles without JCL."""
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
                if len(candidates)!=1:continue
                mid=candidates.pop();session=part[0].ts
                nearby={f[3] for f in fights if f[2]==mid and f[0]-120<=e.ts<=f[1]+2100}
                if len(nearby)==1:session=nearby.pop()
            groups[mid,session].append(e)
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


def analyse_session(events,mid,pickups,clearances=(),fights=()):
    opens=[e for e in events if e.kind=='open']
    packs=first_displays(opens,mid)
    counted={b:Counter(e.name for e in p) for b,p in packs.items()}
    assigned=Counter()
    for e in events:
        if e.kind=='assign' and any((t,e.name,e.person) in pickups for t in range(e.ts-2,e.ts+3)):
            assigned[e.name]+=e.qty
    used={e for p in packs.values() for e in p}
    other=[e for e in opens if e not in used]
    # Top up a missing regular slot only with an actual distribution and pickup,
    # and a unique source. Auctions outside the first display may be reoffers.
    supported=assigned-sum(counted.values(),Counter())-Counter(e.name for e in other)
    supplements=defaultdict(Counter)
    for n,q in supported.items():
        bs=sources(n,mid);kind=catalog()[n]['kind']
        if len(bs)==1 and bs[0] in packs and kind in REGULAR:
            supplements[bs[0],kind][n]=q
    for (b,kind),extra in supplements.items():
        gap=expected(mid,b)[kind]-regular_counts(counted[b])[kind]
        if sum(extra.values())<=gap:counted[b].update(extra)
    extras=defaultdict(Counter); estimates=defaultdict(Counter); outstanding=Counter()
    # Nearby assignment and pickup after a recorded encounter can identify materials
    # that were never auctioned. They remain observations of uncertain origin.
    for name, surplus in supported.items():
        if not name.startswith(('河清砂·','镇渊石·')) and not name.endswith('陨铁'):
            continue
        possible=[]
        for boss,pack in packs.items():
            opened=pack[0].ts
            if boss not in sources(name,mid) or name in counted[boss]:
                continue
            # The client may write the closing JCL marker a few seconds after chat opens the auction.
            if not any(f[4]==boss and (-5<=opened-f[1]<=75 or any(0<=opened-t<=75 for t,_ in f[5]))
                       for f in fights):
                continue
            nearby=[e for e in events if e.kind=='assign' and e.name==name and 0<=e.ts-opened<=30]
            if len(nearby)!=1:
                continue
            event=nearby[0]
            competing=any(b!=boss and abs(other_pack[0].ts-event.ts)<=90 for b,other_pack in packs.items())
            if not competing and any((t,name,event.person) in pickups for t in range(event.ts-2,event.ts+3)):
                possible.append(boss)
        if len(possible)<=surplus:
            for boss in possible:
                estimates[boss][name]=1
    # A separately offered ranged weapon is associated with the instance only.
    # The boss catalogue for those weapons frequently differs from the chest actually seen.
    local_names=sum(counted.values(),Counter())
    stage_stamps=[t for f in fights for t,template in f[5] if template in STAGE_CHESTS]
    ranged=[]
    for wave in by_gap(other,1):
        for e in wave:
            opts=sources(e.name,mid);kind=catalog()[e.name]['kind']
            if catalog()[e.name]['ranged']:
                offered_before=sum(x.name==e.name and x.ts<=e.ts and x.person==e.person for x in used)
                if not offered_before or assigned[e.name]>local_names[e.name]:
                    distance=e.ts-min(stage_stamps,key=lambda t:abs(t-e.ts)) if stage_stamps else None
                    ranged.append((e.name,distance))
            if kind=='额外掉落' and len(opts)==1 and opts[0] in packs and e.name not in local_names:
                extras[opts[0]][e.name]=max(1,min(assigned[e.name],sum(x.name==e.name for x in other)))
            elif e.name=='地脉玄元':
                near=[b for b,p in packs.items() if b in opts and abs(p[0].ts-e.ts)<=90]
                if len(near)==1:estimates[near[0]][e.name]+=1
                else:outstanding[e.name]+=1
            elif e.name not in local_names or (catalog()[e.name]['ranged'] and assigned[e.name]>local_names[e.name]) or (
                    mid==828 and kind=='大附魔' and 5 in packs and abs(e.ts-packs[5][0].ts)<=180):
                outstanding[e.name]+=1
    locations=defaultdict(set)
    for boss,p in packs.items():
        for e in p:locations[e.name].add(boss)
    by_party=defaultdict(list)
    for e in clearances:
        by_party[e.person].append(e)
    for group in by_party.values():
        for wave in by_gap(group,1):
            if wave[-1].ts-wave[0].ts>2:continue
            peers={e.name:next(iter(locations[e.name])) for e in wave if len(locations[e.name])==1}
            if len(peers)<2 or len(set(peers.values()))!=1 or not any(catalog()[n]['kind'] in REGULAR[:2] for n in peers):continue
            boss=next(iter(peers.values()))
            for e in wave:
                if e.name not in peers and e.name not in counted[boss] and boss in sources(e.name,mid) and catalog()[e.name]['kind']=='材料':
                    estimates[boss][e.name]=max(1,estimates[boss][e.name])
    # Extra quantities of common materials distributed in bulk can be real without a provable boss.
    known=local_names+sum(extras.values(),Counter())+outstanding
    outstanding.update(assigned-known)
    battles=[]; incomplete=[]
    for b,p in sorted(packs.items()):
        obs=counted[b]
        if regular_counts(obs)!=Counter(expected(mid,b)):
            incomplete.append(BOSSES[b-1]);continue
        ts=p[0].ts
        battles.append(dict(map=mid,boss=b,opened=ts,battle=battle_id(mid,b,ts,obs),items=dict(obs),
                            bonus=dict(extras[b]),inferred=dict(estimates[b])))
    return battles,incomplete,outstanding,ranged


def scan(root,checkpoint=0,*,until=None,progress=lambda text:None):
    root=Path(root)
    paths=sorted(root.glob('*/userdata/chat_log/chatlog*.db'))
    if not paths:raise ValueError('未找到茗伊聊天库，请检查游戏路径和聊天记录设置。')
    now=int(time.time()) if until is None else until
    # Read surrounding context for a raid crossing the previous scan. Advance only past settled sessions.
    start=max(SEASON_START,checkpoint-12*3600);watermark=now
    accounts=defaultdict(list)
    for path in paths:accounts[path.parents[2]].append(path)
    for directory in root.glob('*/userdata/combat_logs'):
        accounts.setdefault(directory.parents[1],[])
    result={};incomplete=[];unassigned=Counter();local_sessions=[];combat_only=[]
    for idx,(account,shards) in enumerate(accounts.items(),1):
        progress(f'正在检查角色目录 {idx} / {len(accounts)}')
        events=read_chat(shards,start,now)
        fights=encounters(account/'userdata/combat_logs',account.name.split('@')[0],start,now)
        picks={(e.ts,e.name,e.person) for e in events if e.kind=='pickup'}
        sessions=sorted(raid_sessions(events,fights).items(),key=lambda entry:entry[1][0].ts)
        with_auctions={key for key,rows in sessions if any(e.kind=='open' for e in rows)}
        silent=defaultdict(set)
        for first,end,mid,session,boss,_ in fights:
            if mid in MAPS and boss and max(SEASON_START,checkpoint)<=end<=now-600 and (mid,session) not in with_auctions:
                silent[mid,session].add(boss)
        for (mid,first),bosses in silent.items():
            combat_only.append({'map':mid,'start':first,'bosses':sorted(bosses)})
        for index,((mid,session),rows) in enumerate(sessions):
            end=rows[-1].ts+1800
            if index+1<len(sessions):end=min(end,sessions[index+1][1][0].ts-1)
            next_map=next((f[0] for f in fights if f[0]>rows[-1].ts and f[2]!=mid),None)
            if next_map:end=min(end,next_map-1)
            hosts={e.person for e in rows if e.kind=='open'}
            clear=[e for e in events if e.kind=='clear' and rows[0].ts<=e.ts<=end
                   and (e.ts<=rows[-1].ts or e.person[0] in hosts)]
            last=max(rows[-1].ts,clear[-1].ts if clear else 0)
            if last<checkpoint:continue
            if last>now-600:
                watermark=min(watermark,rows[0].ts-1)
                continue
            nearby_fights=[f for f in fights if f[2]==mid and f[3]==session]
            records,missing,loose,ranged=analyse_session(rows,mid,picks,clear,nearby_fights)
            incomplete.extend(missing);unassigned.update(loose)
            if records or missing or loose:
                local_sessions.append({'map':mid,'start':rows[0].ts,'records':records,
                                       'incomplete':missing,'unassigned':dict(loose),'ranged':ranged})
            for rec in records:
                previous=result.get(rec['battle'])
                if previous is None:
                    result[rec['battle']]=dict(rec)
                else:
                    for field in ('items','bonus','inferred'):
                        previous[field]=dict(Counter(previous[field]) | Counter(rec[field]))
                    for name in previous['items'].keys() & previous['bonus'].keys():
                        previous['items'][name]=max(previous['items'][name],previous['bonus'].pop(name))
                    for name in previous['items'].keys() | previous['bonus'].keys():
                        previous['inferred'].pop(name,None)
    return {'battles':sorted(result.values(),key=lambda r:(r['opened'],r['boss'])),
            'checkpoint':max(checkpoint,watermark),'incomplete':incomplete,'unassigned':dict(unassigned),
            'sessions':local_sessions,'combat_only':combat_only}
