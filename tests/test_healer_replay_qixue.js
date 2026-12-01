/* Run with: node --test tests/test_healer_replay_qixue.js */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/HealerReplay.js'), 'utf8');
const talentBlock = source.split('//part 4')[1].split('//part 5')[0];

test('Xiangzhi skill cards use the coverage population recorded by the replay', () => {
    const start = source.indexOf('var skillPanel =');
    const block = source.slice(start, source.indexOf("$('.stat-rank').on", start));
    for (const [meihua, general, expected] of [
        [{raidCover: 0}, {}, ['raidCover']],
        [{cover: 0.42}, {ZhuangzhouDPS: 123}, ['cover', 'ZhuangzhouDPS']],
        [{}, {}, []],
    ]) {
        const fields = [];
        class Card {
            setSingle(type, title, group, field) {
                if (['cover','raidCover','ZhuangzhouDPS'].includes(field) && ['meihua','general'].includes(group))
                    fields.push(field);
            }
            setImage() {}
            setDouble() {}
            export() {}
        }
        vm.runInNewContext(block, {occ: 'xiangzhi', resObj: {skill: {meihua, general}},
                                  rankObj: {}, $: () => ({}), SingleSkillDisplayer: Card});
        assert.deepEqual(fields, expected);
    }
});

test('downloaded channel cards join cast counts and ranks without changing older reports', () => {
    const skill = {zhi: {ticks: 79, HPS: 1000}, zhiCast: {num: 22}, dgsn: {num: 41}};
    const embedded = {zhi: {HPS: {percent: 42}}, zhiCast: {num: {percent: 59}}};
    const current = {zhiCast: {num: {percent: 68}}, dgsn: {num: {percent: 51}}};
    vm.runInNewContext(source.split('function parseCent')[0],
                       {resObj: {skill, rank: embedded}, rankObj: current});
    assert.equal(skill.zhi.num, 22);
    assert.equal(skill.zhi.HPS, 1000);
    assert.equal(skill.dgsn.num, 41);
    assert.equal(embedded.zhi.num.percent, 59);
    assert.equal(current.zhi.num.percent, 68);
    assert.equal(current.dgsn.num.percent, 51);
    assert.equal('zhiCast' in skill || 'zhiCast' in embedded || 'zhiCast' in current, false);
});

test('a missing population has no ranking tooltip while a genuine zero percentile does', () => {
    const context = {
        resObj: {},
        rankObj: {zhiCast: {num: {percent: 0, num: 0}, delay: {percent: 0, num: 12}}},
    };
    vm.runInNewContext(source.split('// part 1')[0], context);
    function renderRank(key) {
        const attributes = {};
        context.applySkillRank({
            css: (key, value) => { attributes[key] = value; },
            addClass: value => { attributes.class = value; },
            attr: (key, value) => { attributes[key] = value; },
        }, context.getSkillPercent('zhi', key));
        return attributes;
    }
    assert.deepEqual(renderRank('num'), {});
    assert.deepEqual(renderRank('delay'), {color: '#aaaaaa', class: 'stat-rank', percent: 0, num: 12});
});

test('online healer table shows standard parameters and ranks only the active player', () => {
    const labels = [];
    const ranked = [];
    const radios = [];
    const detailVisibility = [];
    const guideHidden = [];
    function element(selector) {
        return {
            text(value) { labels.push(value); return this; },
            find() { return this; }, first() { return this; },
            addClass() { return this; }, appendTo() { return this; },
            prependTo() { return this; }, empty() { return this; },
            prop(name, value) {
                if (selector === '#healing-guide' && name === 'hidden') guideHidden.push(value);
                return this;
            },
            toggle(value) { detailVisibility.push(value); return this; },
            on(event, callback) { radios.push(callback); return this; }
        };
    }
    const resObj = {overall: {playerID: '我', boss: '田承嗣'}, healer: {
        thps: {halfLifeSeconds: 50, share: .2, namedSkill: {'春泥护花（减伤）': {sum: 15, num: 1, percent: 1}}}, thpsCustom: {halfLifeSeconds: 3, share: 1},
        rhpsModelRevision: 2, table: [
            {name: '我', thps: 321, rhps: 222, hps: 30, ohps: 87, healEff: 23, heal: 70},
            {name: '另一人', thps: 113, rhps: 88, healEff: 20, heal: 50},
            {name: '*我（剑2）', occ: '2h', rhps: 415, thps: 456, sourceName: '我'},
        ]
    }};
    vm.runInNewContext(source.split('//part 3')[1].split('//part 4')[0], {
        $: element, resObj, getSkillPercent: (_, key) => key, applySkillRank: (_, key) => ranked.push(key)
    });
    assert.ok(labels.includes('标准 tHPS（半衰期 50 秒，q=0.2）'));
    assert.ok(labels.includes(321) && labels.includes(113));
    assert.ok(!labels.includes(415) && !labels.includes('*我（剑2）'));
    assert.ok(labels.includes('查看全程') && labels.includes('查看剑2') && !labels.includes('查看剑1'));
    assert.deepEqual(ranked, ['rhps', 'thps', 'hps', 'ohps']);
    assert.ok(labels.includes('春泥护花（减伤）') && labels.includes('100.0%'));
    assert.ok(labels.includes(30) && labels.includes(20) && !labels.includes(23));
    labels.length = 0;
    radios[1]();
    assert.deepEqual(labels, ['玩家名', 'rHPS', 'tHPS', '我', 415, 456]);
    assert.deepEqual(ranked, ['rhps', 'thps', 'hps', 'ohps']);
    assert.deepEqual(detailVisibility, [true, false]);
    assert.deepEqual(guideHidden, [false, false]);
    for (const [healer, hidden] of [[{}, true], [{rhpsModelRevision: 2}, false],
                                    [{thps: {halfLifeSeconds: 20, share: .2}}, false]]) {
        vm.runInNewContext(source.split('//part 3')[1].split('//part 4')[0], {
            $: element, resObj: {overall: {}, healer}
        });
        assert.equal(guideHidden.at(-1), hidden);
    }
});

function render(qixue, elements) {
    elements = elements || {
        '#data-4-t': {nodes: [], classes: new Set(['hidden'])},
        '#data-4-h': {nodes: [], classes: new Set()},
    };
    const context = {
        resObj: {qixue},
        document: {
            createTextNode: text => ({type: 'text', text}),
            createElement: tag => {
                assert.equal(tag, 'br');
                return {type: tag};
            },
        },
        $: selector => {
            assert.ok(Object.hasOwn(elements, selector));
            const element = elements[selector];
            const chain = {
                empty() { element.nodes = []; return chain; },
                addClass(name) { element.classes.add(name); return chain; },
                removeClass(name) { element.classes.delete(name); return chain; },
                append(node) {
                    assert.equal(typeof node, 'object', 'Names must be DOM text, never HTML strings');
                    assert.ok(node.type === 'text' || node.type === 'br');
                    element.nodes.push(node);
                    return chain;
                },
            };
            return chain;
        },
    };
    vm.runInNewContext(talentBlock, context, {timeout: 1000});
    return elements;
}

function snapshot(count) {
    return Object.assign({available: 1}, Object.fromEntries(
        Array.from({length: count}, (_, i) => [String(count - i), `奇穴${count - i}`])));
}

function visibleText(elements) {
    return elements['#data-4-t'].nodes.map(node => node.type === 'br' ? '\n' : node.text).join('');
}

for (const count of [9, 4, 10, 12, 6]) {
    test(`renders ${count} recorded slots in order, six per line`, () => {
        const elements = render(snapshot(count));
        const lines = visibleText(elements).split('\n');
        assert.deepEqual(lines.flatMap(line => line.split(',')),
            Array.from({length: count}, (_, i) => `奇穴${i + 1}`));
        assert.ok(lines.every(line => line.split(',').length <= 6));
        assert.equal(elements['#data-4-t'].classes.has('hidden'), false);
        assert.equal(elements['#data-4-h'].classes.has('hidden'), true);
    });
}

test('sparse slots and invalid values do not invent or stringify talents', () => {
    const elements = render({available: 1, '9': '  末项  ', '1': '首项', '2': null,
        '0': '忽略', '01': '忽略', '²': '忽略', note: '说明', '10': {},
        '3': '', '4': '  ', '5': 25, '-1': '忽略'});
    assert.equal(visibleText(elements), '首项,末项');
});

test('unavailable or empty snapshots keep the hint and clear stale names', () => {
    for (const value of [undefined, null, {}, [], {available: 1},
        {available: 0, '1': '部分信息'}, {available: 2, '1': '拒绝'},
        {available: '1', '1': '拒绝'}, {available: 1, '1': '  '}]) {
        const elements = render(value, render(snapshot(9)));
        assert.equal(visibleText(elements), '');
        assert.equal(elements['#data-4-t'].classes.has('hidden'), true);
        assert.equal(elements['#data-4-h'].classes.has('hidden'), false);
    }
});

test('names containing markup are text nodes and boolean availability works', () => {
    const name = '<img src=x onerror=alert(1)> & 测试';
    const elements = render({available: true, '1': name});
    assert.deepEqual(elements['#data-4-t'].nodes, [{type: 'text', text: name}]);
});
