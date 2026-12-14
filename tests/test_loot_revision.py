import hashlib
import json
import sqlite3
from contextlib import closing
from itertools import permutations

import pytest

from data import LootClient
from data.LootCatalog import LOOT_REVISION, battle_id, can_replace_previous, fingerprint
from data.LootScanner import scan
from tools.Names import LUOYANG_FIRST_NERF
from test_loot_attribution import CRYSTAL, FIFTH
from test_loot_rates import SECRET, TIME, app_for, headers, make_logs, upload


def fifth_boss(mid, ts, names):
    items = dict.fromkeys(names, 1)
    return dict(map=mid, boss=5, opened=ts, battle=battle_id(mid, 5, ts, items),
                items=items, bonus={}, inferred={})


def test_upgrade_replaces_legacy_drops_and_retains_encounter_credit(tmp_path):
    make_logs(tmp_path)
    record = scan(tmp_path, until=TIME + 900)['battles'][0]
    path = tmp_path / 'legacy.db'
    # A database created before revisions existed, including an incorrect drop.
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE encounter(id TEXT PRIMARY KEY, map INTEGER NOT NULL, boss INTEGER NOT NULL, '
                   'opened INTEGER NOT NULL, core TEXT NOT NULL)')
        db.execute('INSERT INTO encounter VALUES(?,?,?,?,?)',
                   (record['battle'], record['map'], record['boss'], record['opened'],
                    fingerprint(record['map'], record['boss'], record['items'])))
        db.execute('CREATE TABLE drop_item(encounter TEXT NOT NULL,name TEXT NOT NULL,quantity INTEGER NOT NULL,'
                   'inferred INTEGER NOT NULL,PRIMARY KEY(encounter,name,inferred))')
        db.execute('INSERT INTO drop_item VALUES(?,?,?,?)', (record['battle'], '泽天陨铁', 3, 1))
        db.execute('CREATE TABLE credit(user TEXT NOT NULL,encounter TEXT NOT NULL,PRIMARY KEY(user,encounter))')
        db.execute('INSERT INTO credit VALUES(?,?)', (hashlib.sha256(SECRET.encode()).hexdigest(), record['battle']))
    client = app_for(path).test_client()

    def submit_new(rows):
        return client.post('/loot/upload', data=LootClient.prepare(rows)[0], content_type='application/json',
                           headers=headers()).get_json()

    revised = dict(record, items={**record['items'], '泽天陨铁': 1})
    ack = submit_new([revised])
    assert (ack['newBattles'], ack['newContributions']) == (0, 0)
    assert submit_new([revised]) == ack
    # A 9.0.2 observer sees the same encounter a few seconds later.
    stale = dict(record, opened=record['opened'] + 4, inferred={'泽天陨铁': 5})
    stale['battle'] = battle_id(stale['map'], stale['boss'], stale['opened'], stale['items'])
    late_ack = upload(client, [stale], 'b' * 64).get_json()
    assert (late_ack['newBattles'], late_ack['newContributions']) == (0, 1)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT id, revision FROM encounter').fetchall() == [(record['battle'], LOOT_REVISION)]
        assert db.execute('SELECT quantity,inferred FROM drop_item WHERE name=?', ('泽天陨铁',)).fetchall() == [(1, 0)]
        assert db.execute('SELECT count(*) FROM credit').fetchone() == (2,)
    for unsupported in (True, '2', 0, 999):
        assert client.post('/loot/upload', json={'revision': unsupported, 'battles': [record]},
                           headers=headers()).status_code == 400


@pytest.mark.parametrize('clock_difference', [0, 6])
def test_rescan_moves_crystal_from_old_normal_raid_to_new_heroic_raid(tmp_path, clock_difference):
    path = tmp_path / 'upgrade.db'
    client = app_for(path).test_client()

    old_normal = fifth_boss(835, TIME, FIFTH)
    old_normal['inferred'] = {CRYSTAL: 1}
    normal = fifth_boss(835, TIME + clock_difference, FIFTH)
    heroic = fifth_boss(836, TIME + 2 * 86400, [
        '万箫过竹', '万里逐', '不令戒·悟', '不晓魂归', '元元衣·七秀', '元元衣·万灵', '元元衣·万花'])
    heroic['inferred'] = {CRYSTAL: 1}

    def post(rows, *, legacy=False):
        payload = json.loads(LootClient.prepare(rows)[0])
        if legacy:
            payload['revision'] = 2   # 9.0.3
        else:
            assert payload['revision'] >= 3
        response = client.post('/loot/upload', json=payload, headers=headers())
        assert response.status_code == 200, response.get_json()
        ack = response.get_json()
        assert ack['accepted'] == len(rows)
        return ack['newBattles'], ack['newContributions']

    assert post([old_normal], legacy=True) == (1, 1)
    # Upload the new heroic raid first; retry the old client while the rescan is incomplete.
    assert post([heroic]) == (1, 1)
    assert post([old_normal], legacy=True) == (0, 0)
    assert post([normal]) == (0, 0)
    assert post([old_normal], legacy=True) == (0, 0)
    assert post([normal, heroic]) == (0, 0)
    with sqlite3.connect(path) as db:
        assert dict(db.execute('SELECT id,revision FROM encounter')) == {
            old_normal['battle']: LOOT_REVISION, heroic['battle']: LOOT_REVISION}
        assert db.execute('SELECT encounter,quantity FROM drop_item WHERE name=?', (CRYSTAL,)).fetchall() == [
            (heroic['battle'], 1)]
        assert db.execute('SELECT count(*) FROM credit').fetchone() == (2,)


@pytest.mark.parametrize('sequence', ['old_first', 'new_first', 'both_before_link'])
def test_previous_links_changed_core_and_timestamp_across_observers(tmp_path, sequence):
    path = tmp_path / 'predecessor.db'
    client = app_for(path).test_client()
    # One observer sees the same 9.0.3 distribution eight seconds after the other.
    former = fifth_boss(835, TIME, FIFTH)
    old_observer = fifth_boss(835, TIME + 8, FIFTH)
    old_observer['inferred'] = {CRYSTAL: 3}
    corrected = fifth_boss(835, TIME - 3600, ['候秀裤', *FIFTH[1:]])
    corrected['inferred'] = {CRYSTAL: 1}
    linked = dict(corrected, previous={k: former[k] for k in ('battle', 'opened', 'items')})
    other_raid = fifth_boss(835, TIME + 600, FIFTH)

    def submit(row, revision, user):
        response = client.post('/loot/upload', json={'revision': revision, 'battles': [row]}, headers=headers(user * 64))
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    assert submit(other_raid, 2, 'a')['newBattles'] == 1
    if sequence != 'new_first':
        assert submit(old_observer, 2, 'a')['newBattles'] == 1
    if sequence == 'both_before_link':
        assert submit(corrected, 3, 'b')['newBattles'] == 1
        # User b already had credit on both identities before the link arrived.
        assert submit(old_observer, 2, 'b')['newContributions'] == 1
    assert submit(linked, 3, 'b')['newBattles'] == int(sequence == 'new_first')
    assert submit(old_observer, 2, 'a')['newBattles'] == 0
    assert submit(corrected, 3, 'b')['newContributions'] == 0
    assert submit(linked, 3, 'b')['newBattles'] == 0
    assert submit(former, 2, 'c')['newContributions'] == 1
    shifted = fifth_boss(835, corrected['opened'] + 31, corrected['items'])
    assert submit(dict(shifted, previous=linked['previous']), 3, 'c')['newBattles'] == 0
    assert submit(shifted, 3, 'c')['newBattles'] == 0
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT revision,opened FROM encounter ORDER BY revision').fetchall() == [
            (2, other_raid['opened']), (3, corrected['opened'])]
        assert db.execute('SELECT quantity FROM drop_item WHERE name=?', (CRYSTAL,)).fetchall() == [(1,)]
        assert db.execute('SELECT count(*) FROM credit').fetchone() == (4,)
        assert db.execute('SELECT count(*) FROM credit c LEFT JOIN encounter e ON e.id=c.encounter WHERE e.id IS NULL').fetchone() == (0,)


def test_unsafe_predecessor_rejects_batch_before_replacing_any_data(tmp_path):
    client = app_for(tmp_path / 'invalid.db').test_client()
    normal = fifth_boss(835, TIME, FIFTH)
    old = fifth_boss(835, TIME + 13 * 3600, FIFTH)
    prev = {k: old[k] for k in ('battle', 'opened', 'items')}
    different_items = {FIFTH[0]: 4, FIFTH[4]: 3, FIFTH[-1]: 1}
    unrelated = dict(opened=TIME, items=different_items, battle=battle_id(835, 5, TIME, different_items))
    for previous in (prev, unrelated, dict(prev, opened=TIME, battle='wrong')):
        response = client.post('/loot/upload', json={'revision': 3, 'battles': [normal, dict(normal, previous=previous)]},
                               headers=headers())
        assert response.status_code == 400
    assert upload(client, [normal]).get_json()['newBattles'] == 1


def test_revision4_links_half_overlap_only_for_same_nerfed_ten_player_last_boss(tmp_path):
    ts = LUOYANG_FIRST_NERF
    current = fifth_boss(828, ts, ['曜芒双刀', '列营枪', '授川衣', '定尘血石·伤·衣'])
    old = fifth_boss(828, ts, ['凌踪囊', '裂壁衣', '授川衣', '定尘血石·伤·衣'])
    old['inferred'] = {'玛瑙': 1}
    current['inferred'] = {'玛瑙': 6}
    old_core = {k: old[k] for k in ('battle', 'opened', 'items')}
    linked = dict(current, previous=old_core)

    def allowed(start=ts, before=ts, old_items=old['items'], mid=828, boss=5):
        return can_replace_previous(start, current['items'], before, old_items, mid=mid, boss=boss)

    assert allowed()
    assert not allowed(ts - 1, ts - 1)
    assert not allowed(before=ts + 1)
    assert not allowed(mid=835)
    assert not allowed(boss=4)
    assert not allowed(old_items={'裂壁衣': 2, '授川衣': 1, '定尘血石·伤·衣': 1})
    assert not allowed(old_items={'凌踪囊': 2, '授川衣': 1, '定尘血石·伤·衣': 1})

    path = tmp_path / 'half-overlap.db'
    client = app_for(path).test_client()
    revised = json.loads(LootClient.prepare([linked])[0])
    assert revised['revision'] == 4
    assert client.post('/loot/upload', json={**revised, 'revision': 3}, headers=headers()).status_code == 400
    first = client.post('/loot/upload', json={'revision': 3, 'battles': [old]}, headers=headers()).get_json()
    assert first['newContributions'] == 1
    updated = client.post('/loot/upload', json=revised, headers=headers()).get_json()
    assert (updated['newBattles'], updated['newContributions'], updated['expires']) == (0, 0, first['expires'])
    for revision in (1, 2, 3, 4):
        result = client.post('/loot/upload', json={'revision': revision, 'battles': [old]},
                             headers=headers('b' * 64)).get_json()
        assert result['newBattles'] == 0
        assert result['newContributions'] == int(revision == 1)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT id,revision,core FROM encounter').fetchall() == [
            (old['battle'], 4, fingerprint(828, 5, current['items']))]
        assert dict(db.execute('SELECT name,quantity FROM drop_item')) == {**current['items'], '玛瑙': 6}
        assert db.execute('SELECT count(*) FROM credit').fetchone() == (2,)


@pytest.mark.parametrize('order', permutations((2, 3, 4)))
def test_late_revision3_keeps_predecessor_chain_after_revision4(tmp_path, order):
    path = tmp_path / 'chain.db'
    client = app_for(path).test_client()
    v2 = fifth_boss(835, TIME, FIFTH)
    v3 = fifth_boss(835, TIME + 1800, ['候秀裤', *FIFTH[1:]])
    v4 = fifth_boss(835, TIME + 1800, ['言苦下裳', *FIFTH[1:]])
    rows = {2: v2, 3: v3, 4: v4}
    for revision in (3, 4):
        rows[revision]['previous'] = {k: rows[revision - 1][k] for k in ('battle', 'opened', 'items')}
    for revision, qty in ((2, 9), (3, 7), (4, 3)):
        rows[revision]['inferred'] = {'泽天陨铁': qty}

    def send(revision, row):
        response = client.post('/loot/upload', json={'revision': revision, 'battles': [row]},
                               headers=headers(str(revision) * 64))
        assert response.status_code == 200, response.get_json()
        return response.get_json()

    for revision in order:
        assert send(revision, rows[revision])['newContributions'] == 1
    for revision in (2, 3, 4):
        plain = {k: v for k, v in rows[revision].items() if k != 'previous'}
        replay = send(revision, plain)
        assert (replay['newBattles'], replay['newContributions']) == (0, 0)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT revision,core FROM encounter').fetchall() == [
            (4, fingerprint(835, 5, v4['items']))]
        assert dict(db.execute('SELECT name,quantity FROM drop_item')) == {**v4['items'], '泽天陨铁': 3}
        assert db.execute('SELECT count(*) FROM credit').fetchone() == (3,)
