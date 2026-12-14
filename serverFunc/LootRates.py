"""Contribution-gated loot statistics. Store only public item counts and encounter identifiers."""
from contextlib import closing, contextmanager
from collections import Counter
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple
import json
import re
import secrets
import sqlite3
import time

from flask import Blueprint, abort, current_app, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, Forbidden, Unauthorized

from data.LootCatalog import BOSSES, LOOT_REVISION, MAPS, SEASON_START, battle_id, catalog, expected, fingerprint, regular_counts, sources, validated_previous

api=Blueprint('loot_rates',__name__,url_prefix='/loot')
WEEK=7*86400
RESOURCES = Path(__file__).resolve().parent / 'resources'
SCHEMA="""
CREATE TABLE IF NOT EXISTS encounter(
 id TEXT PRIMARY KEY, map INTEGER NOT NULL, boss INTEGER NOT NULL, opened INTEGER NOT NULL, core TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 1);
CREATE INDEX IF NOT EXISTS encounter_match ON encounter(map,boss,core,opened);
CREATE TABLE IF NOT EXISTS encounter_alias(
 map INTEGER NOT NULL, boss INTEGER NOT NULL, core TEXT NOT NULL, opened INTEGER NOT NULL, encounter TEXT NOT NULL,
 PRIMARY KEY(map,boss,core,opened));
CREATE INDEX IF NOT EXISTS encounter_alias_target ON encounter_alias(encounter);
CREATE TABLE IF NOT EXISTS drop_item(
 encounter TEXT NOT NULL, name TEXT NOT NULL, quantity INTEGER NOT NULL, inferred INTEGER NOT NULL,
 PRIMARY KEY(encounter,name,inferred));
CREATE TABLE IF NOT EXISTS credit(user TEXT NOT NULL, encounter TEXT NOT NULL, PRIMARY KEY(user,encounter));
CREATE TABLE IF NOT EXISTS access(user TEXT PRIMARY KEY, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ticket(id TEXT PRIMARY KEY,user TEXT NOT NULL,expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS login(id TEXT PRIMARY KEY,user TEXT NOT NULL,expires INTEGER NOT NULL);
"""


@contextmanager
def database():
    path=Path(current_app.config.get('LOOT_DATABASE') or Path(current_app.instance_path)/'loot-rates.sqlite3')
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=20)) as db:
        db.executescript(SCHEMA)
        with db:yield db


def now():
    return int(time.time())


def digest(token):
    return sha256(token.encode('ascii')).hexdigest()


def credential():
    auth=request.headers.get('Authorization','')
    if not re.fullmatch(r'Bearer [0-9a-f]{64}',auth):raise Unauthorized('缺少掉率专用用户标识')
    return digest(auth[7:])


def require_access(db,user):
    row=db.execute('SELECT expires FROM access WHERE user=?',(user,)).fetchone()
    if not row or row[0]<=now():raise Forbidden('请先上传有效掉落记录。每次有效贡献可查看统计七天。')
    return row[0]


def body(limit):
    if not request.is_json or request.content_length is None or request.content_length>limit:raise BadRequest('请求长度或格式错误')
    value=request.get_json()
    if type(value) is not dict:raise BadRequest('需要 JSON 对象')
    return value


def validate(row,stamp,revision):
    required = {'map','boss','opened','battle','items','bonus','inferred'}
    if not isinstance(row,dict) or (set(row) != required and not (revision >= 3 and set(row) == required | {'previous'})):
        raise BadRequest('战斗字段有误')
    mid,boss,ts=(row[k] for k in ('map','boss','opened'))
    if any(type(v) is not int for v in (mid,boss,ts)) or mid not in MAPS or not 1<=boss<=len(BOSSES) or not SEASON_START<=ts<=stamp+120:
        raise BadRequest('副本、首领或时间无效')
    for key in ('items','bonus','inferred'):
        items=row[key]
        if not isinstance(items,dict) or len(items)>50:raise BadRequest('物品列表无效')
        for name,qty in items.items():
            if type(qty) is not int or not 1<=qty<=20 or boss not in sources(name,mid):raise BadRequest('物品或数量不在该首领范围内')
            kind=catalog()[name]['kind']
            if key=='bonus' and kind!='额外掉落' or (revision==1 and key=='inferred' and kind not in ('材料','额外掉落')):
                raise BadRequest('物品分类无效')
    if set(row['items']) & set(row['bonus']) or regular_counts(row['items'])!=Counter(expected(mid,boss)):
        raise BadRequest('常规掉落不完整或重复')
    if row['battle']!=battle_id(mid,boss,ts,row['items']):raise BadRequest('战斗标识不一致')
    if 'previous' in row:
        try:
            previous = validated_previous(mid, boss, ts, row['items'], row['previous'], revision=revision)
        except ValueError as exc:
            raise BadRequest(str(exc)) from exc
        if previous['opened'] > stamp + 120:
            raise BadRequest('旧战斗时间无效')


class Encounter(NamedTuple):
    id: str
    revision: int
    core: str
    opened: int

    def matches(self, core, opened):
        return self.core == core and abs(self.opened - opened) <= 15


def match_encounter(db, mid, boss, core, opened):
    args = (mid, boss, core, opened - 15, opened + 15, opened)
    row = db.execute('''SELECT id,revision,core,opened FROM encounter
                        WHERE map=? AND boss=? AND core=? AND opened BETWEEN ? AND ?
                        ORDER BY abs(opened-?),id LIMIT 1''', args).fetchone()
    if not row:
        row = db.execute('''SELECT e.id,e.revision,e.core,e.opened FROM encounter_alias a
                            JOIN encounter e ON e.id=a.encounter
                            WHERE a.map=? AND a.boss=? AND a.core=? AND a.opened BETWEEN ? AND ?
                            ORDER BY abs(a.opened-?),e.id LIMIT 1''', args).fetchone()
    return Encounter(*row) if row else None


def remember_alias(db, mid, boss, core, opened, encounter):
    db.execute('INSERT OR IGNORE INTO encounter_alias(map,boss,core,opened,encounter) VALUES(?,?,?,?,?)',
               (mid, boss, core, opened, encounter))


def absorb_previous(db, mid, boss, old, current):
    """Both identities were already uploaded. Keep the corrected snapshot and all contributors."""
    db.execute('INSERT OR IGNORE INTO credit(user,encounter) SELECT user,? FROM credit WHERE encounter=?',
               (current.id, old.id))
    db.execute('DELETE FROM credit WHERE encounter=?', (old.id,))
    db.execute('UPDATE encounter_alias SET encounter=? WHERE encounter=?', (current.id, old.id))
    remember_alias(db, mid, boss, old.core, old.opened, current.id)
    db.execute('DELETE FROM drop_item WHERE encounter=?', (old.id,))
    db.execute('DELETE FROM encounter WHERE id=?', (old.id,))


def store_encounter(db, record, revision):
    mid, boss, opened = record['map'], record['boss'], record['opened']
    core = fingerprint(mid, boss, record['items'])
    found = match_encounter(db, mid, boss, core, opened)
    previous = record.get('previous')
    reanchored = False
    if previous:
        old_core = fingerprint(mid, boss, previous['items'])
        old = match_encounter(db, mid, boss, old_core, previous['opened'])
        if old and not found:
            found = old
            # Another observer may have used this revision with the old anchor.
            reanchored = old.matches(old_core, previous['opened'])
        elif old and found.id != old.id and old.revision <= revision and old.matches(old_core, previous['opened']):
            absorb_previous(db, mid, boss, old, found)
    encounter = found.id if found else record['battle']
    if not found:
        db.execute('INSERT INTO encounter(id,map,boss,opened,core,revision) VALUES(?,?,?,?,?,?)',
                   (encounter, mid, boss, opened, core, revision))
    elif revision > found.revision or (reanchored and revision == found.revision):
        if not found.matches(core, opened):
            remember_alias(db, mid, boss, found.core, found.opened, encounter)
            db.execute('UPDATE encounter SET opened=?,core=? WHERE id=?', (opened, core, encounter))
        db.execute('DELETE FROM drop_item WHERE encounter=?', (encounter,))
        db.execute('UPDATE encounter SET revision=? WHERE id=?', (revision, encounter))
    elif revision < found.revision or not found.matches(core, opened):
        # A replay under a superseded identity still acknowledges this contributor.
        if previous:
            # A late v3 link may be the only bridge from the v2 anchor to v4.
            # Keep the missing alias, never the outdated item counts.
            if old is None:
                remember_alias(db, mid, boss, old_core, previous['opened'], encounter)
            elif old.id == encounter and not found.matches(core, opened):
                remember_alias(db, mid, boss, core, opened, encounter)
        return encounter, False
    if previous:
        remember_alias(db, mid, boss, old_core, previous['opened'], encounter)
    for field in ('items','bonus','inferred'):
        db.executemany('INSERT INTO drop_item VALUES(?,?,?,?) ON CONFLICT(encounter,name,inferred) DO UPDATE SET quantity=max(quantity,excluded.quantity)',
                       ((encounter,n,q,int(field=='inferred')) for n,q in record[field].items()))
    return encounter, found is None


@api.after_request
def private_response(response):
    response.headers['Cache-Control']='private, no-store'
    response.headers['Referrer-Policy']='no-referrer'
    return response


@api.errorhandler(BadRequest)
@api.errorhandler(Unauthorized)
@api.errorhandler(Forbidden)
def api_error(exc):
    return jsonify(error=exc.description),exc.code


@api.route('/upload', methods=['POST'])
def upload():
    user=credential(); payload=body(2*1024*1024);rows=payload.get('battles')
    revision = payload.get('revision', 1)
    if type(revision) is not int or not 1 <= revision <= LOOT_REVISION:
        raise BadRequest('不支持的掉落解析版本')
    if set(payload)-{'battles','revision'} or not isinstance(rows,list) or not 1<=len(rows)<=256:
        raise BadRequest('每批需要 1 至 256 场记录')
    stamp=now()
    for record in rows:validate(record,stamp,revision)
    created=credited=0
    with database() as db:
        # The approximate timestamp lookup and the insert must be one serialized operation.
        db.execute('BEGIN IMMEDIATE')
        if 'revision' not in {col[1] for col in db.execute('PRAGMA table_info(encounter)')}:
            db.execute('ALTER TABLE encounter ADD COLUMN revision INTEGER NOT NULL DEFAULT 1')
        for record in rows:
            encounter, is_new = store_encounter(db, record, revision)
            created += is_new
            credited+=db.execute('INSERT OR IGNORE INTO credit VALUES(?,?)',(user,encounter)).rowcount
        if credited:
            db.execute('INSERT INTO access VALUES(?,?) ON CONFLICT(user) DO UPDATE SET expires=max(expires,excluded.expires)',(user,stamp+WEEK))
            db.execute('UPDATE login SET expires=max(expires,?) WHERE user=? AND expires>?',
                       (stamp+WEEK,user,stamp))
        access=db.execute('SELECT expires FROM access WHERE user=?',(user,)).fetchone()
    return jsonify(accepted=len(rows),newBattles=created,newContributions=credited,expires=access[0] if access else 0)


@api.route('/ticket', methods=['POST'])
def web_ticket():
    user=credential(); key=secrets.token_hex(32)
    with database() as db:
        require_access(db,user)
        db.execute('DELETE FROM ticket WHERE expires<=?',(now(),))
        db.execute('INSERT INTO ticket VALUES(?,?,?)',(digest(key),user,now()+90))
    return jsonify(ticket=key)


@api.route('/session', methods=['POST'])
def web_session():
    data=body(512);key=data.get('ticket')
    if not isinstance(key,str) or not re.fullmatch('[0-9a-f]{64}',key):raise Unauthorized('请从警长打开统计列表')
    with database() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT user FROM ticket WHERE id=? AND expires>?',(digest(key),now())).fetchone()
        if not row:raise Unauthorized('打开链接已过期，请从警长重新打开')
        expires=require_access(db,row[0]);session=secrets.token_hex(32)
        db.execute('DELETE FROM ticket WHERE id=?',(digest(key),))
        db.execute('DELETE FROM login WHERE expires<=?',(now(),))
        db.execute('INSERT INTO login VALUES(?,?,?)',(digest(session),row[0],expires))
    resp=jsonify(expires=expires)
    resp.set_cookie('loot_session',session,httponly=True,
                    secure=not current_app.config.get('LOOT_LOCAL_HTTP',False),samesite='Strict',path='/loot')
    return resp


def browser_user(db):
    key=request.cookies.get('loot_session','')
    if not re.fullmatch('[0-9a-f]{64}',key):raise Unauthorized('请从警长的掉率推算入口打开')
    row=db.execute('SELECT user FROM login WHERE id=? AND expires>?',(digest(key),now())).fetchone()
    if not row:raise Forbidden('查看期限已到，请从警长贡献新记录')
    return row[0]


@api.route('/')
def page():
    # The public HTML belongs to the jx3logs build. Only the loopback preview uses Jinja.
    if not current_app.config.get('LOOT_LOCAL_HTTP',False):
        abort(404)
    return render_template('loot_rates.html',maps=MAPS,bosses=BOSSES)


@lru_cache(maxsize=1)
def loot_groups():
    """Keep category display order separate from the scanner's quantity-validation rules."""
    groups = json.loads((RESOURCES / 'loot-groups.json').read_text(encoding='utf8'))
    by_name = {}
    category_order = {}
    for i, (category, sections) in enumerate(groups.items()):
        category_order[category] = i
        for j, (section, names) in enumerate(sections.items()):
            for name in names:
                by_name[name] = (category, section, j)
    return by_name, category_order


@lru_cache(maxsize=1)
def loot_icons():
    return json.loads((RESOURCES / 'loot-icons.json').read_text(encoding='utf8'))


def equipment_priority(summaries):
    priority = 2
    for summary in summaries:
        traits = summary.split()
        if '精简' in traits:
            if '特效' in traits:
                return 0
            priority = 1
    return priority


@api.route('/stats')
def stats():
    mid=request.args.get('map',835,type=int);boss=request.args.get('boss',1,type=int)
    if mid not in MAPS or not 1<=boss<=len(BOSSES):raise BadRequest('副本或首领无效')
    with database() as db:
        db.execute('BEGIN')
        expires=require_access(db,browser_user(db))
        total=db.execute('SELECT count(*) FROM encounter WHERE map=? AND boss=?',(mid,boss)).fetchone()[0]
        rows=db.execute('''SELECT name, count(*), sum(quantity) FROM (
                               SELECT d.encounter, d.name, max(d.quantity) AS quantity
                               FROM drop_item d JOIN encounter e ON e.id=d.encounter
                               WHERE map=? AND boss=? GROUP BY d.encounter, d.name
                           ) GROUP BY name''',(mid,boss)).fetchall()
    groups, category_order = loot_groups()
    atlas = loot_icons()
    items = {}
    display_prefix = {}
    for name, item in catalog().items():
        if boss not in sources(name, mid):
            continue
        category, group, group_order = groups.get(name, (item['kind'], '其他', float('inf')))
        summaries = dict.fromkeys(v['summary'] for v in item['variants'] if mid in v['maps'] and v.get('summary'))
        priority = equipment_priority(summaries) if category == '装备' else 2
        display_prefix[name] = (category_order.get(category, len(category_order)), group_order, priority)
        items[name] = dict(name=name, kind=item['kind'], category=category, group=group,
                           icon=atlas['items'].get(name, {}).get(str(mid), 0),
                           summary=' / '.join(summaries) or item.get('summary', ''), hits=0, quantity=0)
    for name,hits,quantity in rows:
        if name not in items:continue
        items[name].update(hits=hits,quantity=quantity)
    def display_order(item):
        return (*display_prefix[item['name']], -item['hits'], item['name'])

    return jsonify(total=total, items=sorted(items.values(), key=display_order), expires=expires,
                   iconAtlas={key:atlas[key] for key in ('columns', 'rows', 'tile')})


@api.route('/item')
def item():
    with database() as db:require_access(db,browser_user(db))
    name=request.args.get('name',''); mid=request.args.get('map',type=int)
    if not sources(name,mid):raise BadRequest('没有对应的物品')
    value=catalog()[name]
    return jsonify(name=name,kind=value['kind'],variants=[v for v in value['variants'] if mid in v['maps']])
