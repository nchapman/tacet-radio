"""Render offline contact sheets of aspect-rejected artwork from completed batches."""
from hashlib import sha256
from io import BytesIO
import json
import re

from PIL import Image, ImageDraw

from . import assemble, logos
from .util import write_json_atomic

OUTPUT = assemble.ROOT / 'artwork-review'
COLUMNS = 5
PAGE = COLUMNS * 8


def candidates(paths):
    for path in paths:
        batch = json.loads(path.read_text())
        for station in batch['catalog']['stations']:
            if station['artwork'] is not None:
                continue
            key = station['id']
            sources = batch['rows'][key]['artwork']['sources']
            for kind, record in sources.items():
                if record['status'] != 'ok' or logos.pick({kind: kind}, {kind: record}):
                    continue
                yield {'id': key, 'name': station['name'], 'batch': path.name, 'source': kind,
                       'url': record['url'], 'sha256': record['sha256'],
                       'width': record['width'], 'height': record['height']}


def thumbnail(item, size):
    checksum = item['sha256']
    if not re.fullmatch('[0-9a-f]{64}', checksum):
        raise ValueError(f"Invalid artwork hash: {item['id']}")
    path = logos.OUTPUT / f'{checksum}.png'
    body = path.read_bytes()
    if sha256(body).hexdigest() != checksum:
        raise ValueError(f'Damaged artwork: {path}')
    with Image.open(BytesIO(body), formats=('PNG',)) as image:
        if image.size != (item['width'], item['height']):
            raise ValueError(f'Artwork dimensions disagree: {path}')
        image.thumbnail(size, Image.Resampling.LANCZOS)
        return image.convert('RGBA')


def render(items, filename, *, overview=False):
    width, height = (220, 148) if overview else (310, 212)
    rows = (len(items) + COLUMNS - 1) // COLUMNS
    sheet = Image.new('RGB', (width * COLUMNS, height * rows), '#202328')
    draw = ImageDraw.Draw(sheet)
    for i, item in enumerate(items):
        x, y = i % COLUMNS * width, i // COLUMNS * height
        box = height - (27 if overview else 45)
        image = thumbnail(item, (width - 10, box - 5))
        draw.rectangle((x + 5, y + 5, x + width - 5, y + box), fill='#969696')
        sheet.paste(image, (x + (width - image.width) // 2, y + (box + 5 - image.height) // 2), image)
        label = f"#{item['index']:03} {item['source']}  {item['width']}x{item['height']}"
        draw.text((x + 6, y + box + 4), label, fill='white', font_size=14)
        if not overview:
            draw.text((x + 6, y + box + 23), item['id'], fill='#dddddd', font_size=12)
    sheet.save(OUTPUT / filename)


def main():
    paths = assemble.batch_paths()
    # Validate full coverage first; the assembled catalog omits raw sources and held stations.
    assemble.load(paths, partial=False)
    items = list(candidates(paths))
    if not items:
        raise ValueError('No aspect-rejected artwork found')
    OUTPUT.mkdir(parents=True, exist_ok=True)
    unique = {}
    for i, item in enumerate(items):
        item.update(index=i + 1, sheet=f'sheet-{i // PAGE + 1:02}.png', tile=i % PAGE + 1)
        unique.setdefault(item['sha256'], item)
    for start in range(0, len(items), PAGE):
        render(items[start:start + PAGE], items[start]['sheet'])
    # Sample evenly across distinct images, not repeated network logos.
    images = list(unique.values())
    count = min(30, len(images))
    sample = [images[i * len(images) // count] for i in range(count)]
    render(sample, 'overview.png', overview=True)
    write_json_atomic(OUTPUT / 'manifest.json', {'overview': [s['index'] for s in sample], 'items': items})
    print(f"{len({s['id'] for s in items})} stations; {len(items)} sources; {len(images)} distinct PNGs: {OUTPUT}")


if __name__ == '__main__':
    main()
