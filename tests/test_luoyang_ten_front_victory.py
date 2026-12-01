import unittest

from replayer.boss.luoyangzhizhan.YimanTwins import YimanTwinsReplayer as Twins
from test_luoyang_seasonal_victory import Tian, Tuli, damage, event, finish, replayer


CASES = ((Tuli, "突利和顺", "137976", "140026", "140044"),
         (Tian, "田承嗣", "139113", "140029", "140050"),
         (Twins, "伊曼双子", "138933", "140032", "140056"))


def encounter(case):
    cls, name, main, small, large = case
    r = replayer((cls, name, main, main), "")
    for key, template in (("chest", small), ("foreign", large), ("night", "138932")):
        r.bld.info.addNPC(key, name)
        r.bld.info.npc[key].templateID = template
    return r


class TenFrontVictoryTest(unittest.TestCase):
    def test_chest_entry_requires_recent_positive_damage_on_this_boss(self):
        for case in CASES:
            chest = event("Scene", 20200, id="chest", enter=1)
            scenarios = (([damage(20000), chest], True), ([chest], False),
                         ([damage(10000), chest], False), ([damage(20000, target="clone"), chest], False),
                         ([damage(20000), event("Scene", 20200, id="foreign", enter=1)], False),
                         ([damage(20000), event("Scene", 20200, id="chest", enter=0)], False),
                         ([damage(20000), event("Death", 20200, id="chest")], False))
            for events, win in scenarios:
                with self.subTest(boss=case[1], events=events):
                    r = finish(encounter(case), events)
                    self.assertEqual(r.win, win)
                    if win:
                        self.assertEqual(r.finalTime, 20200)

    def test_full_twin_defeat_line_requires_fire_twin_and_recent_damage(self):
        line = "竟敢伤我们到这种程度。黑暗，定会吞噬你们！"
        for speaker, content, gap, win in (("boss", line, 300, 1), ("night", line, 300, 0),
                                          ("boss", line[:-1], 300, 0), ("boss", line, 6000, 0)):
            with self.subTest(speaker=speaker, gap=gap, content=content):
                r = finish(encounter(CASES[-1]), [damage(20000), event("Shout", 20000+gap,
                           id=speaker, content=content)])
                self.assertEqual(r.win, win)
