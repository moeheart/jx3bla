"""Regression coverage for Qt navigation, quality eligibility, privacy, and editable battle records."""
import os
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

try:
    from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QPushButton, QTableView
except ImportError:
    QApplication = None
else:
    from window.QtResults import BattleView


def cells(table):
    model = table.model()
    return [[model.data(model.index(r, c)) for c in range(model.columnCount())]
            for r in range(model.rowCount())]


def fixture(mask=False):
    player = '花间甲'
    healer = '云裳乙'
    skill = {'general': {'rdps': 102}, 'hxpy': {'num': 5, 'delay': 0}}
    team = [{'name': player, 'occ': '2d', 'damage': 900}]
    percent = {'percent': 0, 'num': 3}
    result = {'overall': {'playerID': healer, 'mask': 0}, 'skill': skill,
              'dps': {'table': team}, 'qixue': {'available': 1, '1': '甲穴', '3': '丙穴'},
              'equip': {'available': 1, 'score': 42000, 'raw': '1,2,3'},
              'review': {'score': 90, 'content': [
                  {'code': 1, 'status': 3, 'rate': 0, 'num': 1, 'duration': 6}]}}
    players = {healer: {'occ': '5h', 'result': result, 'rank': {'general': {'rdps': percent},'healer': {'rhps': percent}}},
               player: {'occ': '2d', 'result': {'skill': {'general': {'rdps': 900}}}}}
    row = {'name': healer, 'occ': '5h', 'score': 90, 'scoreRank': 0, 'scoreRankNum': 3,
           'rdps': 102, 'ndps': 50, 'hps': 300, 'battle': {'swordActivations': 2}}
    tracker = {'rhps': {'player': {'123': {'name': healer, 'occ': '5h', 'hps': 300, 'sum': 3000,
                'namedSkill': {'回雪': {'num': 4, 'sum': 3000, 'percent': 1}},
                'namedTarget': {player: {'num': 4, 'sum': 3000, 'percent': 1}}}}}}
    return SimpleNamespace(statDict=[row, {'name': player, 'occ': '2d', 'rdps': 900}],
                           displayRanks={healer: {'scope': 'logs', 'metric': 'thps',
                                                  'percent': 0, 'num': 3}},
                           occResult=players, detail={'boss': '史朝义', 'map': '洛阳之战', 'win': 1,
                           'mechanicEvents': [{'time': 10500, 'player': player, 'mechanic': '拾取碎片'}]},
                           startTime=10000, finalTime=20000, potList=[[player, '2d', 1, '史朝义',
                           '机制失误', [f'{healer}观察'], 0]], combatTracker=tracker, mask=mask)


@unittest.skipUnless(QApplication, 'PySide6 is required for Qt desktop tests')
class BattleViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not QApplication.instance():
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def view(self, actor, **options):
        view = BattleView(actor, **options)
        self.addCleanup(view.deleteLater)
        return view

    def test_sword_selector_filters_both_metrics_and_keeps_the_healers_masked_name(self):
        actor = fixture(mask=True)
        actor.detail['boss'] = '田承嗣'
        name = '云裳乙'
        sword_name = f'*{name}（剑1）'
        axis = actor.combatTracker['rhps']
        axis['displayPlayers'] = {'s1': {'name': sword_name, 'occ': '5h', 'hps': 800, 'sum': 3200,
                                         'adjustedTime': 4000, 'sourcePlayer': '123', 'swordTarget': '99',
                                         'startTime': 11200, 'endTime': 15200,
                                         'namedSkill': {'剑上治疗': {'num': 1, 'sum': 3200, 'percent': 1}},
                                         'namedTarget': {'花间甲': {'num': 1, 'sum': 3200, 'percent': 1}}}}
        actor.combatTracker['thps'] = dict(axis, status='available', halfLifeSeconds=10, share=.2,
                                           effectiveTime=10000, displayPlayers={'s1': dict(
                                               axis['displayPlayers']['s1'], hps=700, sum=2800,
                                               channels={'healBoost': 2800}, rawChannels={'healBoost': 3000})})
        report = actor.occResult[name]['result']
        actor.playerNames = {'123': name, '99': '花间甲'}
        report['overall']['mask'] = 1
        report['healer'] = {'table': [{'name': name, 'hps': 45, 'rhps': 300},
                                      {'name': sword_name, 'rhps': 800, 'thps': 700, 'sourceName': name}]}
        view = self.view(actor, mask=True)
        alias = view._redact(name)
        self.assertEqual(len(cells(view.team_table)), 2)
        self.assertNotIn(sword_name, view.display_ranks)
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('rhps'))
        self.assertEqual([row[0] for row in cells(view.combat_table)], [alias])
        self.assertFalse(view.combat_swords.isHidden())
        self.assertTrue(view.combat_swords.group.button(2).isHidden())
        view.combat_swords.group.button(1).click()
        rows = cells(view.combat_table)
        self.assertEqual([row[0] for row in rows], [alias])
        self.assertEqual(rows[0][2:], ['800', '3200', '0:04'])
        view.combat_table.selectRow(0)
        self.assertIn(f"承剑者 {view._redact('花间甲')} · 0:01–0:05", view.combat_detail_for.text())
        self.assertEqual(cells(view.combat_skill)[0][:3], ['剑上治疗', '1', '3200'])
        self.assertEqual(cells(view.combat_targets)[0][0], view._redact('花间甲'))
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('thps'))
        self.assertEqual(cells(view.combat_table)[0][2:], ['700', '2800', '0:04'])
        self.assertEqual(cells(view.combat_targets), [['受疗增益', '3000', '2800']])
        view.combat_swords.group.button(0).click()
        self.assertEqual(cells(view.combat_table)[0][2:], ['300', '3000', '0:10'])
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('hps'))
        self.assertTrue(view.combat_swords.isHidden())
        view.open_player(name)
        self.assertEqual(cells(view.support_table), [[alias, '300', '45']])
        view.support_swords.group.button(1).click()
        self.assertEqual(cells(view.support_table), [[alias, '800', '700']])
        self.assertEqual(list(axis['player']), ['123'])

    def test_second_sword_without_first_and_historical_or_unrelated_fight_have_no_ghost_rows(self):
        actor = fixture()
        actor.detail['boss'] = '田承嗣'
        rows = actor.combatTracker['rhps']['player']
        rows['environment'] = dict(name='*团队增益', hps=20)
        rows['s2'] = dict(name='*云裳乙（剑2）', hps=800, swordNumber=2,
                          swordTarget='123', swordStartEvidence='pressure')
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('rhps'))
        self.assertTrue(view.combat_swords.group.button(1).isHidden())
        self.assertEqual([r[0] for r in cells(view.combat_table)], ['云裳乙', '*团队增益'])
        view.combat_swords.group.button(2).click()
        self.assertEqual([r[0] for r in cells(view.combat_table)], ['云裳乙'])
        self.assertIn('起点按首次压剑受伤推定', view.combat_detail_for.text())
        actor.detail['boss'] = '史朝义'
        other = self.view(actor)
        other.tabs.setCurrentIndex(2)
        other.combat_selector.setCurrentIndex(other.combat_selector.findData('rhps'))
        self.assertTrue(other.combat_swords.isHidden())
        self.assertEqual([r[0] for r in cells(other.combat_table)], ['云裳乙', '*团队增益'])

    def test_team_gear_hides_empty_categories_including_saved_reports(self):
        actor = fixture()
        actor.statDict[0]['equip'] = {'score': 22780, 'sketch': '无套装，5白字，3黄字'}
        actor.statDict[1]['equip'] = {'sketch': '无套装，0白字，0黄字'}
        first, second = cells(self.view(actor).team_table)
        self.assertEqual(first[7:9], ['未记录装分', '—'])
        self.assertEqual(second[7:9], ['22780', '5白字，3黄字'])
        actor.statDict[0]['equip']['sketch'] = '4件套，0白字，0黄字，大橙武'
        self.assertEqual(cells(self.view(actor).team_table)[1][8], '4件套，大橙武')

    def test_axis_healing_shows_configured_channels_and_distinguishes_missing_results(self):
        actor = fixture()
        old = self.view(actor)
        old.tabs.setCurrentIndex(2)
        self.assertEqual(old.combat_selector.findData('thps'), -1)
        actor.combatTracker['thps'] = {'status': 'unconfigured', 'player': {}}
        unavailable = self.view(actor)
        unavailable.tabs.setCurrentIndex(2)
        unavailable.combat_selector.setCurrentIndex(unavailable.combat_selector.findData('thps'))
        self.assertEqual(cells(unavailable.combat_table), [])
        self.assertIn('尚未配置', unavailable.marginal_note.text())

        axis = {'name': '云裳乙', 'occ': '5h', 'hps': 1.5, 'sum': 15,
                'rawChannels': {'ordinary': 24, 'shield': 0, 'mitigation': 8, 'debt': 2},
                'channels': {'ordinary': 10, 'shield': 0, 'mitigation': 4, 'debt': 1}}
        actor.combatTracker['thps'] = {'status': 'available', 'player': {'123': axis},
                                       'effectiveTime': 10000, 'halfLifeSeconds': 22, 'share': .2}
        actor.combatTracker['thpsCustom'] = {**actor.combatTracker['thps'], 'halfLifeSeconds': 15.5, 'share': 1}
        actor.statDict[0]['thps'] = 1
        actor.occResult['云裳乙']['result']['healer'] = {
            'table': [{'name': '云裳乙', 'thps': 1, 'rhps': 300}], 'thps': axis,
            'thpsCustom': {**axis, 'halfLifeSeconds': 15.5, 'share': 1}}
        view = self.view(actor)
        from PySide6.QtCore import Qt
        model = view.team_table.model()
        headers = [model.headerData(i, Qt.Orientation.Horizontal) for i in range(model.columnCount())]
        self.assertEqual(headers[:7], ['玩家', '心法', 'rDPS', 'nDPS', 'rHPS', 'tHPS', '心法百分位'])
        self.assertNotIn('HPS', headers)
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('thps'))
        self.assertEqual(cells(view.combat_table)[0][-2:], ['15', '0:10'])
        self.assertIn('22 秒', view.marginal_note.text())
        self.assertEqual(cells(view.combat_targets), [
            ['普通回血', '24', '10'], ['护盾吸收', '0', '0'], ['减伤', '8', '4'], ['清除治疗吸收', '2', '1']])
        self.assertEqual(cells(view.combat_skill), [])
        axis['namedSkill'] = {'春泥护花（减伤）': {'sum': 4, 'num': 1, 'percent': 4/15}}
        axis['rawChannels']['ziku'], axis['channels']['ziku'] = -6, -2
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('thpsCustom'))
        self.assertEqual(cells(view.combat_targets)[-1], ['自苦（负治疗）', '-6', '-2'])
        self.assertEqual(view.combat_selector.itemText(view.combat_selector.findData('hps')), '面板HPS')
        self.assertEqual(cells(view.combat_skill)[0], ['春泥护花（减伤）', '1', '4', '27%'])
        self.assertEqual(view.combat_selector.findData('ahps'), -1)
        self.assertEqual(view.combat_selector.findData('chps'), -1)
        self.assertIn('15.5 秒', view.marginal_note.text())
        self.assertIn('仅展示', view.marginal_note.text())
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('rhps'))
        self.assertEqual(view.combat_skill_title.text(), '技能明细')
        view.open_player('云裳乙')
        self.assertIn('tHPS', [label.text() for label in view.personal_dashboard.findChildren(QLabel)])
        self.assertTrue(any('自定义 tHPS' in label.text() and '份额 1' in label.text()
                            for label in view.personal_dashboard.findChildren(QLabel)))

    def test_axis_channels_include_signed_direct_loss_once_in_team_and_personal_views(self):
        from PySide6.QtWidgets import QComboBox
        actor = fixture()
        points = {'ordinary': 100, 'shield': 15, 'mitigation': 12, 'debt': 8, 'ziku': -20,
                  'zikuExpiry': 3, 'maxHpLoss': -4, 'directHpLoss': -7, 'healBoost': 5}
        raw = {key: 2 * amount for key, amount in points.items()}
        axis = dict(name='云裳乙', occ='5h', sum=sum(points.values()), hps=sum(points.values()) / 10,
                    rawChannels=raw, channels=points)
        actor.combatTracker['thps'] = dict(status='available', player={'123': axis},
                                           halfLifeSeconds=10, share=.2, effectiveTime=10000)
        actor.occResult['云裳乙']['result']['healer'] = {'thps': axis}
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('thps'))
        rows = cells(view.combat_targets)
        self.assertCountEqual([row[0] for row in rows],
                              ['普通回血', '护盾吸收', '减伤', '清除治疗吸收', '自苦（负治疗）',
                               '自苦（自然消失）', '上限回落截血', '直接扣血', '受疗增益'])
        self.assertIn(['直接扣血', '-14', '-7'], rows)
        self.assertEqual(sum(int(row[1]) for row in rows), sum(raw.values()))
        self.assertEqual(sum(int(row[2]) for row in rows), axis['sum'])
        view.open_player('云裳乙')
        selector = view.support_table.parentWidget().findChild(QComboBox)
        selector.setCurrentText('标准 tHPS 渠道')
        self.assertEqual(cells(view.support_table), rows)

    def test_marginal_removal_and_candidate_swap_tables(self):
        actor = fixture(mask=True)
        benchmark_loss = 20 * (1 / 22 + 11 / 30) / 2
        marginal = {
            'status': 'estimated', 'teamDps': 60, 'benchmarkDps': 20, 'multiplier': 1.2,
            'templateCount': 2, 'templatePlayers': ['234', '345'], 'timeline': [[0, [['123', 8]]]],
            'players': {
                '123': {'name': '云裳乙', 'occ': '5h', 'innerDps': 20, 'outerDps': 20 + benchmark_loss,
                        'swapDps': -benchmark_loss, 'directDps': 8, 'supportDps': 12,
                        'benchmarkSupportDps': benchmark_loss,
                        'directSkills': [{'id': 'hit', 'name': '江海凝光', 'dps': 8}],
                        'effects': [{'id': 'buff', 'name': '破风', 'dps': 12}],
                        'supportDetails': [{'effect': 'buff', 'recipient': '234', 'skill': 'tick',
                                            'skillName': '商阳指', 'dps': 1},
                                           {'effect': 'buff', 'recipient': '345', 'skill': 'sun',
                                            'skillName': '阳明指', 'dps': 11}]},
                '234': {'name': '花间甲', 'occ': '2d', 'innerDps': 22, 'outerDps': 22, 'swapDps': -2,
                        'directDps': 22, 'supportDps': 0, 'benchmarkSupportDps': 0,
                        'templateDps': 22, 'templateLossDps': {'123': 1}},
                '345': {'name': '花间丙', 'occ': '2d', 'innerDps': 30, 'outerDps': 30, 'swapDps': -10,
                        'directDps': 30, 'supportDps': 0, 'benchmarkSupportDps': 0,
                        'templateDps': 30, 'templateLossDps': {'123': 11}},
            },
        }
        actor.combatTracker['marginal'] = marginal
        view = self.view(actor, mask=True)
        view.tabs.setCurrentIndex(2)
        selector = view.combat_selector
        self.assertEqual(selector.currentData(), 'rdps')
        selector.setCurrentIndex(selector.findData('innerDps'))
        self.assertIn('估算', view.marginal_note.text())
        self.assertEqual([r[2] for r in cells(view.combat_table)], ['20.00', '22.00', '30.00'])
        view.marginal_order.setCurrentIndex(1)
        self.assertEqual([r[2] for r in cells(view.combat_table)], ['30.00', '22.00', '20.00'])
        view.marginal_order.setCurrentIndex(0)
        self.assertEqual([r[0] for r in cells(view.combat_skill)], ['破风', '江海凝光'])
        self.assertEqual(cells(view.combat_targets),
                         [[view.aliases['花间丙'], '阳明指', '11.00'], [view.aliases['花间甲'], '商阳指', '1.00']])
        with patch('window.QtMarginalInterval.show_interval') as dialog:
            view.interval_button.click()
            dialog.assert_called_once_with(view, marginal)
        selector.setCurrentIndex(selector.findData('outerDps'))
        self.assertIn('旧版', view.candidate_selector.itemText(0))
        self.assertIn('旧版团均候补 20.00 DPS', view.marginal_note.text())
        self.assertEqual([r[4:] for r in cells(view.combat_table)],
                         [['22.00', '-2.00'], ['24.12', '-4.12'], ['30.00', '-10.00']])
        view.combat_table.selectRow(1)
        self.assertIn(['候补从该队员获得的增益', '候补受益', '4.12', '17.1%'], cells(view.combat_skill))
        self.assertNotIn('花间甲', view.candidate_selector.itemText(1))
        view.candidate_selector.setCurrentIndex(1)
        self.assertEqual(cells(view.combat_table)[0][2:], ['20.00', '1.00', '21.00', '+1.00'])
        selector.setCurrentIndex(selector.findData('rhps'))
        self.assertEqual(cells(view.combat_table)[0][2], '300')

    def test_active_dps_role_mean_keeps_zero_damage_seats_and_supporting_donors(self):
        actor = fixture()
        marginal = {
            'benchmarkModel': 'active_dps_role_mean', 'benchmarkDps': 30, 'teamDps': 70,
            'templateCount': 2, 'activeDpsCount': 2, 'dpsRoleCount': 3, 'templatePlayers': ['234', '345'],
            'players': {
                '123': {'name': '云裳乙', 'occ': '5h', 'innerDps': 16, 'outerDps': 19,
                        'benchmarkSupportDps': 3, 'swapDps': 11},
                '234': {'name': '花间甲', 'occ': '2d', 'innerDps': 43, 'outerDps': 43, 'swapDps': -13,
                        'directDps': 40, 'supportDps': 3, 'benchmarkSupportDps': 0,
                        'templateDps': 40, 'templateLossDps': {'123': 6}},
                '345': {'name': '花间丙', 'occ': '2d', 'innerDps': 20, 'outerDps': 20, 'swapDps': 10,
                        'benchmarkSupportDps': 0, 'templateDps': 20, 'templateLossDps': {}},
                '456': {'name': '未出手', 'occ': '2d', 'innerDps': 0, 'outerDps': 0, 'swapDps': 30,
                        'benchmarkSupportDps': 0},
            },
        }
        actor.combatTracker['marginal'] = marginal
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('outerDps'))
        self.assertEqual(view.candidate_selector.itemText(0), '参战输出均值')
        self.assertIn('参战输出均值 30.00 DPS（可用 2/2 名参战输出）', view.marginal_note.text())
        self.assertIn('全程无可复制个人输出 1 人', view.marginal_note.text())
        self.assertEqual(view.candidate_selector.findData('456'), -1)
        self.assertEqual(cells(view.combat_table)[0][0], '未出手')
        self.assertEqual(cells(view.combat_table)[1][2:], ['16.00', '3.00', '19.00', '+11.00'])
        view.candidate_selector.setCurrentIndex(view.candidate_selector.findData('234'))
        self.assertEqual(cells(view.combat_table)[2][2:], ['16.00', '6.00', '22.00', '+18.00'])
        view.candidate_selector.setCurrentIndex(view.candidate_selector.findData('345'))
        self.assertEqual(cells(view.combat_table)[1][2:], ['16.00', '0.00', '16.00', '+4.00'])

        marginal.update(benchmarkDps=None, templateCount=1, templatePlayers=['234'],
                        missingTemplatePlayers=['345'], outerReason='一名输出缺少伤害模型。')
        for player in marginal['players'].values():
            player.update(outerDps=None, swapDps=None, benchmarkSupportDps=None)
        incomplete = self.view(actor)
        incomplete.tabs.setCurrentIndex(2)
        incomplete.combat_selector.setCurrentIndex(incomplete.combat_selector.findData('outerDps'))
        self.assertIn('参战输出均值 未计算（可用 1/2 名参战输出）', incomplete.marginal_note.text())
        self.assertIn(marginal['outerReason'], incomplete.marginal_note.text())
        self.assertEqual(incomplete.candidate_selector.findData('345'), -1)
        incomplete.candidate_selector.setCurrentIndex(incomplete.candidate_selector.findData('234'))
        self.assertNotIn(marginal['outerReason'], incomplete.marginal_note.text())
        self.assertEqual(cells(incomplete.combat_table)[2][2:], ['16.00', '6.00', '22.00', '+18.00'])

        marginal.update(benchmarkModel='dps_role_mean', benchmarkDps=20)
        older = self.view(actor)
        older.tabs.setCurrentIndex(2)
        older.combat_selector.setCurrentIndex(older.combat_selector.findData('outerDps'))
        self.assertIn('旧版·输出心法人均（含零输出）', older.candidate_selector.itemText(0))
        self.assertIn('旧版输出心法人均 20.00 DPS（含零输出）', older.marginal_note.text())

    def test_marginal_old_snapshot_and_absent_candidate(self):
        actor = fixture()
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('outerDps'))
        self.assertIn('未计算', view.marginal_note.text())
        self.assertFalse(view.interval_button.isEnabled())
        self.assertEqual(cells(view.combat_table), [])
        actor.combatTracker['marginal'] = {
            'status': 'supported', 'outerReason': '缺少有可复制伤害的纯输出技能轴。',
            'players': {'123': {'name': '云裳乙', 'occ': '5h', 'innerDps': 15}},
        }
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('outerDps'))
        self.assertIn('缺少有可复制伤害的纯输出技能轴', view.marginal_note.text())
        self.assertEqual(cells(view.combat_table)[0][2:], ['15.00', '—', '—', '—'])

    def test_team_to_dense_personal_view_with_rank_talents_and_search(self):
        view = self.view(fixture())
        from PySide6.QtCore import Qt
        self.assertIn('0%', cells(view.team_table)[1])
        self.assertIn('样本 3 人', view.team_table.model().index(1, 6).data(Qt.ItemDataRole.ToolTipRole))
        self.assertTrue(view.open_player('云裳乙'))
        self.assertFalse(view.open_player('未知'))
        self.assertIn('回雪飘摇', str(cells(view.skill_table)))
        labels = [label.text() for label in view.personal_dashboard.findChildren(QLabel)]
        self.assertTrue(any('甲穴,丙穴' in text for text in labels))
        self.assertFalse(any('评分' in text for text in labels))
        self.assertIn('42000', view.equipment_summary.text())
        self.assertEqual(view.player_selector.completer().filterMode(), Qt.MatchFlag.MatchContains)
        self.assertTrue(view.player_selector.isEditable())
        self.assertTrue(view.open_player('花间甲'))
        self.assertIn('装备', view.equipment_summary.text())

    def test_healers_first_and_generic_players_muted_but_searchable(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QPalette
        actor = fixture()
        actor.occResult['云裳乙']['result']['replay'] = {'normal': []}
        actor.occResult = dict(reversed(actor.occResult.items()))
        actor.statDict.append({'name': '无复盘', 'occ': '3t'})
        view = self.view(actor)
        view.tabs.setCurrentIndex(view.tabs.count() - 1)
        selector = view.player_selector
        self.assertEqual([selector.itemData(i) for i in range(selector.count())],
                         ['云裳乙', '花间甲', '无复盘'])
        muted = selector.palette().brush(QPalette.Disabled, QPalette.Text)
        self.assertEqual(selector.itemData(1, Qt.ForegroundRole), muted)
        self.assertFalse(selector.model().item(2).isEnabled())
        self.assertTrue(view.open_player('花间甲'))

    def test_legacy_team_rank_ignored_and_unavailable_gear_explained(self):
        actor = fixture()
        actor.playerNames = {'123': '云裳乙', '234': '花间甲'}
        actor.attributeStatus = {'status': 'estimated',
            'estimatedPlayers': {'234': {}},
            'missingEquipmentPlayers': {'234': {'hasEquipment': False, 'reason': 'missing_slots'}}}
        actor.displayRanks = {'云裳乙': {'metric': 'rhps', 'scope':'team', 'reference':True,
                                      'percent':25, 'num':4, 'cohort':'治疗'}}
        view = self.view(actor)
        self.assertIn('暂无线上样本', cells(view.team_table)[1])
        self.assertTrue(any('1/2 人资料齐全' in label.text() for label in view.findChildren(QLabel)))
        view.open_player('云裳乙')
        self.assertNotIn('估算', view.equipment_summary.text())
        view.open_player('花间甲')
        self.assertIn('本次未记录该玩家装备，属性采用估算',view.equipment_summary.text())
        incomplete = fixture()
        incomplete.attributeStatus = {'status':'incomplete', 'targetProfileUnavailable':True,
                                      'estimatedPlayers': {'234': {}}}
        for metric in ('rdps', 'mrdps', 'ndps'):
            incomplete.combatTracker[metric] = {
                'player': {'234': {'name': '花间甲', 'occ': '2d', 'dps': 900, 'sum': 9000}}}
        incomplete.displayRanks = {'花间甲': {'scope': 'logs', 'metric': 'rdps', 'basis': 'unavailable'}}
        other = self.view(incomplete)
        self.assertEqual(cells(other.team_table)[0][2], '—')
        self.assertIn('无法归因', cells(other.team_table)[0])
        other.tabs.setCurrentIndex(2)
        for metric in ('rdps', 'mrdps'):
            other.combat_selector.setCurrentIndex(other.combat_selector.findData(metric))
            self.assertEqual(cells(other.combat_table), [])
        other.combat_selector.setCurrentIndex(other.combat_selector.findData('ndps'))
        self.assertEqual(cells(other.combat_table)[0][0], '花间甲')

    def test_left_turn_skill_card_and_details_separate_casts_ticks_stacks_and_coverage(self):
        from PySide6.QtWidgets import QWidget, QVBoxLayout
        actor = fixture()
        skills = actor.occResult['云裳乙']['result']['skill']
        skills['hxpy'].update(num=2, ticks=7)
        skills['zxyz'] = {'allNum': 5, 'num': 532, 'cover': 46.4751, 'coverAll': .8287,
                          'stack': 57, 'HPS': 123, 'numPerSec': 1.91}
        view = self.view(actor)
        view.open_player('云裳乙')
        self.assertTrue(any(c[0].startswith('回雪飘摇 ×2\n7跳') for c in view.skill_table.model().cards))
        card, _, tooltip = next(c for c in view.skill_table.model().cards if c[0].startswith('左旋右转'))
        self.assertIn('左旋右转 ×5', card)
        self.assertIn('覆盖 82.87%', card)
        self.assertIn('全程平均层数  46.48', tooltip)
        details = QWidget()
        self.addCleanup(details.deleteLater)
        view._skills(QVBoxLayout(details))
        metrics = {r[1]: r[2] for r in cells(details.findChild(QTableView)) if r[0] == '左旋右转'}
        self.assertEqual(metrics['治疗结算次数'], '532')
        self.assertEqual(metrics['运功次数'], '5')
        self.assertEqual(metrics['覆盖率'], '82.87%')
        self.assertEqual(metrics['全程平均层数'], '46.48')
        self.assertEqual(metrics['队员记录平均层数'], '57')
        skills['zxyz'] = {'num': 532, 'cover': .25}
        old = self.view(actor)
        old.open_player('云裳乙')
        card = next(c[0] for c in old.skill_table.model().cards if c[0].startswith('左旋右转'))
        self.assertIn('全程平均层数 0.25', card)
        self.assertNotIn('×', card)
        self.assertNotIn('%', card)

    def test_stacking_healer_buff_cards_use_presence_for_coverage_and_preserve_rank_fields(self):
        from PySide6.QtWidgets import QWidget, QVBoxLayout
        actor = fixture()
        person = actor.occResult['云裳乙']
        for group in ('qiusu', 'zzm', 'piaohuang', 'xwgd'):
            person['result']['skill'][group] = {'cover': 94.5589, 'coverAll': .947, 'stack': 100}
            person['rank'][group] = {'cover': {'percent': 53, 'num': 21}, 'coverAll': {'percent': 82, 'num': 37}}
        view = self.view(actor)
        view.open_player('云裳乙')
        details = QWidget()
        self.addCleanup(details.deleteLater)
        view._skills(QVBoxLayout(details))
        table = cells(details.findChild(QTableView))
        for name in ('秋肃', '庄周梦', '飘黄', '仙王蛊鼎'):
            with self.subTest(name=name):
                card, _, tip = next(c for c in view.skill_table.model().cards if c[0].startswith(name))
                self.assertIn('覆盖 94.7%', card)
                self.assertIn('全程平均层数  94.56 · 线上第 53 百分位，样本 21 人', tip)
                self.assertIn('覆盖率  94.7% · 线上第 82 百分位，样本 37 人', tip)
                metrics = {r[1]: r[2] for r in table if r[0] == name}
                self.assertEqual(metrics, {'全程平均层数': '94.56', '覆盖率': '94.7%', '队员记录平均层数': '100'})

    def test_boost_source_table_displays_percentage_up_to_one_stack_and_stacks_above(self):
        from PySide6.QtCore import Qt
        actor = fixture()
        sources = {'零': 0, '半程': .5, '接近全程': .99999, '全程': 1, '多层': 1.25, '秋肃': 94.5589, '缺记录': -1}
        player = {'name': '花间甲', 'occ': '2d', 'dps': 900, 'sum': 9000,
                  'namedSource': {n: {'sum': 0, 'cover': v} for n, v in sources.items()}}
        player['namedSource']['短时百层'] = {'sum': 0, 'cover': .5, 'uptime': .005}
        actor.combatTracker['rdps'] = actor.combatTracker['mrdps'] = {'player': {'p': player}}
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)
        for metric in ('rdps', 'mrdps'):
            with self.subTest(metric=metric):
                view.combat_selector.setCurrentIndex(view.combat_selector.findData(metric))
                model = view.combat_targets.model()
                self.assertEqual(model.headerData(4, Qt.Orientation.Horizontal), '覆盖率 / 平均层数')
                self.assertEqual({r[0]: r[4] for r in cells(view.combat_targets)}, {
                    '零': '0%', '半程': '50%', '接近全程': '99.99%', '全程': '100%',
                    '多层': '1.25 层', '秋肃': '94.56 层', '缺记录': '—', '短时百层': '0.5%'})

    def test_personal_metric_hover_uses_each_recorded_group_and_original_field(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QWidget, QVBoxLayout
        actor = fixture()
        name = '云裳乙'
        person = actor.occResult[name]
        person['result']['skill'].update(zxyz={'cover': 4.5, 'coverAll': .6}, healer={'hps': 520})
        person['rank'].update(zxyz={'cover': {'percent': 0, 'num': 17},
                                    'coverAll': {'percent': 83, 'num': 22}},
                              healer={'hps': {'percent': 42, 'num': 13}},
                              hxpy={'delay': {'percent': 0, 'num': 0}})
        view = self.view(actor)
        view.open_player(name)
        numbers = view.personal_dashboard.findChildren(QLabel)
        self.assertIn('第 42 百分位，样本 13 人', next(item for item in numbers if item.text() == '520').toolTip())
        cards = view.skill_table.model().cards
        skill_tip = next(tip for title, _, tip in cards if title.startswith('左旋右转'))
        self.assertIn('全程平均层数  4.5 · 线上第 0 百分位，样本 17 人', skill_tip)
        self.assertIn('覆盖率  60% · 线上第 83 百分位，样本 22 人', skill_tip)
        self.assertNotIn('第 0 百分位', next(tip for title, _, tip in cards if title.startswith('回雪飘摇')))
        details = QWidget()
        self.addCleanup(details.deleteLater)
        view._skills(QVBoxLayout(details))
        model = details.findChild(QTableView).model()
        for row in range(model.rowCount()):
            group, label = (model.index(row, col).data() for col in (0, 1))
            tip = model.index(row, 2).data(Qt.ItemDataRole.ToolTipRole)
            if group == '左旋右转' and label == '覆盖率':
                self.assertIn('第 83 百分位，样本 22 人', tip)
            if group == '回雪飘摇' and label == '平均延迟（毫秒）':
                self.assertIn('暂无可比较', tip)

    def test_bars_and_live_rank_refresh_preserve_player_and_selection(self):
        from PySide6.QtCore import Qt
        from window.QtResults import BAR_ROLE, _rank_color
        view = self.view(fixture())
        table = view.team_table
        model = table.model()
        self.assertEqual(model.index(0, 0).data(BAR_ROLE), 1)
        self.assertAlmostEqual(model.index(1, 0).data(BAR_ROLE), 102 / 900)
        self.assertTrue(model.headerData(9, Qt.Orientation.Horizontal, Qt.ItemDataRole.ToolTipRole))
        table.selectRow(1)
        view.open_player('云裳乙')
        self.assertEqual(view.personal_rank.text(), '0%')
        view.refresh_display_ranks({'云裳乙': {'scope': 'logs', 'metric': 'thps',
                                              'percent': 98, 'num': 27}})
        self.assertIs(model, table.model())
        self.assertEqual(table.currentIndex().row(), 1)
        self.assertEqual(view.current_player, '云裳乙')
        self.assertEqual(view.personal_rank.text(), '98%')
        self.assertIn('标准 tHPS', view.personal_rank.toolTip())
        self.assertIn('98%', cells(table)[1])
        self.assertEqual(model.index(1, 6).data(Qt.ItemDataRole.ForegroundRole).color(), _rank_color(99))
        self.assertNotEqual(_rank_color(97), _rank_color(98))
        self.assertEqual(len({_rank_color(n).name() for n in (0, 25, 50, 75, 95, 98, 100)}), 7)
        view.refresh_display_ranks({'云裳乙': {'scope': 'logs', 'metric': 'rdps', 'percent': 98, 'num': 27}})
        self.assertEqual(view.personal_rank.text(), '暂无线上样本')
        self.assertIsNone(model.index(1, 6).data(Qt.ItemDataRole.ForegroundRole))

    def test_fractional_rates_match_logs_integer_in_all_views_and_keep_raw_bars(self):
        from window.QtResults import BAR_ROLE
        actor = fixture()
        actor.combatTracker['rdps'] = {'player': {
            '2': {'name': '花间甲', 'occ': '2d', 'dps': 900.9},
            '1': {'name': '云裳乙', 'occ': '5h', 'dps': 102.9, 'sumPerSec': 0}}}
        # Historical reports can omit individual rDPS and record zero for a buff-only healer.
        del actor.statDict[0]['rdps']
        actor.occResult['云裳乙']['result']['skill']['general']['rdps'] = 0
        actor.combatTracker['rhps']['player']['123']['hps'] = 300.9
        actor.occResult['云裳乙']['result']['skill']['healer'] = {'rhps': 300}
        view = self.view(actor)
        self.assertEqual(cells(view.team_table)[1][2], '102')
        self.assertEqual(cells(view.team_table)[1][4], '300')
        self.assertAlmostEqual(view.team_table.model().index(1, 0).data(BAR_ROLE), 102.9/900.9)
        view.tabs.setCurrentIndex(2)
        self.assertEqual(cells(view.combat_table)[1][2], '102')
        self.assertAlmostEqual(view.combat_table.model().index(1, 0).data(BAR_ROLE), 102.9/900.9)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('rhps'))
        self.assertEqual(cells(view.combat_table)[0][2], '300')
        self.assertTrue(view.open_player('云裳乙'))
        self.assertIn('300', [label.text() for label in view.personal_dashboard.findChildren(QLabel)])
        self.assertEqual(view.personal_rdps.text(), '102')

    def test_stats_bars_only_in_name_column_and_use_selected_rate_or_detail_total(self):
        from window.QtResults import BAR_ROLE
        actor = fixture()
        details = {'甲': {'num': 1, 'sum': 120, 'percent': .2, 'cover': .1},
                   '乙': {'num': 9, 'sum': 30, 'percent': .8, 'cover': .9}}
        actor.combatTracker['rdps'] = {'player': {
            '2': {'name': '花间甲', 'occ': '2d', 'dps': 500, 'sum': 12500,
                  'namedSkill': details, 'namedSource': details},
            '1': {'name': '云裳乙', 'occ': '5h', 'dps': 100, 'sum': 10000}}}
        healers = actor.combatTracker['rhps']['player']
        healers['123'].update(namedSkill=details, namedTarget=details)
        healers['2'] = {'name': '花间甲', 'occ': '2d', 'hps': 150, 'sum': 3000}
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)

        def check(table, fractions):
            model = table.model()
            self.assertEqual(model.rowCount(), len(fractions))
            for row, fraction in enumerate(fractions):
                self.assertAlmostEqual(model.index(row, 0).data(BAR_ROLE), fraction)
                for col in range(1, model.columnCount()):
                    self.assertIsNone(model.index(row, col).data(BAR_ROLE))

        for metric, expected in [('rdps', [1, .2]), ('rhps', [1, .5])]:
            view.combat_selector.setCurrentIndex(view.combat_selector.findData(metric))
            check(view.combat_table, expected)
            check(view.combat_skill, [1, .25])
            check(view.combat_targets, [1, .25])

    def test_team_and_tracker_details_obey_mask_and_show_occupation_roles(self):
        from PySide6.QtCore import Qt
        from window.QtOccupation import ICON_IDS, occupation_icon
        actor = fixture(mask=True)
        actor.detail['phaseTimes'] = {'常规阶段': 10}
        view = self.view(actor, mask=True)
        self.assertNotIn('云裳乙', str(cells(view.team_table)))
        self.assertNotIn('阶段与机制', [view.tabs.tabText(i) for i in range(view.tabs.count())])
        self.assertTrue(any('常规阶段' in label.text() for label in view.findChildren(QLabel)))
        index = view.team_table.model().index(0, 0)
        self.assertEqual(index.data(Qt.ItemDataRole.ToolTipRole), view.team_roster[0]['name'])
        self.assertTrue(index.data(Qt.ItemDataRole.ForegroundRole).color().isValid())
        self.assertFalse(index.data(Qt.ItemDataRole.DecorationRole).pixmap(18).isNull())
        self.assertTrue(all(not occupation_icon(occ).pixmap(18).isNull() for occ in ICON_IDS))
        view.tabs.setCurrentIndex(2)
        view.combat_selector.setCurrentIndex(view.combat_selector.findData('rhps'))
        self.assertIn('300', str(cells(view.combat_table)))
        self.assertIn('回雪', str(cells(view.combat_skill)))
        self.assertIn('100%', str(cells(view.combat_targets)))
        self.assertNotIn('花间甲', str(cells(view.combat_targets)))
        view.open_player('云裳乙')
        self.assertNotIn('花间甲', str(cells(view.support_table)))

    def test_saved_report_follows_display_setting_and_keeps_player_selection(self):
        from PySide6.QtCore import Qt
        for saved_mask in (0, 1):
            with self.subTest(saved_mask=saved_mask):
                actor = fixture(mask=saved_mask)
                actor.occResult['云裳乙']['result']['overall']['mask'] = saved_mask
                actor.statDict.append({'name': '花间甲乙', 'occ': '2d', 'rdps': 1200})
                before = deepcopy(actor)
                view = self.view(actor, mask=False)
                self.assertIn('花间甲乙', str(cells(view.team_table)))
                view.open_player('花间甲')
                self.assertIn('云裳乙', view.player_selector.itemText(view.player_selector.findData('云裳乙')))
                view.set_name_mask(True)
                self.assertEqual(view.tabs.tabText(view.tabs.currentIndex()), '个人复盘')
                self.assertEqual(view.player_selector.currentData(), '花间甲')
                self.assertNotIn('花间甲', view.player_selector.currentText())
                for row, player in enumerate(view.team_roster):
                    cell = view.team_table.model().index(row, 0)
                    self.assertEqual(cell.data(), view.aliases[player['name']])
                    self.assertEqual(cell.data(Qt.ItemDataRole.ToolTipRole), player['name'])
                view.set_name_mask(False)
                self.assertIn('花间甲', view.player_selector.currentText())
                self.assertEqual(view.team_table.model().index(0, 0).data(), '花间甲乙')
                self.assertEqual(actor, before)

    def test_online_personal_view_ignores_saved_flag_and_repaints(self):
        record = vars(fixture(mask=True)).copy()
        del record['potList']
        record['occResult']['云裳乙']['result']['overall']['mask'] = 1
        before = deepcopy(record)
        view = self.view(record, personal_only=True)
        self.assertEqual(view.current_player, '云裳乙')
        self.assertIn('云裳乙', view.player_selector.currentText())
        view.set_name_mask(True)
        self.assertEqual(view.current_player, '云裳乙')
        self.assertNotIn('云裳乙', view.player_selector.currentText())
        self.assertNotIn('花间甲', str(cells(view.support_table)))
        self.assertEqual(record, before)
        self.assertTrue(view.add_pot('云裳乙', '测试批注'))
        self.assertEqual(record['potList'][0][0], '云裳乙')

    def test_manual_records_share_scores_with_battle_and_copy_masked_text(self):
        actor = fixture(mask=True)
        view = self.view(actor, mask=True)
        view.tabs.setCurrentIndex(1)
        self.assertNotIn('云裳乙', view.pot_details.toPlainText())
        view.adjust_pot(-1)
        self.assertEqual(actor.potList[0][6], -1)
        self.assertTrue(view.add_pot('云裳乙', '帮助花间甲', 3, 2))
        view.adjust_pot(1)
        self.assertEqual(actor.potList[-1][6], 3)
        with patch.object(QApplication, 'clipboard') as clipboard:
            view.copy_pot()
            set_text = clipboard.return_value.setText
            set_text.assert_called_once()
            text = set_text.call_args.args[0]
        self.assertIn('[手动]', text)
        self.assertNotIn('花间甲', text)
        self.assertNotIn('云裳乙', text)
        self.assertFalse(view.add_pot('云裳乙', ' '))
        self.assertFalse(view.add_pot('未知', '描述'))

    def test_dps_guide_opens_the_published_article_from_each_dps_view(self):
        from window.QtMarginalInterval import IntervalMarginalDialog

        view = self.view(fixture())
        article = 'https://www.jx3box.com/bps/111710'

        def guide(page):
            buttons = [b for b in page.findChildren(QPushButton) if b.text() == 'rDPS 与边际 DPS 说明']
            self.assertEqual(len(buttons), 1)
            return buttons[0]

        with patch('window.QtResults.QDesktopServices.openUrl') as launch:
            guide(view.tabs.currentWidget()).click()
            view.tabs.setCurrentIndex(2)
            button = guide(view.tabs.currentWidget())
            for metric in ('rdps', 'mrdps', 'innerDps', 'outerDps'):
                view.combat_selector.setCurrentIndex(view.combat_selector.findData(metric))
                self.assertTrue(button.isVisibleTo(view))
                button.click()
            for metric in ('ndps', 'rhps'):
                view.combat_selector.setCurrentIndex(view.combat_selector.findData(metric))
                self.assertTrue(button.isHidden())
            dialog = IntervalMarginalDialog(view, dict(durationMs=1000, seconds=1, timeline=[], players={}))
            self.addCleanup(dialog.deleteLater)
            guide(dialog).click()
            self.assertEqual([call.args[0].toString() for call in launch.call_args_list], [article] * 6)

    def test_healing_guide_follows_the_selected_metric_and_opens_the_chapter(self):
        from PySide6.QtWidgets import QComboBox
        from test_healing_intervals import healing_ledger
        from window.QtHealingInterval import HealingIntervalDialog

        article = 'https://jx3healingcodex.moeheart.cn/chapters/rhps-and-thps'
        actor = fixture()
        for key in ('thps', 'thpsCustom'):
            actor.combatTracker[key] = dict(actor.combatTracker['rhps'], status='available',
                                            halfLifeSeconds=10, share=.2)
        view = self.view(actor)
        view.tabs.setCurrentIndex(2)

        def guide(page):
            buttons = [b for b in page.findChildren(QPushButton) if b.text() == 'rHPS 与 tHPS 说明']
            self.assertEqual(len(buttons), 1)
            return buttons[0]

        button = guide(view.tabs.currentWidget())
        with patch('window.QtResults.QDesktopServices.openUrl') as launch:
            for metric in ('rhps', 'thps', 'thpsCustom'):
                view.combat_selector.setCurrentIndex(view.combat_selector.findData(metric))
                self.assertTrue(button.isVisibleTo(view))
                button.click()
            for metric in ('rdps', 'hps', 'ohps', 'innerDps'):
                view.combat_selector.setCurrentIndex(view.combat_selector.findData(metric))
                self.assertTrue(button.isHidden())
            view.open_player('云裳乙')
            support = view.support_table.parentWidget()
            selector = support.findChild(QComboBox)
            selector.setCurrentText('rHPS 技能明细')
            self.assertEqual(selector.currentText(), 'rHPS 技能明细')
            personal = guide(support)
            self.assertFalse(personal.isHidden())
            personal.click()
            dialog = HealingIntervalDialog(view, healing_ledger().export(True), {})
            self.addCleanup(dialog.deleteLater)
            guide(dialog).click()
            self.assertEqual([call.args[0].toString() for call in launch.call_args_list], [article] * 5)

    def test_web_replay_and_link_copy_use_uploaded_id_and_current_host(self):
        actor = fixture()
        view = self.view(actor)
        view.logs_url = 'https://example.test/'
        view.open_player('云裳乙')
        self.assertIsNone(view.personal_url())
        self.assertTrue(view.web_button.isHidden())
        actor.occResult['云裳乙']['result']['overall']['shortID'] = 127
        view.refresh_links()
        self.assertFalse(view.web_button.isHidden())
        url = 'https://example.test/yunchangxinjing/127'
        self.assertEqual(view.personal_url().toString(), url)
        with patch('window.QtResults.QDesktopServices.openUrl') as launch:
            view.web_button.click()
            self.assertEqual(launch.call_args.args[0].toString(), url)
        with patch.object(QApplication, 'clipboard') as clipboard:
            view.copy_link.click()
            clipboard.return_value.setText.assert_called_once_with(url)
        actor.occResult['云裳乙']['result']['overall']['shortID'] = '数据保存出错'
        view.tabs.setCurrentIndex(0)
        view.tabs.setCurrentIndex(4)
        self.assertTrue(view.web_button.isHidden())

    def test_replacing_player_pages_releases_previous_models(self):
        import gc
        import weakref
        from PySide6.QtCore import QCoreApplication, QEvent
        view = self.view(fixture())
        view.open_player('云裳乙')
        old_page = weakref.ref(view.personal_dashboard)
        old_model = weakref.ref(view.skill_table.model())
        view.open_player('花间甲')
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        gc.collect()
        self.assertIsNone(old_page())
        self.assertIsNone(old_model())

    def test_empty_and_legacy_snapshots(self):
        view = self.view({'statDict': [['旧角色', '2d', 999]], 'occResult': {}, 'detail': {}, 'potList': []})
        self.assertIn('999', cells(view.team_table)[0])
        self.assertEqual(cells(view.team_table)[0][2], '—')
        for n in range(view.tabs.count()):
            view.tabs.setCurrentIndex(n)
        self.assertIsNone(view.current_player)
        self.assertFalse(view.pot_actions[0].isEnabled())


if __name__ == '__main__':
    unittest.main()
