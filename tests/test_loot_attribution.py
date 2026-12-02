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
