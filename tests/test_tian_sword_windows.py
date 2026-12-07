import unittest
from types import SimpleNamespace

from replayer.boss.luoyangzhizhan.SwordHealing import SwordWindow, find_sword_windows


def event(kind, time, **fields):
    return SimpleNamespace(dataType=kind, time=time, **fields)


def buff(time, target='p', skill='34866', stack=1, **fields):
    return event('Buff', time, id=skill, caster='boss', target=target, stack=stack, **fields)


def pressure(time, target='p', skill='46438', caster='boss', damage=10):
    return event('Skill', time, id=skill, caster=caster, target=target, damage=damage)


def roster(heroic=True):
    templates = {'boss': '139382' if heroic else '139329', 's1': '140386', 's2': '141799'}
    return SimpleNamespace(player={'p': None, 'q': None},
                           npc={key: SimpleNamespace(templateID=value) for key, value in templates.items()})


class TianSwordWindowTest(unittest.TestCase):
    def test_missing_grant_uses_first_carrier_hit_and_matching_removal_for_either_sword(self):
        for sword, number in [('s1', 1), ('s2', 2)]:
            with self.subTest(sword=sword):
                events = [buff(20, skill='34329'), event('Scene', 30, id=sword, enter=1),
                          pressure(40, skill='46557'), pressure(45), pressure(60), event('Death', 70, id=sword),
                          event('Scene', 73, id=sword, enter=0), buff(75, stack=0, delete='true')]
                self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 0, 90),
                                 [SwordWindow('p', 45, 75, number, 3, 7, 'pressure')])
                self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 55, 90),
                                 [SwordWindow('p', 55, 75, number, 4, 7, 'pressure')])
                self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 0, 74), [])

    def test_missing_grant_requires_a_single_bearer_and_valid_independent_edges(self):
        scene = event('Scene', 30, id='s2', enter=1)
        hit = pressure(40)
        release = buff(70, stack=0, delete='true')
        for events in ([hit, release], [scene, hit], [scene, hit, buff(70, target='q', stack=0, delete=True)],
                       [scene, pressure(40, skill='46557'), release], [scene, pressure(40, damage=0), release],
                       [scene, pressure(40, caster='s2'), release], [scene, hit, pressure(45, target='q'), release],
                       [scene, hit, buff(70, stack=0, isValid=False, delete=True)],
                       [scene, hit, buff(70, stack=0, delete='false')],
                       [scene, hit, event('Scene', 62, id='s1', enter=1), release]):
            with self.subTest(events=events):
                self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 0, 100), [])

    def test_observed_grant_has_priority_on_either_side_of_sword_spawn(self):
        scene = event('Scene', 30, id='s1', enter=1)
        hit = pressure(40)
        release = buff(70, stack=0, instanceID='x', delete='true')
        for grant_time in [25, 48]:
            events = sorted([scene, hit, buff(grant_time, instanceID='x'), release], key=lambda e: e.time)
            self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 0, 100),
                             [SwordWindow('p', grant_time, 70, 1, 1 if grant_time == 25 else 3, 3)])

    def test_heroic_same_carrier_twice_and_same_ms_boundaries(self):
        events = [buff(100, skill='34329'), event('Scene', 150, id='s1', enter=1),
                  event('Skill', 200), buff(200, instanceID='x'), event('Skill', 200),
                  buff(250, instanceID='x'), buff(260, stack=0, instanceID='old'),
                  event('Death', 390, id='s1'), event('Skill', 400), buff(400, stack=0, instanceID='x'),
                  event('Skill', 400), event('Scene', 500, id='s2', enter=1), buff(530), buff(700, stack=0)]
        self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 0, 800),
                         [SwordWindow('p', 200, 400, 1, 4, 9), SwordWindow('p', 530, 700, 2, 13, 13)])

    def test_normal_one_holder_ignores_extra_buff_and_untrusted_edges(self):
        events = [buff(10), buff(20, skill='34329', isValid=False), buff(30, skill='34329'),
                  buff(35, target='npc', skill='34329'), buff(40, skill='34329', stack=0),
                  buff(50, stack=0), buff(60, target='q', skill='34329')]
        self.assertEqual(find_sword_windows(events, roster(False), '田承嗣', 0, 70),
                         [SwordWindow('p', 30, 40, 1, 3, 4)])
        self.assertEqual(find_sword_windows(events, roster(False), '史朝义', 0, 70), [])

    def test_missing_removal_uses_sword_exit_and_partial_log_keeps_second_number(self):
        events = [event('Scene', 10, id='s2', enter=1), buff(20), event('Skill', 20),
                  event('Death', 50, id='s2'), event('Scene', 55, id='s2', enter=0), event('Skill', 70)]
        self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 20, 99),
                         [SwordWindow('p', 20, 50, 2, 2, 3)])

    def test_expiry_refresh_death_and_fight_clip(self):
        events = [buff(100, frame=16, end=20), buff(200, frame=18, end=26), event('Skill', 400),
                  event('Skill', 699), event('Skill', 700), event('Skill', 705), buff(800, target='q'),
                  event('Death', 920, id='q'), event('Skill', 950)]
        self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 300, 1000),
                         [SwordWindow('p', 300, 700, 1, 2, 4), SwordWindow('q', 800, 920, 2, 7, 7)])
        self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 300, 699),
                         [SwordWindow('p', 300, 699, 1, 2, 4)])

    def test_same_carrier_after_expiry_and_second_shout_without_sword_scene(self):
        events = [buff(100, frame=10, end=12), event('Skill', 300), buff(400), buff(700, stack=0)]
        self.assertEqual(find_sword_windows(events, roster(), '田承嗣', 90, 750),
                         [SwordWindow('p', 100, 225, 1, 1, 1), SwordWindow('p', 400, 700, 2, 3, 3)])
        shout = event('Shout', 300, id='boss', content='哼哼！不错，那么第二剑呢？')
        self.assertEqual(find_sword_windows([shout, *events[2:]], roster(), '田承嗣', 90, 750),
                         [SwordWindow('p', 400, 700, 2, 2, 2)])


if __name__ == '__main__':
    unittest.main()
