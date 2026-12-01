"""Build the loot page's WebP atlas from the official loot templates, item UI and icon tables.

Given the same unpacked client root as BuildLootCatalog and a UTF-8 icon.txt, first use
--write-paths to produce the texture list for the client's existing batch unpacker.
After extraction, run again without --write-paths. Pillow is only needed at build time.
"""
import argparse
import json
from pathlib import Path, PurePosixPath
import struct

from tools.BuildLootCatalog import RESOURCE, table


PROJECT = Path(__file__).resolve().parents[1]
TILE = 48
COLUMNS = 16
TABLES = {5: 'Other', 6: 'Custom_Weapon', 7: 'Custom_Armor', 8: 'Custom_Trinket'}
BOOK_TEMPLATE = '5/8029'
BOOK_NAMES = {'法藏因地', '四十八大愿上', '四十八大愿下'}


def icon_ids(client):
    catalog = json.loads((RESOURCE / 'luoyang_loot.json').read_text(encoding='utf-8'))
    required = {v['template'] for r in catalog.values() for v in r['variants']} | {BOOK_TEMPLATE}
    wanted = {}
    for kind, filename in TABLES.items():
        for row in table(client / f'settings/item/{filename}.tab'):
            template = f'{kind}/{row["ID"]}'
            if template in required:
                wanted[template] = row['UiID']
    ui_ids = set(wanted.values())
    icons = {r['ItemID']: int(r['IconID']) for r in table(client / 'ui/Scheme/Case/item.txt')
             if r['ItemID'] in ui_ids and r['IconID'].isdigit()}

    # One observed weapon box kept its template and icon through a client rename.
    # Resolve its observed name from the shipped earlier UI table.
    alias = '神兵玉匣·普通洛阳之战·招'
    alias_icon = next(int(r['IconID']) for r in table(RESOURCE / 'item.txt', 'utf-8-sig')
                      if r['Name'] == alias and r['IconID'].isdigit())
    output = {}
    for name, record in catalog.items():
        by_map = {}
        for mid in record['sources']:
            variants = [v['template'] for v in record['variants'] if int(mid) in v['maps']]
            if name in BOOK_NAMES:
                variants = [BOOK_TEMPLATE]
            if not variants and name == alias:
                by_map[mid] = alias_icon
            else:
                ids = {icons[wanted[t]] for t in variants}
                if len(ids) != 1:
                    raise ValueError(f'{mid}/{name} has ambiguous or missing icon IDs: {ids}')
                by_map[mid] = ids.pop()
        output[name] = by_map
    return output


def texture_sources(by_name, icon_table):
    selected = {i for by_map in by_name.values() for i in by_map.values()}
    textures = {}
    for row in table(icon_table, 'utf-8-sig'):
        if row['ID'].isdigit() and int(row['ID']) in selected:
            name = PurePosixPath(row['FileName'].replace('\\', '/'))
            textures[int(row['ID'])] = (PurePosixPath('ui/image/icon') / name, int(row['Frame']))
    if missing := selected.difference(textures):
        raise ValueError(f'Icons missing from the client icon table: {sorted(missing)}')
    return textures


def texture_frame(client, texture, frame):
    from PIL import Image

    # A .UITex contains a header followed by 20-byte frame records. Some .dds files
    # contain several icons; displaying or resizing the whole sheet shows the wrong item.
    layout = (client / texture).read_bytes()
    signature, width, height, frames = struct.unpack_from('<4I', layout)
    if signature & 0xffff != 0x4955 or not 0 <= frame < frames:
        raise ValueError(f'Invalid UI texture or frame: {texture} [{frame}]')
    x, y, w, h = struct.unpack_from('<4i', layout, 88 + frame * 20 + 4)
    if not (0 <= x < x + w <= width and 0 <= y < y + h <= height):
        raise ValueError(f'Invalid crop: {texture} [{frame}]')
    with Image.open(client / texture.with_suffix('.dds')) as sheet:
        # A client can store the DDS at a different resolution from the logical atlas.
        extent = (round(x * sheet.width / width), round(y * sheet.height / height),
                  round((x+w) * sheet.width / width), round((y+h) * sheet.height / height))
        return sheet.convert('RGBA').crop(extent).resize((TILE, TILE), Image.Resampling.LANCZOS)


def bundle(client, by_name, textures):
    from PIL import Image, ImageDraw

    ordered = sorted(set(textures.values()))
    slots = {entry: i for i, entry in enumerate(ordered, start=1)}
    rows = (len(ordered) + 1 + COLUMNS - 1) // COLUMNS
    atlas = Image.new('RGBA', (COLUMNS*TILE, rows*TILE))
    # Slot zero is a neutral placeholder for new items until the next catalogue build.
    fallback = ImageDraw.Draw(atlas)
    fallback.rounded_rectangle((1, 1, TILE-2, TILE-2), 5, fill='#e3e9e6', outline='#bdcdc5')
    fallback.polygon(((24, 10), (36, 24), (24, 38), (12, 24)), outline='#789387', width=2)
    for source, slot in slots.items():
        icon = texture_frame(client, *source)
        atlas.paste(icon, (slot % COLUMNS * TILE, slot // COLUMNS * TILE))

    items = {name: {mid: slots[textures[i]] for mid, i in maps.items()} for name, maps in by_name.items()}
    manifest = {'columns': COLUMNS, 'rows': rows, 'tile': TILE, 'items': items}
    output = PROJECT / 'serverFunc/resources/loot-icons.json'
    output.parent.mkdir(parents=True, exist_ok=True)
    atlas.save(PROJECT/'static/loot-icons.webp', lossless=True, method=6)
    output.write_text(json.dumps(manifest, ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8')
    print(f'{len(items)} item names, {len(ordered)} distinct icon frames, {COLUMNS} x {rows} tiles')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('client_root', type=Path)
    parser.add_argument('icon_table', type=Path)
    parser.add_argument('--write-paths', type=Path)
    args = parser.parse_args()
    by_name = icon_ids(args.client_root)
    textures = texture_sources(by_name, args.icon_table)
    if args.write_paths:
        paths = {p for texture, _ in textures.values() for p in (texture, texture.with_suffix('.dds'))}
        args.write_paths.write_text(''.join(f'{p}\n' for p in sorted(paths)), encoding='utf-8')
        print(f'{len(by_name)} names, {len(textures)} icon IDs, {len(paths)} source files')
    else:
        bundle(args.client_root, by_name, textures)


if __name__ == '__main__':
    main()
