import copy
import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
from flask import Flask, request

from ConfigTools import Config
from data import LootClient
from data.LootCatalog import REGULAR, SEASON_START, battle_id, catalog
from data.LootScanner import damaged_boss, read_chat, scan
from serverFunc.LootRates import WEEK, api


TIME = SEASON_START + 86400
SECRET = 'a' * 64
HOST = '本地测试主持'
ITEMS = ['闪踪链', '闪踪链', '定尘血石·御·腕', '镇渊石·腰坠（化劲）']
ROOT = Path(__file__).resolve().parents[1]


def test_unnamed_combat_requires_player_damage_to_a_boss():
    markers = b'\t4\t{10,"local"}\n\t8\t{20,"boss",139312,0}\n'
    assert damaged_boss(markers + b'\t21\t{99,20,0,[13]=250}', 835) == 0
    assert damaged_boss(markers + b'\t21\t{10,20,0,[13]=250}', 835) == 5


def make_logs(root):
    db = root / '角色目录@测试区/userdata/chat_log/chatlog.db'
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE ChatLog(time,hash,type,talker,text,msg)')
        def event(delta, channel, author, text, rich=''):
            conn.execute('INSERT INTO ChatLog VALUES(?,?,?,?,?,?)',
                         (TIME + delta, conn.total_changes + 1, channel, author, text, rich))
        event(-1, 'MSG_ITEM', '', '玩家获得：[秘境宝藏·洛阳之战]。')
        for handle, name in enumerate(ITEMS, 100):
            event(0, 'MSG_ROOM', HOST, f'[房间][{HOST}]：[{name}]开始拍卖',
                  f'<text>name="itemlink" text="[{name}]" userdata={handle}</text>')
        event(15, 'MSG_ROOM', HOST, f'[房间][{HOST}]：[闪踪链]开始拍卖')
        event(18, 'MSG_ROOM', HOST, f'[房间][{HOST}]：玩家对[闪踪链]出价')
        event(19, 'MSG_WHISPER', HOST, '只留在本机的悄悄话')
    return db


def app_for(path):
    app = Flask(__name__, template_folder=str(ROOT / 'templates'),
                static_folder=str(ROOT / 'static'))
    app.config.update(TESTING=True, LOOT_DATABASE=str(path), LOOT_LOCAL_HTTP=True)
    app.register_blueprint(api)
    return app


def test_mixed_legacy_and_current_my_chat_shards(tmp_path):
    current = make_logs(tmp_path)
    legacy = current.with_name('chatlog_old.db')
    with sqlite3.connect(current) as db:
        rows = db.execute('SELECT hash,type,time,talker,text,msg FROM ChatLog').fetchall()
    with sqlite3.connect(legacy) as db:
        db.execute('CREATE TABLE ChatLog(hash INTEGER,channel INTEGER,time INTEGER,talker TEXT,'
                   'text TEXT NOT NULL,msg TEXT NOT NULL,PRIMARY KEY(time,hash))')
        # The same auction can be present in both shards during migration.
        db.executemany('INSERT INTO ChatLog VALUES(?,?,?,?,?,?)', [
            (key, {'MSG_ROOM': 1, 'MSG_ITEM': 13, 'MSG_WHISPER': 4}[channel], ts, who, plain, rich)
            for key, channel, ts, who, plain, rich in rows
        ])
        db.executemany('INSERT INTO ChatLog VALUES(?,?,?,?,?,?)', [
            (20, 3, TIME+20, HOST, f'[团队][{HOST}]：[泽天陨铁]开始拍卖', ''),
            (21, 13, TIME+21, '', '分配者将：[泽天陨铁]分配给团员。', ''),
            (22, 13, TIME+22, '', '团员获得：[泽天陨铁]。', ''),
            (23, 4, TIME+23, '', '分配者将：[泽天陨铁]分配给团员。', ''),
        ])
    old_events = read_chat([legacy], TIME-10, TIME+90)
    mixed_events = read_chat([current, legacy], TIME-10, TIME+90)
    assert mixed_events == old_events
    assert [(e.kind, e.name) for e in old_events if e.ts >= TIME+20] == [
        ('open', '泽天陨铁'), ('assign', '泽天陨铁'), ('pickup', '泽天陨铁')]
    assert sum(e.kind == 'open' and e.ts == TIME for e in old_events) == len(ITEMS)
    assert len(scan(tmp_path, until=TIME+900)['battles']) == 1


def headers(token=SECRET):
    return {'Authorization': 'Bearer ' + token}


def upload(client, rows, token=SECRET):
    return client.post('/loot/upload', json={'battles': rows}, headers=headers(token))


@pytest.fixture
def record(tmp_path):
    make_logs(tmp_path)
    return scan(tmp_path, until=TIME + 900)['battles'][0]


def test_local_scan_checkpoint_and_privacy(tmp_path):
    db = make_logs(tmp_path)
    digest = hashlib.sha256(db.read_bytes()).digest()
    pending = scan(tmp_path, until=TIME + 200)
    assert pending['battles'] == [] and pending['checkpoint'] < TIME
    ready = scan(tmp_path, pending['checkpoint'], until=TIME + 900)
    assert len(ready['battles']) == 1 and ready['incomplete'] == []
    rec = ready['battles'][0]
    assert rec['map'] == 828 and rec['boss'] == 1
    assert rec['items'] == {ITEMS[0]: 2, ITEMS[2]: 1, ITEMS[3]: 1}
    assert scan(tmp_path, ready['checkpoint'], until=TIME + 1800)['battles'] == []
    body = LootClient.prepare(ready['battles'])[0].decode()
    assert all(s not in body for s in (HOST, '悄悄话', '角色目录', '玩家', 'userdata'))
    assert LootClient.prepare([dict(rec, player=HOST, battle=HOST, chat='悄悄话')])[0].decode() == body
    with pytest.raises(ValueError):
        LootClient.prepare([dict(rec, items={HOST:1})])
    assert hashlib.sha256(db.read_bytes()).digest() == digest
    with sqlite3.connect(db) as conn:
        conn.execute('DELETE FROM ChatLog WHERE hash=2')
    partial = scan(tmp_path, until=TIME + 900)
    assert partial['battles'] == [] and partial['incomplete'] == ['突利和顺']


def test_prepare_allows_only_a_valid_public_previous_battle(record):
    mid, boss, opened = (record[k] for k in ('map', 'boss', 'opened'))
    core = {name: count for name, count in record['items'].items() if catalog()[name]['kind'] in REGULAR}

    def previous(ts, counts):
        return {'opened': ts, 'items': counts, 'battle': battle_id(mid, boss, ts, counts)}

    old = previous(opened - 120, core)
    body = LootClient.prepare([dict(record, previous=old, chat=HOST)])[0]
    assert json.loads(body)['battles'][0]['previous'] == old
    assert HOST not in body.decode()
    invalid = [dict(old, chat=HOST), dict(old, battle=HOST),
               dict(old, items={HOST: 1}), previous(opened - 120, {**core, '泽天陨铁': 1}),
               previous(opened - 120, {}), previous(opened - 13 * 3600, core),
               previous(SEASON_START - 1, core)]
    for value in invalid:
        with pytest.raises(ValueError):
            LootClient.prepare([dict(record, previous=value)])


def test_gate_stats_quantity_retries_and_expiry(tmp_path, record):
    client = app_for(tmp_path / 'stats.db').test_client()
    endpoint = '/loot/stats?map=828&boss=1'
    assert client.get(endpoint).status_code == 401
    with patch('serverFunc.LootRates.now', return_value=TIME + 1000):
        assert client.post('/loot/ticket', headers=headers()).status_code == 403
        assert upload(client, []).status_code == 400
        assert upload(client, [record, dict(record, player=HOST)]).status_code == 400
        assert client.post('/loot/ticket', headers=headers()).status_code == 403
        first = upload(client, [record]).get_json()
        assert (first['newBattles'], first['newContributions']) == (1, 1)
        expires = first['expires']
        ticket = client.post('/loot/ticket', headers=headers()).get_json()
        assert client.post('/loot/session', json=ticket).status_code == 200
        assert client.post('/loot/session', json=ticket).status_code == 401
    with patch('serverFunc.LootRates.now', return_value=TIME + 2000):
        second = upload(client, [record]).get_json()
        assert second['newContributions'] == 0 and second['expires'] == expires
        other = copy.deepcopy(record)
        other['opened'] += 4
        other['battle'] = battle_id(other['map'], other['boss'], other['opened'], other['items'])
        response = upload(client, [other], 'b' * 64).get_json()
        assert response['newBattles'] == 0 and response['newContributions'] == 1
        stats = client.get(endpoint).get_json()
        item = next(x for x in stats['items'] if x['name'] == ITEMS[0])
        assert (stats['total'], item['hits'], item['quantity']) == (1, 1, 2)
        detail = client.get('/loot/item',query_string={'map':836,'name':'万里逐'}).get_json()
        assert any('219点会心等级和破防等级' in e for v in detail['variants'] for e in v['effects'])
    assert expires == TIME + 1000 + WEEK
    with patch('serverFunc.LootRates.now', return_value=expires):
        assert client.get(endpoint).status_code == 403
        assert client.get('/loot/item?map=828&name=x').status_code == 403
        assert upload(client, [record]).get_json()['expires'] == expires
        assert client.post('/loot/ticket', headers=headers()).status_code == 403
        assert client.post('/loot/ticket', headers=headers('b' * 64)).status_code == 200
        fresh = dict(record, opened=expires - 600)
        fresh['battle'] = battle_id(fresh['map'], fresh['boss'], fresh['opened'], fresh['items'])
        assert upload(client, [fresh]).get_json()['expires'] == expires + WEEK
        stale = client.post('/loot/ticket', headers=headers()).get_json()
    with patch('serverFunc.LootRates.now', return_value=expires + 91):
        assert client.post('/loot/session', json=stale).status_code == 401


def test_material_estimates_and_confirmations_count_once_per_fight(tmp_path, record):
    client = app_for(tmp_path / 'promoted.db').test_client()
    material = '泽天陨铁'
    initial = dict(record, inferred={material: 2})
    estimated_only = dict(record, inferred={material: 3}, opened=TIME + 90)
    confirmed_only = dict(record, items={**record['items'], material: 4}, opened=TIME + 180)
    for rec in (estimated_only, confirmed_only):
        rec['battle'] = battle_id(rec['map'], rec['boss'], rec['opened'], rec['items'])
    assert upload(client, [initial, estimated_only, confirmed_only]).get_json()['newBattles'] == 3
    confirmed = dict(record, items={**record['items'], material: 1})
    assert upload(client, [confirmed], 'b' * 64).get_json()['newBattles'] == 0
    token = client.post('/loot/ticket', headers=headers()).get_json()
    client.post('/loot/session', json=token)
    stats = client.get('/loot/stats?map=828&boss=1').get_json()
    item = next(i for i in stats['items'] if i['name'] == material)
    assert (stats['total'], item['hits'], item['quantity']) == (3, 3, 9)


def test_valid_contribution_renews_the_open_browser(tmp_path, record):
    client = app_for(tmp_path / 'renew.db').test_client()
    with patch('serverFunc.LootRates.now', return_value=TIME + 900):
        original = upload(client, [record]).get_json()['expires']
        ticket = client.post('/loot/ticket', headers=headers()).get_json()
        client.post('/loot/session', json=ticket)
    with patch('serverFunc.LootRates.now', return_value=original - 86400):
        new_time = original - 87000
        fresh = dict(record, opened=new_time, battle=battle_id(828,1,new_time,record['items']))
        renewed = upload(client, [fresh]).get_json()['expires']
    with patch('serverFunc.LootRates.now', return_value=original + 1):
        assert client.get('/loot/stats').get_json()['expires'] == renewed


def test_concurrent_dedup_and_public_fields(tmp_path, record):
    app = app_for(tmp_path / 'concurrent.db')
    with ThreadPoolExecutor(4) as workers:
        results = list(workers.map(lambda t: upload(app.test_client(), [record], t * 64).get_json(), 'abcd'))
    assert sum(r['newBattles'] for r in results) == 1
    assert sum(r['newContributions'] for r in results) == 4
    database = sqlite3.connect(app.config['LOOT_DATABASE'])
    try:
        saved = '\n'.join(database.iterdump())
        assert HOST not in saved and SECRET not in saved
    finally:
        database.close()


def test_transport_preview_and_persistent_identity(tmp_path, record, monkeypatch):
    from threading import Thread
    from werkzeug.serving import make_server

    app = app_for(tmp_path / 'transport.db')
    received = []
    @app.before_request
    def capture():
        if request.path == '/loot/upload':
            received.append(request.get_data())
    http = make_server('127.0.0.1', 0, app)
    worker = Thread(target=http.serve_forever, daemon=True)
    worker.start()
    try:
        monkeypatch.setenv('JX3BLA_LOOT_ORIGIN', f'http://127.0.0.1:{http.server_port}')
        config = Config(tmp_path / 'config.ini', offline=True)
        payload = LootClient.prepare([record])
        assert LootClient.upload(config, payload, lambda t: None)[:2] == (1, 1)
        assert received == payload
        assert LootClient.identity(config) == LootClient.identity(Config(config.filename, offline=True))
        assert '/loot/#' in LootClient.statistics_url(config)
        assert LootClient.prepare([record] * 257)[0] == LootClient.prepare([record] * 256)[0]
        assert len(json.loads(LootClient.prepare([record] * 257)[1])['battles']) == 1
    finally:
        http.shutdown()
        worker.join()
        http.server_close()


def test_embedded_preview_version_retry_isolation_and_real_http(tmp_path, record, monkeypatch):
    from http.cookiejar import CookieJar
    from urllib.error import HTTPError
    from urllib.parse import quote
    from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request
    from tools import PreviewLootRates as preview

    settings = tmp_path / 'config.ini'
    config = Config(settings, offline=True)
    config.saveSettings({'user': {'lootidentity': SECRET},
                         'general': {'lootscanneduntil': TIME, 'lootscanscope': 'official'}})
    before = settings.read_bytes()
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('JX3BLA_LOOT_PREVIEW', '1')
    monkeypatch.setenv('JX3BLA_LOOT_ORIGIN', 'https://example.invalid')
    monkeypatch.setenv('http_proxy', 'http://127.0.0.1:1')
    monkeypatch.setenv('no_proxy', '')
    payload = LootClient.prepare([record])
    path = preview.preview_dir() / 'loot-preview.sqlite3'
    key = LootClient.identity(config)
    assert key != SECRET and not path.exists()
    try:
        with patch('tools.PreviewLootRates.make_server', side_effect=SystemExit(1)), \
                patch('data.LootClient.build_opener') as opener:
            with pytest.raises(ValueError, match='无法启动本机'):
                LootClient.upload(config, payload, lambda _: None)
            opener.assert_not_called()
        with patch('serverFunc.LootRates.LOOT_REVISION', 3):
            with pytest.raises(ValueError, match='第 4 版.*服务端更新后重试'):
                LootClient.upload(config, payload, lambda _: None)
            assert not path.exists()
        assert LootClient.origin().startswith('http://127.0.0.1:')
        with pytest.raises(ValueError, match='请先上传'):
            LootClient.statistics_url(config)
        with pytest.raises(ValueError) as rejected:
            LootClient.post('upload', payload[0], SECRET)
        assert rejected.value.__cause__.code == 401
        created = LootClient.upload(config, payload, lambda _: None)
        assert created[:2] == (1, 1)
        preview.close_embedded()
        assert LootClient.identity(config) == key
        assert LootClient.upload(config, payload, lambda _: None) == (0, 0, created[2])
        page, ticket = LootClient.statistics_url(config).split('#')
        http = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))

        def read(url, data=None, headers=None):
            req = Request(url, data, headers or {})
            with http.open(req, timeout=5) as response:
                return response.read()

        with pytest.raises(HTTPError) as error:
            read(page, headers={'Host': 'example.invalid'})
        assert error.value.code == 400
        assert '本地复测' in read(page).decode()
        for asset in ('loot-rates.css', 'loot-rates.js', 'loot-icons.webp'):
            assert read(LootClient.origin() + '/static/' + asset)
        with pytest.raises(HTTPError) as error:
            read(page + 'stats?map=828&boss=1')
        assert error.value.code == 401
        body = json.dumps({'ticket': ticket}).encode()
        args = (page + 'session', body, {'Content-Type': 'application/json'})
        assert json.loads(read(*args))['expires'] == created[2]
        with pytest.raises(HTTPError) as error:
            read(*args)
        assert error.value.code == 401
        stats = json.loads(read(page + 'stats?map=828&boss=1'))
        row = next(item for item in stats['items'] if item['name'] == ITEMS[0])
        assert (stats['total'], row['hits'], row['quantity']) == (1, 1, 2)
        assert json.loads(read(page + 'item?map=828&name=' + quote(ITEMS[0])))['variants']
        assert settings.read_bytes() == before
    finally:
        preview.close_embedded()
