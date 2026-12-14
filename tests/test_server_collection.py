"""Server collection regressions: no real DB, network, or replay-file writes."""
import contextlib
import copy
import csv
from datetime import datetime, timedelta, timezone
import importlib
import io
import json
import re
import unittest
from unittest.mock import MagicMock, mock_open, patch


MAPS = {'828': '10人普通洛阳之战', '835': '25人普通洛阳之战', '836': '25人英雄洛阳之战'}
INITIAL = 1793228400
FIRST_NERF = 1797202800
BOUNDARIES = ((INITIAL - 1, '160'), (INITIAL, '161'), (INITIAL + 1, '161'),
              (FIRST_NERF - 1, '161'), (FIRST_NERF, '162'), (FIRST_NERF + 1, '162'))


class RecordingCursor:
    def __init__(self, fail_on=None):
        self.queries = []
        self.last = ''
        self.fail_on = fail_on

    def execute(self, sql, *args):
        self.last = sql
        self.queries.append(sql)
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError('simulated database failure')

    def fetchall(self):
        if 'FROM PreloadInfo' in self.last:
            return [('version', '8.16.0'), ('announcement', 'collection enabled'),
                    ('updateurl', 'https://example.invalid/j3jz.exe'), ('rateEdition', '0')]
        if 'from ReplayProInfo' in self.last:
            return [('num', '', 100)]
        if 'from UserInfo' in self.last:
            return [('uuid', '测试用户', '', '', '', 10, 20)]
        return []

    def inserted(self, table):
        query = next(q for q in reversed(self.queries) if q.startswith('INSERT INTO ' + table + ' '))
        values = re.search(r'VALUES\s*\((.*)\)\s*;?\s*$', query, re.S).group(1)
        return next(csv.reader([values.replace('\n', ' ')], skipinitialspace=True))


class ServerCollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ServerAddress
        # Importing server must not initialize its remote cache or large local
        # attribute reader. The real route functions and Flask app remain intact.
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(ServerAddress, '_address_cache', copy.deepcopy(ServerAddress.FALLBACK_ADDRESS)))
            stack.enter_context(patch('socket.socket.connect', side_effect=AssertionError('network forbidden')))
            stack.enter_context(patch('urllib.request.urlopen', side_effect=AssertionError('HTTP forbidden')))
            stack.enter_context(patch('pymysql.connect', side_effect=AssertionError('database forbidden')))
            stack.enter_context(patch('equip.AttributeDisplay.AttributeDisplay'))
            cls.server = importlib.import_module('server')
            cls.rank = importlib.import_module('serverFunc.UpdateReplayRank')

    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(patch('socket.socket.connect', side_effect=AssertionError('network forbidden')))
        self.stack.enter_context(patch('urllib.request.urlopen', side_effect=AssertionError('HTTP forbidden')))
        self.writer = self.stack.enter_context(patch.object(self.server, 'open', mock_open(), create=True))
        self.real_atomic_writer = self.server._atomic_write_statistics
        self.stack.enter_context(patch.object(self.server, '_atomic_write_statistics',
            side_effect=lambda path, data: self.server.open(path, 'w', encoding='utf-8').write(data)))
        self.stack.enter_context(patch.object(self.server.app, 'dbname', 'mock-user', create=True))
        self.stack.enter_context(patch.object(self.server.app, 'dbpwd', 'mock-password', create=True))
        self.stack.enter_context(patch.object(self.server.app, 'percent_data', self.server._Percentiles('0')))
        self.stack.enter_context(patch.object(self.server, '_published_percentiles', lambda: self.server.app.percent_data))
        self.cursor = RecordingCursor()
        self.db = MagicMock()
        self.db.cursor.return_value = self.cursor
        self.connect = self.stack.enter_context(patch.object(self.server.pymysql, 'connect', return_value=self.db))
        self.client = self.server.app.test_client()

    def battle(self, map_name=MAPS['835'], when=INITIAL - 1):
        return {'server': '测试服', 'boss': '史朝义', 'battledate': '2026-09-20',
                'mapdetail': map_name, 'edition': '8.16.0', 'hash': 'battle-test-hash',
                'team': '测试团队', 'length': 600, 'statistics': {'win': 1},
                'win': 1, 'time': when + 1000, 'begintime': when, 'userid': 'uuid'}

    def replay(self, map_name=MAPS['835'], when=INITIAL - 1):
        return {'server': '测试服', 'id': '测试侠士', 'occ': 'lingsu', 'score': 95,
                'battledate': '2026-09-20', 'mapdetail': map_name, 'boss': '史朝义',
                'edition': '8.16.0', 'hash': 'replay-test-hash', 'public': 1,
                'submittime': when + 1000, 'battletime': when, 'userid': 'uuid',
                'editionfull': self.server.parseEdition('8.16.0'), 'replayedition': '8.16.0',
                'battleID': 'battle-test-hash', 'statistics': {
                    'overall': {'playerID': '测试侠士'},
                    'skill': {'healer': {'rhps': 1200, 'hps': 1500},
                              'general': {'rdps': 2200, 'ndps': 2000, 'mrdps': 1800, 'mndps': 1600}}}}

    def test_boundaries_are_explicit_utc_plus_eight(self):
        local = timezone(timedelta(hours=8))
        self.assertEqual(datetime.fromtimestamp(INITIAL, local).isoformat(), '2026-10-29T07:00:00+08:00')
        self.assertEqual(datetime.fromtimestamp(FIRST_NERF, local).isoformat(), '2026-12-14T07:00:00+08:00')
        for map_id in MAPS:
            for when, expected in BOUNDARIES:
                with self.subTest(map_id=map_id, when=when):
                    self.assertEqual(self.server.getGameEditionFromTime(map_id, when), expected)

    def test_battle_persists_map_id_version_and_all_boundary_cases(self):
        for map_id, map_name in MAPS.items():
            for when, expected in BOUNDARIES:
                with self.subTest(map_id=map_id, when=when):
                    response = self.server.receiveBattle(self.battle(map_name, when), self.cursor)
                    self.assertEqual(response['result'], 'success')
                    row = self.cursor.inserted('ActorStat')
                    self.assertEqual((row[3], row[4], row[9], row[12]),
                                     (map_id, '8.16.0', str(when), expected))
        self.writer.assert_any_call('database/ActorStat/battle-test-hash', 'w', encoding='utf-8')
        self.assertTrue(self.writer().write.called)

    def test_old_battle_without_begin_time_uses_default(self):
        payload = self.battle()
        del payload['begintime']
        response = self.server.receiveBattle(payload, self.cursor)
        self.assertEqual(response['result'], 'success')
        row = self.cursor.inserted('ActorStat')
        self.assertEqual((row[9], row[12]), ('0', '160'))

    def test_combined_old_client_uses_fight_start_not_submission_or_embedded_edition(self):
        entry = {"num": 1, "value": json.dumps([0] * 101)}
        self.server.app.percent_data = {"lingsu-835-史朝义-stat-score-161": entry}
        for name in (835, "835", MAPS["835"], "25人普通洛陽之戰"):
            for started, edition, rank in ((FIRST_NERF - 1, "161", 100), (FIRST_NERF, "162", -1)):
                with self.subTest(name=name, started=started):
                    battle = self.battle(name, started)
                    replay = self.replay(name, started)
                    for data in (battle, replay):
                        data["gameEdition"] = "161" if edition == "162" else "162"
                    payload = {"data": [{"type": "battle", "id": 1, "data": battle},
                                        {"type": "replay", "id": 2, "data": replay}]}
                    response = self.client.post("/uploadCombinedData", data={"jdata": json.dumps(payload)}).get_json()
                    self.assertEqual(response["status"], "success")
                    self.assertEqual(self.cursor.inserted("ActorStat")[12], edition)
                    self.assertEqual(self.cursor.inserted("ReplayProStat")[31], edition)
                    self.assertEqual(response["data"][1]["scoreRank"], rank)

    def test_implicit_query_stage_and_explicit_history(self):
        routes = ("/getRank", "/getSinglePlayer", "/getMultiPlayer", "/getHoFRank")
        with patch.object(self.cursor, "execute", wraps=self.cursor.execute) as execute:
            for route in routes:
                for when, requested, expected in ((FIRST_NERF - 1, None, "161"), (FIRST_NERF, None, "162"),
                                                  (FIRST_NERF, "161", "161"), (FIRST_NERF, "all", None)):
                    with self.subTest(route=route, when=when, requested=requested), \
                            patch.object(self.server.time, "time", return_value=when):
                        args = dict(map="836", id="p", ids="p", boss="史朝义", occ="lingsu")
                        if route == "/getHoFRank":
                            args["orderby"] = "speedrun"
                        if requested:
                            args["gameEdition"] = requested
                        self.assertEqual(self.client.get(route, query_string=args).get_json()["available"], 1)
                        sql, params = execute.call_args.args
                        self.assertEqual("gameEdition=%s" in sql, expected is not None)
                        if expected:
                            self.assertEqual(params[-1], expected)
            self.client.get("/getRank", query_string=dict(map="794", boss="阿史那承庆", occ="lingsu"))
            self.assertNotIn("gameEdition=%s", execute.call_args.args[0])

    def test_xinfa_defaults_to_new_stage_without_falling_back_to_old_distribution(self):
        entry = {"num": 4, "value": json.dumps([10] * 101)}
        self.server.app.percent_data = {"lingsu-836-史朝义-general-rdps-161": entry}
        args = dict(map="836", boss="史朝义", orderby="rdps")
        with patch.object(self.server.time, "time", return_value=FIRST_NERF):
            self.assertEqual(self.client.get("/getXinfaRank", query_string=args).get_json()["result"], [])
            self.server.app.percent_data["lingsu-836-史朝义-general-rdps-162"] = dict(entry, num=2)
            new, = self.client.get("/getXinfaRank", query_string=args).get_json()["result"]
            old, = self.client.get("/getXinfaRank", query_string=dict(args, gameEdition="161")).get_json()["result"]
        self.assertEqual((new["num"], old["num"]), (2, 4))

    def test_replay_persists_map_name_version_and_all_boundary_cases(self):
        for map_id, map_name in MAPS.items():
            for when, expected in BOUNDARIES:
                with self.subTest(map_id=map_id, when=when):
                    response = self.server.receiveReplay(self.replay(map_name, when), self.cursor)
                    self.assertEqual(response['result'], 'success')
                    row = self.cursor.inserted('ReplayProStat')
                    self.assertEqual((row[5], row[10], row[14], row[31]),
                                     (map_name, '8.16.0', str(when), expected))
                    self.assertEqual(int(row[11]), self.server.parseEdition('8.16.0'))
        self.writer.assert_any_call('database/ReplayProStat/101', 'w', encoding='utf-8')

    def test_all_three_upload_routes_commit_and_close(self):
        payloads = [('/uploadActorData', self.battle(), 'result'),
                    ('/uploadReplayPro', self.replay(), 'result'),
                    ('/uploadCombinedData', {'data': [
                        {'type': 'battle', 'id': 0, 'data': self.battle()},
                        {'type': 'replay', 'id': 1, 'data': self.replay()}]}, 'status')]
        for route, payload, status in payloads:
            with self.subTest(route=route):
                self.db.reset_mock()
                response = self.client.post(route, data={'jdata': json.dumps(payload)})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()[status], 'success')
                self.db.commit.assert_called_once_with()
                self.db.rollback.assert_not_called()
                self.db.close.assert_called_once_with()

    def test_all_three_upload_routes_rollback_and_close_on_sql_failure(self):
        cases = [('/uploadActorData', self.battle(), 'INSERT INTO ActorStat', 'result'),
                 ('/uploadReplayPro', self.replay(), 'INSERT INTO ReplayProStat', 'result'),
                 ('/uploadCombinedData', {'data': [
                     {'type': 'battle', 'id': 0, 'data': self.battle()},
                     {'type': 'replay', 'id': 1, 'data': self.replay()}]}, 'INSERT INTO ReplayProStat', 'status')]
        for route, payload, failure, status in cases:
            with self.subTest(route=route):
                self.db.reset_mock()
                self.cursor.fail_on = failure
                with patch.object(self.server.traceback, 'print_exc'):
                    response = self.client.post(route, data={'jdata': json.dumps(payload)})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.get_json()[status], 'fail')
                self.db.commit.assert_not_called()
                self.db.rollback.assert_called_once_with()
                self.db.close.assert_called_once_with()

    def test_combined_success_keeps_response_ids_and_both_insertions(self):
        response = self.client.post('/uploadCombinedData', data={'jdata': json.dumps({'data': [
            {'type': 'battle', 'id': 41, 'data': self.battle()},
            {'type': 'replay', 'id': 42, 'data': self.replay()}]})}).get_json()
        self.assertEqual(response['status'], 'success')
        self.assertEqual([row['id'] for row in response['data']], [41, 42])
        self.assertEqual(self.cursor.inserted('ActorStat')[3], '835')
        self.assertEqual(self.cursor.inserted('ReplayProStat')[5], MAPS['835'])
        self.db.commit.assert_called_once_with()

    def test_map_and_edition_endpoints_expose_collection_periods(self):
        maps = self.client.get('/getMaps').get_json()['result']
        for map_id, map_name in MAPS.items():
            self.assertEqual(maps[map_id]['name'], map_name)
            for when, expected in BOUNDARIES:
                with self.subTest(map_id=map_id, when=when), patch.object(self.server.time, 'time', return_value=when):
                    data = self.client.get('/getGameEditionFromMap', query_string={'map': map_name}).get_json()
                    self.assertEqual(data['available'], 1)
                    self.assertEqual(set(data['result']), {'160', '161', '162'})
                    self.assertEqual(str(data['current']), expected)
                    self.assertEqual(data['ranges']['160'], [[0, INITIAL]])
                    self.assertEqual(data['ranges']['161'], [[INITIAL, FIRST_NERF]])
                    self.assertEqual(data['ranges']['162'][0][0], FIRST_NERF)
                    self.assertEqual(data['timezone'], 'UTC+08:00')

    def test_announcement_returns_current_release_metadata(self):
        from Constants import ANNOUNCEMENT, EDITION

        download = 'https://example.invalid/j3jz.exe'
        published = [('version', EDITION), ('announcement', ANNOUNCEMENT),
                     ('updateurl', download), ('rateEdition', '0')]
        with patch.object(self.cursor, 'fetchall', return_value=published):
            for client_version in ('8.16.8', EDITION):
                with self.subTest(client_version=client_version):
                    self.db.close.reset_mock()
                    response = self.client.get('/getAnnouncement', query_string={'edition': client_version}).get_json()
                    self.assertEqual((response['version'], response['announcement'], response['url']),
                                     (EDITION, ANNOUNCEMENT, download))
                    self.db.close.assert_called_once_with()

    def test_announcement_write_requires_a_direct_maintenance_connection(self):
        for peer, headers in [('203.0.113.9', {}), ('127.0.0.1', {'X-Real-IP': '127.0.0.1'}),
                              ('::1', {'X-Forwarded-Proto': 'https'}), ('127.0.0.1', {'Origin': 'null'})]:
            with self.subTest(peer=peer, headers=headers):
                response = self.client.post('/setAnnouncement', headers=headers,
                                            environ_overrides={'REMOTE_ADDR': peer})
                self.assertEqual(response.status_code, 403)
        self.db.commit.assert_not_called()
        fields = dict(version='9.0.0', announcement='警长 "9.0"', updateurl='https://example.invalid/9.exe')
        with patch.object(self.cursor, 'execute', wraps=self.cursor.execute) as execute:
            response = self.client.post('/setAnnouncement', data={'jdata': json.dumps(fields)})
            self.assertEqual(response.get_json(), {'result': 'success'})
            execute.assert_any_call('INSERT INTO PreloadInfo VALUES (%s, %s)', ('announcement', fields['announcement']))
        self.db.commit.assert_called_once_with()

    def test_discovery_and_download_recover_after_missed_cache_refresh(self):
        announcement = [('version', '8.16.8'), ('updateurl', 'url'), ('rateEdition', '42')]
        key = 'lingsu-835-史朝义-stat-rdps-161'
        fresh = [('42', key, 1, '[0]')]
        with patch.object(self.cursor, 'fetchall', side_effect=[announcement, fresh]):
            result = self.client.get('/getAnnouncement', query_string={'edition': '8.16.8'}).get_json()
        self.assertEqual(result['rateEdition'], '42')
        self.assertEqual(self.server.app.percent_data[key]['num'], 1)
        # The request can reach a different worker that missed the same notification.
        self.server.app.percent_data = self.server._Percentiles('41')
        with patch.object(self.cursor, 'fetchone', return_value=('42',), create=True), \
                patch.object(self.cursor, 'fetchall', return_value=fresh):
            downloaded = self.client.get('/getPercentInfo').get_json()
        self.assertEqual(downloaded, {'result': 'success', 'rateEdition': '42',
                                      'data': {key: {'num': 1, 'value': '[0]'}}})
        with patch.object(self.cursor, 'fetchall', return_value=[('41', 'old', 1, '[0]')]):
            self.client.get('/refreshRateData')
        self.assertEqual(self.server.app.percent_data.edition, '42')
        self.assertIn(key, self.server.app.percent_data)

    def test_legacy_html_replay_uses_its_edition_and_handles_unavailable_records(self):
        player = "小'雨 & 风"
        # Historical skill payloads have no delaySamples field.
        replay = {"overall": {"playerID": player, "map": MAPS["835"], "boss": "史朝义"},
                  "skill": {"cast": {"delay": 50}, "unused": {"delay": 0}}}
        self.server.app.percent_data = {"lingsu-835-史朝义-cast-delay-161": {
            "num": 2, "value": json.dumps(list(range(-100, 1)))}}
        for identifier, params in (("42", (42, "42", 42)), ("abc123", ("abc123",))):
            with self.subTest(identifier=identifier), patch.object(self.cursor, "execute") as query, \
                    patch.object(self.cursor, "fetchall", return_value=[(42, 1, "lingsu", "161")]), \
                    patch.object(self.server, "open", mock_open(read_data=json.dumps(replay))):
                response = self.client.get("/showReplayPro.html", query_string={"id": identifier})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "text/html")
            self.assertIn('href="https://jx3healingcodex.moeheart.cn/chapters/rhps-and-thps"', response.get_data(as_text=True))
            self.assertEqual(query.call_args.args[1], params)
            page = response.get_data(as_text=True)
            data = json.loads(re.search(r"const resObj = (.*);", page)[1])
            ranks = json.loads(re.search(r"const rankObj = (.*);", page)[1])
            self.assertEqual(data["overall"]["playerID"], player)
            self.assertEqual(ranks["cast"]["delay"], {"num": 2, "percent": 50})
            self.assertEqual(ranks["unused"]["delay"], {"num": 0, "percent": -1})
        for rows, expected in (([], "结果未找到."), ([(42, 0, "lingsu", "161")], "数据未公开."),
                               ([(42, 1, "unknown", "161")], "不支持的心法，请等待之后的版本更新.")):
            with self.subTest(rows=rows), patch.object(self.cursor, "fetchall", return_value=rows):
                result = self.client.get("/showReplayPro.html", query_string={"id": "42"})
            self.assertEqual(result.get_json(), {"text": expected})
        self.writer.assert_not_called()

    def test_inflight_replay_batch_and_xinfa_comparison_keep_one_generation(self):
        app = self.server.app

        class SwappingSnapshot(dict):
            def get(self, key, default=None):
                app.percent_data = {}
                return super().get(key, default)

        entry = {"num": 2, "value": json.dumps([0] * 101)}
        records = [self.replay(when=INITIAL), self.replay(when=INITIAL + 1)]
        records[1]["hash"] = "second-replay"
        app.percent_data = SwappingSnapshot({
            f"lingsu-835-史朝义-stat-{metric}-161": entry for metric in self.server.RANK_ID
        })
        batch = {"data": [{"type": "replay", "id": i, "data": item} for i, item in enumerate(records)]}
        result = self.client.post("/uploadCombinedData", data={"jdata": json.dumps(batch)}).get_json()
        self.assertEqual(result["status"], "success")
        self.assertEqual([row["scoreRank"] for row in result["data"]], [100, 100])
        inserted = self.cursor.inserted("ReplayProStat")
        self.assertEqual({int(inserted[index]) for index in self.server.RANK_ID.values()}, {100})

        with patch.object(self.server, "OCC_PINYIN_DICT", {"1": "first", "2": "second"}):
            app.percent_data = SwappingSnapshot({
                f"{occ}-835-史朝义-general-rdps-161": entry for occ in ("first", "second")
            })
            result = self.client.get("/getXinfaRank", query_string={
                "map": MAPS["835"], "boss": "史朝义", "orderby": "rdps", "gameEdition": "161"
            }).get_json()
        self.assertEqual([row["name"] for row in result["result"]], ["first", "second"])

    def test_rank_aggregation_keeps_game_editions_and_difficulties_separate(self):
        data = self.replay()['statistics']
        records = []
        for map_id in ('835', '836'):
            for edition in ('160', '161', '162'):
                row = [0] * 32
                row[0:4] = ['测试服', '测试侠士', 'lingsu', 95]
                row[5:9] = [MAPS[map_id], '史朝义', 'rank-hash', 101]
                row[10:12] = ['8.16.0', self.server.parseEdition('8.16.0')]
                row[22] = data['skill']['general']['rdps']
                row[31] = edition
                records.append(row)
        with patch.object(self.rank, 'open', mock_open(read_data=json.dumps(data)), create=True):
            ranks = self.rank.getAllStat(records)
        for map_id in ('835', '836'):
            for edition in ('160', '161', '162'):
                self.assertEqual(ranks['lingsu-%s-史朝义-general-rdps-%s' % (map_id, edition)], [2200])
        # Existing rules collect ten-player runs but do not rank them with 25-player runs.
        row = list(records[0])
        row[5] = MAPS['828']
        with patch.object(self.rank, 'open', mock_open(read_data=json.dumps(data)), create=True):
            self.assertEqual(self.rank.getSingleStat(row), {})

    def test_cangsheng_rank_list_excludes_pre_816_client(self):
        records = []
        for index, edition in enumerate(('8.15.5', '8.16.0')):
            row = [0] * 32
            row[0:4] = ['测试服', '旧版侠士' if index == 0 else '新版侠士', 'lingsu', 100 - index]
            row[5:9] = [MAPS['835'], '史朝义', 'rank-%d' % index, 101 + index]
            row[10:12] = [edition, self.server.parseEdition(edition)]
            row[16] = 'battle-test-hash'
            row[30:32] = [1, '160']
            records.append(row)
        # These version-policy fixtures have no physical replay files.
        with patch.object(self.cursor, 'fetchall', return_value=records), patch.object(self.server, 'load_record_quality', return_value=self.server.get_record_quality({})):
            response = self.client.get('/getRank', query_string={
                'map': MAPS['835'], 'boss': '史朝义', 'occ': 'lingsu', 'gameEdition': '160'}).get_json()
        self.assertEqual(response['available'], 1)
        self.assertEqual([row['edition'] for row in response['result']['table']], ['8.16.0'])
        self.assertEqual(response['result']['table'][0]['id'], '新版侠士')
        self.db.close.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
