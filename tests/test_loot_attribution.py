import sqlite3

import pytest

from data.LootCatalog import SEASON_START
from data.LootScanner import Event, analyse_session, raid_sessions, scan


TIME = SEASON_START + 86400
IRON = '泽天陨铁'
CRYSTAL = '铸天玄晶'
FOURTH = ['候秀戒', '击明戒', '合烁帽', '吼峰戒', '苍黎帽·七秀', '苍黎帽·万灵', '苍黎帽·万花', '定尘血玉·伤·帽']
FIFTH = ['仙迫笛', '休贤扇', '兴息棍', '合烁衣', '苍黎衣·七秀', '苍黎衣·万灵', '苍黎衣·万花', '定尘血玉·伤·衣']


@pytest.mark.parametrize('with_auction', [False, True])
def test_next_day_assignment_revises_same_encounter_once(tmp_path, with_auction):
    db = tmp_path / 'account/userdata/chat_log/chatlog.db'
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as con:
        con.execute('CREATE TABLE ChatLog(time,hash,type,talker,text,msg)')
        def add(ts, channel, who, text):
            con.execute('INSERT INTO ChatLog VALUES(?,?,?,?,?,?)',
                        (TIME + ts, con.total_changes, channel, who, text, ''))
        add(0, 'MSG_ITEM', '', '队员获得：[秘境宝藏·普通洛阳之战]。')
        for ts, names in ((10, FOURTH), (300, FIFTH)):
            for name in names:
                add(ts, 'MSG_ROOM', '团长', f'[房间][团长]：[{name}]开始拍卖')
        if with_auction:
            for offset in (85000, 87000):
                add(offset, 'MSG_ROOM', '团长', f'[房间][团长]：[{CRYSTAL}]开始拍卖')
        add(95000, 'MSG_ITEM', '', f'分配者将：[{CRYSTAL}]分配给队员。')
        if with_auction:
            add(95001, 'MSG_ITEM', '', f'队员获得：[{CRYSTAL}]。')
        add(95002, 'MSG_ITEM', '', f'分配者将：[{IRON}] × 2分配给队员。')
    first = scan(tmp_path, until=TIME + 80000)
    late = scan(tmp_path, checkpoint=first['checkpoint'], until=TIME + 96000)
    assert len(first['battles']) == 2
    assert [r['battle'] for r in late['battles']] == [r['battle'] for r in first['battles']]
    assert sum(r['inferred'].get(CRYSTAL, 0) for r in late['battles']) == 1
    assert all(r['inferred'][IRON] == 1 for r in late['battles'])
    assert scan(tmp_path, late['checkpoint'], until=TIME + 97000)['battles'] == []


def test_assignment_only_core_async_auction_and_clearance():
    events = [Event(TIME + i * 4, 'assign', n, '队员', i) for i, n in enumerate(FOURTH[:-1])]
    events.append(Event(TIME + 70, 'open', FOURTH[-1], '团长', 9))
    events += [Event(TIME + 800, 'clear', IRON, ('团长', '得主'), 10),
               Event(TIME + 830, 'assign', IRON, '得主', 11)]
    records, missing, loose, _ = analyse_session(events, 835)
    assert not missing and not loose
    assert len(records) == 1 and records[0]['boss'] == 4
    assert records[0]['items'] == dict.fromkeys(FOURTH, 1)
    assert records[0]['inferred'] == {IRON: 1}


def test_extra_quantity_includes_confirmed_copy():
    events = [Event(TIME, 'open', n, '团长', i) for i, n in enumerate(FOURTH + [CRYSTAL])]
    events.append(Event(TIME + 900, 'assign', CRYSTAL, '队员', 20, qty=2))
    records, _, _, _ = analyse_session(events, 835)
    assert (records[0]['items'][CRYSTAL], records[0]['inferred'][CRYSTAL]) == (1, 2)


def test_foreign_map_stops_delayed_attribution():
    chests = Event(TIME, 'chest', '秘境宝藏·普通洛阳之战', '队员', 1)
    late = Event(TIME + 90000, 'assign', CRYSTAL, '队员', 2)
    fights = [(TIME - 120, TIME, 835, TIME - 120, 5, ()),
              (TIME + 800, TIME + 900, 794, TIME + 800, 1, ())]
    groups = raid_sessions([chests, late], fights)
    assert all(late not in rows for rows in groups.values())


def test_heroic_auctions_identify_new_raid_before_late_crystal():
    heroic_loot = ['万箫过竹', '万里逐', '不令戒·悟', '不晓魂归', '元元衣·七秀', '元元衣·万灵', '元元衣·万花']
    normal_time = TIME
    heroic_time = TIME + 2 * 86400
    events = [Event(normal_time - 1, 'chest', '秘境宝藏·普通洛阳之战', '队员', 1)]
    events.extend(Event(normal_time, 'open', n, '团长', i) for i, n in enumerate(FIFTH))
    events.extend(Event(heroic_time, 'open', n, '团长', i) for i, n in enumerate(heroic_loot))
    events.extend([Event(heroic_time + 37, 'open', CRYSTAL, '团长', 21),
                   Event(heroic_time + 37 + 2542, 'assign', CRYSTAL, '队员', 22)])
    result = {mid: analyse_session(rows, mid)[0] for (mid, _), rows in raid_sessions(events, []).items()}
    assert len(result[835]) == len(result[836]) == 1
    assert result[835][0]['inferred'].get(CRYSTAL, 0) == 0
    assert (result[836][0]['boss'], result[836][0]['inferred'][CRYSTAL]) == (5, 1)
    foreign = [(heroic_time - 10, heroic_time + 10, 794, heroic_time - 10, 1, ())]
    assert all(mid != 836 for mid, _ in raid_sessions(events, foreign))


def test_repeated_boss_with_separate_chests_stays_two_raids():
    events = []
    for ts in (TIME, TIME + 3600):
        events.append(Event(ts, 'chest', '秘境宝藏·普通洛阳之战', '队员', 0))
        events.extend(Event(ts + 1, 'open', n, '团长', i) for i, n in enumerate(FOURTH))
    groups = raid_sessions(events, [])
    assert len(groups) == 2
    assert [analyse_session(rows, mid)[0][0]['opened'] for (mid, _), rows in groups.items()] == [TIME + 1, TIME + 3601]


def test_reoffering_first_boss_loot_after_final_boss_does_not_start_another_raid():
    first = ['候秀项饰', '击明项饰', '合烁项饰', '吼峰项饰']
    events = [Event(ts, 'open', name, '团长', i)
              for ts, names in ((TIME, first), (TIME + 600, FIFTH), (TIME + 900, first[:2]))
              for i, name in enumerate(names)]
    assert len(raid_sessions(events, [])) == 1


def test_rescan_links_the_old_distribution_time_to_the_original_display(tmp_path):
    path = tmp_path / 'account/userdata/chat_log/chatlog.db'
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE ChatLog(time,hash,type,talker,text,msg)')
        def add(ts, channel, who, text):
            db.execute('INSERT INTO ChatLog VALUES(?,?,?,?,?,?)', (ts, db.total_changes, channel, who, text, ''))
        def display(ts, names):
            for name in names:
                add(ts, 'MSG_ROOM', '团长', f'[房间][团长]：[{name}]开始拍卖')
        add(TIME, 'MSG_ITEM', '', '队员获得：[秘境宝藏·普通洛阳之战]。')
        display(TIME + 1, FOURTH)
        raid = TIME + 2 * 86400
        display(raid, FOURTH)
        add(raid + 3600, 'MSG_ITEM', '', '队员获得：[秘境宝藏·普通洛阳之战]。')
        display(raid + 3601, FIFTH)
        for i, name in enumerate(FOURTH):
            add(raid + 3700 + i, 'MSG_ITEM', '', f'分配者将：[{name}]分配给队员。')
    battles = scan(tmp_path, until=raid + 7200)['battles']
    assert [b['opened'] for b in battles] == [TIME + 1, raid, raid + 3601]
    corrected = [b for b in battles if 'previous' in b]
    assert len(corrected) == 1 and corrected[0]['boss'] == 4
    assert corrected[0]['opened'] == raid and corrected[0]['previous']['opened'] == raid + 3700
