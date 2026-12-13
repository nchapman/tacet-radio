"""Bounded station artwork for unpublished catalog previews."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps

from .harvest import destination, fetch
from .util import write_json_atomic

CACHE = Path('.cache/radio-art-v1')
OUTPUT = Path('data/pipeline/artwork')
LIMIT = 3 * 1024 * 1024


def palette(image: Image.Image) -> list[str]:
    sample = image.copy()
    sample.thumbnail((128, 128), Image.Resampling.BOX)
    pixels = bytearray()
    for r, g, b, alpha in sample.get_flattened_data():
        if alpha >= 128:
            pixels.extend((r, g, b))
    if not pixels:
        return []
    rgb = Image.frombytes('RGB', (len(pixels) // 3, 1), bytes(pixels))
    indexed = rgb.quantize(colors=16, dither=Image.Dither.NONE)
    colors = indexed.getpalette()
    # Combine nearby shades so compression and antialiasing don't fill the palette.
    groups = {}
    for count, index in sorted(indexed.getcolors(), reverse=True):
        color = tuple(colors[index * 3:index * 3 + 3])
        for other in groups:
            if sum((a - b) ** 2 for a, b in zip(color, other)) < 40 ** 2:
                color = other
                break
        groups[color] = groups.get(color, 0) + count
    ranked = sorted(groups, key=groups.get, reverse=True)
    return ['#%02X%02X%02X' % c for c in ranked[:3] if groups[c] >= rgb.width * .01]


def normalize(body):
    if len(body) > LIMIT:
        return None
    try:
        with Image.open(BytesIO(body), formats=('JPEG', 'PNG', 'WEBP', 'GIF', 'ICO')) as source:
            if min(source.size) < 64 or source.width * source.height > 12_000_000:
                return None
            source.thumbnail((512, 512), Image.Resampling.LANCZOS)
            image = ImageOps.exif_transpose(source).convert('RGBA')
            if not image.getbbox():
                return None
            image.info.clear()
            output = BytesIO()
            image.save(output, format='PNG')
            return image.size, output.getvalue(), palette(image)
    except (OSError, ValueError, SyntaxError, OverflowError, Image.DecompressionBombError):
        return None


def acquire(url, live, *, retry_failed=False):
    record = CACHE / (sha256(url.encode()).hexdigest() + '.json')
    if record.exists():
        result = json.loads(record.read_text())
        if result.get('url') != url:
            raise ValueError(f'Artwork cache mismatch: {record}')
        if result.get('status') == 'ok':
            key = result['sha256']
            if len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
                raise ValueError(f'Invalid artwork digest: {record}')
            asset = OUTPUT / f'{key}.png'
            if asset.exists() and sha256(asset.read_bytes()).hexdigest() == key:
                return result
        elif not (live and retry_failed and result.get('status') == 'unavailable'):
            return result
    if not live:
        raise ValueError(f'Missing or damaged artwork for {record}; run pipeline --live')
    result = {'url': url, 'status': 'unavailable'}
    response = fetch(url, LIMIT + 1, page=True)
    if response:
        body, _, final = response
        result.update(final=final, status='unsuitable')
        decoded = normalize(body)
        if decoded:
            (width, height), png, colors = decoded
            key = sha256(png).hexdigest()
            with NamedTemporaryFile(dir=OUTPUT, delete=False) as tmp:
                tmp.write(png)
            Path(tmp.name).replace(OUTPUT / f'{key}.png')
            result.update(status='ok', sha256=key, width=width, height=height, colors=colors)
    write_json_atomic(record, result)
    return result


def candidates(station, homepages, db):
    # Limit each source to one URL. Prefer the feed-specific listing over social banners.
    options = {}
    for key in station['source_ids']:
        entry = db.execute('SELECT payload FROM candidates WHERE id=? AND present=1', (key,)).fetchone()
        if not entry:
            raise ValueError(f'Missing active registry source: {key}')
        listings = json.loads(entry[0])['listings'].values()
        for listing in listings:
            url = listing.get('favicon')
            if not listing.get('hold') and url and destination(url, page=True):
                options.setdefault('favicon', url)
        for page in homepages.get(key, []):
            url = page.get('og_image')
            if url and destination(url, page=True):
                options.setdefault('og_image', url)
    return options


def pick(options, records):
    choices = []
    for kind, url in options.items():
        item = records[url]
        if item['status'] != 'ok':
            continue
        short, long = sorted((item['width'], item['height']))
        # Wide social cards are often presenter photos or promotional banners.
        if short * 4 >= long * 3:
            choices.append((min(short, 256), kind == 'favicon', kind))
    if not choices:
        return None
    return max(choices)[2]


def attach(catalog, rows, live, *, retry_failed=False):
    if not catalog['stations']:
        return
    homepages = json.loads(Path('data/homepages.json').read_text())
    db = sqlite3.connect('file:data/registry.sqlite?mode=ro', uri=True)
    try:
        options = {s['id']: candidates(s, homepages, db) for s in catalog['stations']}
    finally:
        db.close()
    urls = sorted({url for group in options.values() for url in group.values()})
    CACHE.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        downloads = pool.map(lambda url: acquire(url, live, retry_failed=retry_failed), urls)
        records = dict(zip(urls, downloads))
    for station in catalog['stations']:
        key = station['id']
        group = options[key]
        kind = pick(group, records)
        rows[key]['artwork'] = {'selected': kind, 'sources': {k: records[url] for k, url in group.items()}}
        selected = records[group[kind]] if kind else None
        station['artwork'] = f"artwork/{selected['sha256']}.png" if selected else None
        station['artwork_colors'] = selected['colors'] if selected else []
