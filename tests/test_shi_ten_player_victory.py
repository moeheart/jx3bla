"""十人史朝义原生全胜/周任务须由同一本体的受创和脱战佐证。"""
import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import mock_open, patch

from data.BattleLogData import BattleLogData
from replayer.boss.luoyangzhizhan.ShiChaoyi import ShiChaoyiReplayer


WEEKLY = "周任务活跃[团队秘境]：1/1"
COMPLETE = "[全胜！洛阳之战]：5/5，击败史朝义(完成)"


def hit(time=3000, source=10, target=20, amount=100):
    return time, 21, '{%d,%d,0,1,2477,1,0,0,{[0]=150,[13]=%d}}' % (source, target, amount)


def battle(time=3350, target=20, fight="false", hp=10000):
    return time, 9, '{%d,%s,%d,10000,0,0}' % (target, fight, hp)


def credit(time=3620, content=WEEKLY, channel="MSG_SYS"):
    return time, 18, '{"%s\\n","%s"}' % (content, channel)


def replay(rows, map_name="洛阳之战", template=138261, cutoff=0):
    entities = [
        (1000, 4, '{10,"匿名",2,0,0,{}}'),
        (1000, 8, '{20,"史朝义",%d,0,0,0,0,0}' % template),
        (1000, 8, '{21,"史朝义",138261,0,0,0,0,0}'),
        (1000, 8, '{22,"史朝义",138614,0,0,0,0,0}'),
        battle(1000, fight="true"),
    ]
    lines = ['%d\t%d\t1794690000\t%d\t%d\t%s' % (i, i, *row)
             for i, row in enumerate(sorted(entities + rows, key=lambda row: row[0]), 1)]
    data = BattleLogData()
    file = "2026-11-30-14-07-47-%s(828)-史朝义(%d).jcl" % (map_name, template)
    with patch('builtins.open', mock_open(read_data=('\n'.join(lines)+'\n').encode('utf-8'))):
        with contextlib.redirect_stdout(io.StringIO()):
            data.loadFromJcl(file)
    start, end = data.log[0].time, data.log[-1].time
    r = ShiChaoyiReplayer(data, {"10": "2"}, start, end, end-start, "史朝义",
                          SimpleNamespace(item={"actor": {"filter": ""}}))
    r.initBattle()
    r.recordEquipment({})
    r.trimmedFinalTime = cutoff
    for event in data.log:
        r.analyseSecondStage(event)
    r.trimTime()
    r.getResult()
    return r


class TenPlayerShiVictoryTests(unittest.TestCase):
    def test_weekly_can_arrive_on_either_side_of_exit_and_reset_hp_is_allowed(self):
        for name in ("洛阳之战", "10人普通洛阳之战"):
            for when, hp in ((3050, 79), (3620, 10000)):
                with self.subTest(name=name, when=when, hp=hp):
                    r = replay([hit(), battle(hp=hp), credit(when)], map_name=name)
                    self.assertEqual((r.win, r.finalTime), (1, 3350))
                    evidence = r.detail["winEvidence"][-1]
                    self.assertEqual((evidence["rule"], evidence["npcID"], evidence["template"],
                                      evidence["lastMainDamage"], evidence["messageTime"]),
                                     ("ten_player_weekly_raid_and_combat_exit", "20", "138261", 3000, when))

    def test_exact_named_completion_has_priority(self):
        for messages in ([credit(3130, COMPLETE)], [credit(3110), credit(3130, COMPLETE)]):
            with self.subTest(messages=messages):
                r = replay([hit(), battle()] + messages)
                self.assertEqual((r.win, r.detail["winReason"]),
                                 (1, "ten_player_boss_completion_and_combat_exit"))
                self.assertEqual(len(r.detail["winEvidence"]), 1)

    def test_credit_and_exiting_low_hp_without_corroboration_are_insufficient(self):
        cases = {
            "周任务单独": [credit()],
            "仅低血脱战": [hit(), battle(hp=1)],
            "另一本体脱战": [hit(), battle(target=21), credit()],
            "同名幻象受创": [hit(target=22), battle(), credit()],
            "非玩家造成伤害": [hit(source=22), battle(), credit()],
            "无有效伤害": [hit(amount=0), battle(), credit()],
            "仅场景离开": [hit(), (3350, 7, '{20}'), credit()],
            "消息早于受创": [credit(2999), hit(), battle()],
            "消息超时": [hit(), battle(), credit(4851)],
            "受创超时": [hit(1849), battle(), credit()],
            "发送频道错误": [hit(), battle(), credit(channel="MSG_OTHER")],
            "转述": [hit(), battle(), credit(content="转发：" + WEEKLY)],
            "其他周任务": [hit(), battle(), credit(content="周任务活跃[名片点赞]：1/1")],
            "其他首领": [hit(), battle(), credit(content=COMPLETE.replace("史朝义", "阿史那承庆"))],
            "未完成": [hit(), battle(), credit(content=WEEKLY.replace("1/1", "0/1"))],
            "引错难度": [hit(), (3150, 14, '{"侠士完成【击杀25人普通秘境首领】",0,9,""}'),
                         (3350, 7, '{20}'), battle()],
        }
        for label, events in cases.items():
            with self.subTest(label=label):
                self.assertEqual(replay(events).win, 0)

    def test_reentered_or_restarted_combat_and_explicit_cutoff(self):
        normal = [hit(), battle(), credit()]
        for later in (hit(3900), battle(3900, fight="true"), (3900, 6, '{20}')):
            with self.subTest(later=later):
                self.assertEqual(replay(normal+[later]).win, 0)
        self.assertEqual(replay(normal + [battle(3800, fight="true"), hit(3900), battle(4000)]).win, 0)
        self.assertEqual(replay(normal, cutoff=3450).win, 0)
        for name, template in (("25人普通洛阳之战", 138261), ("洛阳之战", 139312)):
            self.assertEqual(replay(normal, map_name=name, template=template).win, 0)
