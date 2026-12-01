"""Display group order and the scanner's item classifications are independent."""
from data.LootCatalog import catalog
from data.LootScanner import scan
from serverFunc.LootRates import loot_groups, loot_icons
from test_loot_rates import TIME, app_for, headers, make_logs, upload


def test_every_item_has_one_display_group():
    groups, order = loot_groups()
    assert set(groups) == set(catalog())
    assert list(order) == ['装备', '套装牌', '大附魔', '材料', '额外掉落']
    assert groups['万里逐'][:2] == ('装备', '腰带')
    assert groups['神兵玉匣·普通洛阳之战·招'][:2] == ('装备', '武器匣')
    assert groups['神兵玉匣·元元护腕'][:2] == groups['元元护腕·少林'][:2] == ('套装牌', '护腕')
    assert groups['镇渊石·戒指（力道）'][:2] == ('材料', '戒指附魔')
    assert groups['四十八大愿下'][:2] == ('额外掉落', '书籍')
    assert groups['帝煞玄甲'][:2] == ('额外掉落', '外观道具')
    assert catalog()['帝煞玄甲']['kind'] == '材料'


def test_every_item_has_a_real_icon_for_each_difficulty():
    atlas = loot_icons()
    cells = atlas['rows'] * atlas['columns']
    for name, item in catalog().items():
        slots = atlas['items'][name]
        assert set(slots) == set(item['sources']), name
        # Slot zero is the UI fallback. A catalogued drop should resolve to its own artwork.
        assert all(isinstance(slot, int) and 0 < slot < cells for slot in slots.values()), name


def test_stats_lists_categories_and_slots_together_after_upload(tmp_path):
    make_logs(tmp_path)
    record = scan(tmp_path, until=TIME + 900)['battles'][0]
    client = app_for(tmp_path / 'groups.db').test_client()
    upload(client, [record])
    ticket = client.post('/loot/ticket', headers=headers()).get_json()
    client.post('/loot/session', json=ticket)
    stats = client.get('/loot/stats?map=828&boss=1').get_json()
    groups, order = loot_groups()
    ranks = [(order[i['category']], groups[i['name']][2], -i['hits'], i['name']) for i in stats['items']]
    assert ranks == sorted(ranks)
    necklace = next(i for i in stats['items'] if i['name'] == '闪踪链')
    assert (necklace['group'], necklace['hits'], necklace['quantity']) == ('项链', 1, 2)
    cells = stats['iconAtlas']['rows'] * stats['iconAtlas']['columns']
    assert all(0 <= i['icon'] < cells for i in stats['items'])
