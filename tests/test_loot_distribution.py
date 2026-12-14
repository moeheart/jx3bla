"""Public item names and relative times only. All players in these logs are synthetic."""
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from data import LootClient
from data.LootCatalog import expected, regular_counts
from data.LootDistribution import pair_obtains
from data.LootScanner import Event, analyse_session, item_handle, scan
from test_loot_rates import app_for, headers
from tools.Names import LUOYANG_FIRST_NERF as CUT


def samples():
    rows = {}
    path = Path(__file__).parent / 'fixtures' / 'luoyang_distribution_1214.fixture'
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.startswith('#'):
            continue
        if line.startswith('['):
            group = rows[int(line[1:-1])] = []
        else:
            handle, delay, group_id, qty, name = line.split(' ', 4)
            group.append((int(handle), int(delay), group_id, int(qty), name))
    return rows


def message(db, stamp, plain, rich='', channel='MSG_ITEM'):
    db.execute('INSERT INTO ChatLog VALUES(?,?,?,?,?,?)', (stamp, db.total_changes+1, channel, '', plain, rich))


def amounts(record):
    return Counter(record['items']) | Counter(record['inferred']) | Counter(record['bonus'])


@pytest.mark.parametrize('mid,units,totals,stage', [
    (828, 60, [12, 8, 10, 10, 10], '凌踪囊'), (835, 106, [20, 19, 18, 27, 21], '游刃间')])
def test_reviewed_distributions_with_original_order_and_mixed_shards(tmp_path, mid, units, totals, stage, monkeypatch):
    source = samples()[mid]
    want = defaultdict(Counter)
    dbfile = tmp_path / 'role/userdata/chat_log/chatlog_a.db'
    dbfile.parent.mkdir(parents=True)
    with closing(sqlite3.connect(dbfile)) as db:
        db.execute('CREATE TABLE ChatLog(time, hash, type, talker, text, msg)')
        chest = '洛阳之战' if mid == 828 else '普通洛阳之战'
        message(db, CUT, f'队员获得：[秘境宝藏·{chest}]。')
        for handle, delay, bucket, qty, name in source:
            ts = CUT + delay + 10
            want[bucket][name] += qty
            text = f'分配者将：[{name}]分配给本地得主。'
            rich = f'<text>name="itemlink" userdata={100000+handle} text="[{name}]"</text>'
            message(db, ts, f'本地得主获得：[{name}] ×{qty}。')
            message(db, ts, text, rich)
        message(db, ts, '本地得主获得：[匡义符·月] ×6。')
        message(db, ts, '分配者将：[泽天陨铁]分配给本地得主。', channel='MSG_WHISPER')
        db.commit()
    dbfile.with_name('chatlog_b.db').write_bytes(dbfile.read_bytes())
    stage_template = 141646 if mid == 828 else 141647
    fights = [(CUT, CUT+5, mid, CUT, 4, ((CUT+4, stage_template),))]
    monkeypatch.setattr('data.LootScanner.encounters', lambda *_: fights)
    result = scan(tmp_path, until=CUT+2500)
    session, = result['sessions']
    report = session['distribution']
    assert report['count'] == report['paired'] == len(source)
    assert report['units'] == units
    assert report['stage'] == want['stage'] == {stage: 1}
    assert report['mixed'] == want['mixed']
    assert result['unassigned'] == want['stage'] + want['mixed']
    assert len(report['tails']) == len(result['battles']) == 5
    assert not result['incomplete']
    for record in result['battles']:
        boss = record['boss']
        assert amounts(record) == want[str(boss)]
        assert sum(amounts(record).values()) == totals[boss-1]
        assert regular_counts(record['items']) == Counter(expected(mid, boss))
        assert report['tails'][boss] in record['inferred']
        assert stage not in amounts(record)
    assert sum(sum(amounts(r).values()) for r in result['battles']) + sum(result['unassigned'].values()) == units
    assert not scan(tmp_path, result['checkpoint'], until=CUT+2800)['battles']
    data, = LootClient.prepare(result['battles'])
    assert all(x not in data.decode() for x in ('本地得主', 'userdata', 'itemlink', 'distribution', '匡义符', 'chatlog'))
    # Old core identifiers can mention the displaced item. It must never be
    # written back into the current drops on a retry or a late v3 upload.
    current = json.loads(data)
    assert sum('previous' in r for r in current['battles']) == 4
    old = []
    for rec in current['battles']:
        prev = dict(rec)
        prev.update(prev.pop('previous', {}))
        old.append(dict(prev, inferred={'泽天陨铁': 9}, bonus={}))
    database = tmp_path / 'review.db'
    monkeypatch.setattr('serverFunc.LootRates.now', lambda: CUT+3000)
    client = app_for(database).test_client()
    former = {'revision': 3, 'battles': old}
    for payload, created in ((former, 5), (current, 0), (former, 0), (current, 0)):
        response = client.post('/loot/upload', json=payload, headers=headers())
        assert response.status_code == 200, response.get_json()
        assert response.get_json()['newBattles'] == response.get_json()['newContributions'] == created
    with closing(sqlite3.connect(database)) as db:
        assert db.execute('SELECT count(*) FROM credit').fetchone()[0] == 5
        for boss, identity in db.execute('SELECT boss,id FROM encounter'):
            actual = dict(db.execute('SELECT name,max(quantity) FROM drop_item WHERE encounter=? GROUP BY name',
                                     (identity,)))
            assert actual == want[str(boss)]


@pytest.mark.parametrize('copies,obtained,expected_qty,paired', [
    (1, [6], [6], True), (2, [3, 3], [3, 3], True), (2, [3, 6], [1, 1], False),
    (1, [3, 3], [1], False), (1, [], [1], False)])
def test_pair_only_same_second_person_and_name(copies, obtained, expected_qty, paired):
    rows = [Event(CUT, 'assign', '玛瑙', '甲', i) for i in range(copies)]
    rows += [Event(CUT, 'pickup', '玛瑙', '甲', i+10, qty=q) for i,q in enumerate(obtained)]
    rows += [Event(CUT, 'pickup', '玛瑙', '乙', 20, qty=9),
             Event(CUT+1, 'pickup', '玛瑙', '甲', 21, qty=9),
             Event(CUT, 'pickup', '猫眼石', '甲', 22, qty=9)]
    pair_obtains(rows)
    assert [e.qty for e in rows[:copies]] == expected_qty
    assert all(e.paired == paired for e in rows[:copies])


def test_legacy_and_unrelated_links_are_not_reinterpreted():
    rows = [Event(CUT-1, k, '玛瑙', '甲', i, qty=i+1) for i,k in enumerate(('assign','pickup'))]
    pair_obtains(rows)
    assert not rows[0].paired and rows[0].qty == 1
    link = '<text>name="itemlink" text="[玛瑙]" userdata=3</text>'
    assert item_handle(link, '玛瑙') == 3
    assert item_handle(link, '猫眼石') == item_handle(link+link, '玛瑙') == 0


def test_masked_recipients_are_not_equivalent_to_a_single_buyer():
    names = ['拓髓裤', '裂壁护手', '定尘血石·伤·腕', '玛瑙']
    rows = [Event(CUT, 'assign', name, '[……]', i) for i, name in enumerate(names)]
    rows.append(Event(CUT, 'pickup', '玛瑙', '[……]', 5, qty=6))
    pair_obtains(rows)
    assert not rows[3].paired and rows[3].qty == 1
    records, _, loose, _ = analyse_session(rows, 828)
    assert loose == {'玛瑙': 1} and amounts(records[0]) == Counter(names[:-1])


@pytest.mark.parametrize('handle', [0, 77])
def test_no_or_duplicate_handles_use_only_unique_or_same_second_evidence(handle):
    names = ['拓髓裤', '裂壁护手', '定尘血石·伤·腕', '玛瑙']
    rows = [Event(CUT, 'assign', n, '甲', i, handle) for i,n in enumerate(names)]
    rows += [Event(CUT, 'assign', '猫眼石', '乙', 6, handle),
             Event(CUT+1, 'assign', '泽天陨铁', '甲', 7, handle)]
    records, missing, loose, _ = analyse_session(rows, 828)
    assert not missing and len(records)==1
    assert amounts(records[0]) == Counter(names)
    assert loose == {'猫眼石': 1, '泽天陨铁': 1}


def test_partial_and_conflicting_batches_are_not_filled_by_nearest_time():
    names = ['拓髓裤', '裂壁护手', '定尘血石·伤·腕', '拓髓腰带']
    rows = [Event(CUT+i, 'assign', n, '甲', i, 100+i) for i,n in enumerate(names)]
    records, _, loose, _ = analyse_session(rows, 828)
    assert not records and loose == Counter(names)
    records, missing, loose, _ = analyse_session(rows[:2], 828)
    assert not records and missing == ['突利和顺'] and loose == Counter(names[:2])


def test_oversized_stack_retains_remainder_locally():
    names = ['拓髓裤', '裂壁护手', '定尘血石·伤·腕']
    rows = [Event(CUT, 'assign', n, '甲', i, 100+i) for i,n in enumerate(names)]
    rows += [Event(CUT, 'assign', '玛瑙', '甲', 4, 104, 25)]
    records, _, loose, _ = analyse_session(rows, 828)
    assert records[0]['inferred']=={'玛瑙':20}
    assert loose=={'玛瑙':5}
    assert LootClient.prepare(records)
