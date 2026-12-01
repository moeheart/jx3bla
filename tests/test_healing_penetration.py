import unittest
from types import SimpleNamespace

from replayer.HealingPenetration import raid_penetration


class HealingPenetrationTests(unittest.TestCase):
    def test_luoyang_helper_matches_logged_scheme_and_level(self):
        def hit(skill_id, level=1, scheme=1):
            return SimpleNamespace(id=skill_id, level=level, scheme=scheme)

        self.assertTrue(raid_penetration(hit("46438", 10), 161))  # 英雄接剑威压
        self.assertTrue(raid_penetration(hit("45494", 3), 161))   # 浊浪登天，脚本间接调用同一函数
        self.assertFalse(raid_penetration(hit("46438", 11), 161, True))
        self.assertFalse(raid_penetration(hit("46438", scheme=2), 161))
        self.assertFalse(raid_penetration(hit("45551"), 161))    # 凝渊刀调用 SkillPuncture
        self.assertFalse(raid_penetration(hit("46137"), 161))    # 可正常还原减伤
        self.assertFalse(raid_penetration(hit("46438"), 151))
        self.assertTrue(raid_penetration(hit("41823"), 151, True))
