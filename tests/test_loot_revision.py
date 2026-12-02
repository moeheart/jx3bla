import hashlib
import sqlite3

from data import LootClient
from data.LootCatalog import LOOT_REVISION, battle_id, fingerprint
from data.LootScanner import scan
from test_loot_rates import SECRET, TIME, app_for, headers, make_logs, upload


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
