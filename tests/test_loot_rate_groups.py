"""Display group order and the scanner's item classifications are independent."""
from data.LootCatalog import battle_id, catalog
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
    ranks = [(order[i['category']], groups[i['name']][2]) for i in stats['items']]
    assert ranks == sorted(ranks)
    other_drops = [(*rank, -i['hits'], i['name']) for rank, i in zip(ranks, stats['items']) if i['category'] != '装备']
    assert other_drops == sorted(other_drops)
    necklace = next(i for i in stats['items'] if i['name'] == '闪踪链')
    assert (necklace['group'], necklace['hits'], necklace['quantity']) == ('项链', 1, 2)
    assert necklace['summary'] == '身法 加速 无双'
    cells = stats['iconAtlas']['rows'] * stats['iconAtlas']['columns']
    assert all(0 <= i['icon'] < cells for i in stats['items'])


def test_heroic_belts_show_both_kinds_of_jingjian_before_ordinary_gear(tmp_path):
    client = app_for(tmp_path / 'belts.db').test_client()
    tokens = {'元元腰带·七秀': 1, '元元腰带·万灵': 1, '元元腰带·万花': 1}
    battles = []
    for ts, fourth_belt in ((TIME, '临野护腰·悟'), (TIME + 3600, '倾夜护腰·悟')):
        items = {**tokens, '伴烟腰带': 1, '凌峦腰带': 1, '劲远腰带': 1, fourth_belt: 1}
        battles.append(dict(map=836, boss=2, opened=ts, items=items, bonus={}, inferred={},
                            battle=battle_id(836, 2, ts, items)))
    assert upload(client, battles).status_code == 200
    ticket = client.post('/loot/ticket', headers=headers()).get_json()
    client.post('/loot/session', json=ticket)
    rows = client.get('/loot/stats?map=836&boss=2').get_json()['items']
    belts = [r for r in rows if r['category'] == '装备' and r['group'] == '腰带']
    yellow = [r for r in belts if '精简 特效' in r['summary']]
    white = [r for r in belts if '精简' in r['summary'] and '特效' not in r['summary']]
    ordinary = [r for r in belts if '精简' not in r['summary']]
    assert yellow and white and ordinary
    assert belts == yellow + white + ordinary
    for tier in (yellow, white, ordinary):
        assert tier == sorted(tier, key=lambda r: (-r['hits'], r['name']))
    assert {r['name']: r['hits'] for r in belts if r['name'] in ('万里逐', '临野护腰·悟', '伴烟腰带')} == {
        '万里逐': 0, '临野护腰·悟': 1, '伴烟腰带': 2}


def test_equipment_summaries_cover_every_difficulty():
    for name, item in catalog().items():
        if item['kind'] == '装备':
            for mid in item['sources']:
                assert item.get('summary') or any(v.get('summary') and int(mid) in v['maps'] for v in item['variants']), name
    assert catalog()['荡云天']['variants'][0]['summary'] == '内功 精简 特效 会心 会效 无双'
