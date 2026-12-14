"""Reproduce the 10121 overlay from an HD settings/NpcTemplate directory."""
import argparse
import json
from pathlib import Path

from tools.ValidateLuoyangNpcDefense import OUTPUT, extract, verify


def delta(root):
    result = {'clientVersion': '1.6.0.10121', 'gameEdition': 162, 'sources': {}, 'changes': {}}
    for mid, prefix, label in [('828', '', 'ten_'), ('835', '25RenPuTong', ''), ('836', '25RenYingXiong', 'heroic_')]:
        source = root / (prefix + 'LuoYangZhiZhan') / 'sNpcTemplate.tab'
        fresh = extract(source, mid, result['clientVersion'])
        base = json.loads(OUTPUT.with_name(f'luoyang_{label}npc_defense.json').read_text(encoding='utf-8'))
        verify(fresh)
        assert base['profiles'].keys() == fresh['profiles'].keys()
        result['sources'][mid] = {'raw': fresh['source']['sha256'], 'base': base['source']['sha256']}
        changes = {}
        for key, row in fresh['profiles'].items():
            old = base['profiles'][key]
            changed = {field: row[field] for field in ('level', 'maxLife', 'shieldBase') if row[field] != old[field]}
            if changed:
                changes[key] = changed
        result['changes'][mid] = changes
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    result = delta(args.source)
    path = OUTPUT.with_name('luoyang_10121_delta.json')
    if args.write:
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    assert result == json.loads(path.read_text(encoding='utf-8'))
    print({key: len(value) for key, value in result['changes'].items()})
