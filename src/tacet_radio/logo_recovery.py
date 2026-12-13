"""Recover transparent rectangular logos on validated preview cards, offline."""
from hashlib import sha256
from io import BytesIO
import re
from urllib.parse import unquote, urlsplit

from PIL import Image


def _logo(image):
    # Require both a substantial clear background and visible, solid ink.
    area = image.width * image.height
    alpha = image.getchannel('A')
    histogram = alpha.histogram()
    solid = sum(histogram[240:])
    if sum(histogram[:16]) < area * .25 or solid < area * .10:
        return False

    # Transparent padding around an otherwise solid panel isn't enough.
    left, top, right, bottom = alpha.point(lambda a: 255 if a >= 128 else 0).getbbox()
    if solid > (right - left) * (bottom - top) * .90:
        return False

    # Flat colors should recur exactly, unlike a photographic cutout. Ignore
    # antialiased edges and shadows when measuring the dominant colors.
    counts = [count for count, color in image.getcolors(area) if color[3] >= 240]
    return sum(sorted(counts, reverse=True)[:16]) >= solid * .40


def recover(station, row, root):
    """Prefer the feed favicon; social images need an explicit logo hint."""
    card = station.copy()
    if card['artwork'] is not None:
        return card
    for kind in ('favicon', 'og_image'):
        record = row['artwork']['sources'].get(kind)
        if not record or record['status'] != 'ok':
            continue
        size = record['width'], record['height']
        short, long = sorted(size)
        # Only reconsider aspect rejects from logos.pick, within the normalized cache bounds.
        if short < 80 or long > 512 or short * 4 >= long * 3 or long > short * 4:
            continue
        url = urlsplit(record['url'])
        path = unquote(url.path).lower()
        if kind == 'og_image' and ('logo' not in path or 'fit=crop' in url.query.lower()):
            continue
        if any(word in path for word in ('banner', 'background', 'button', 'click')):
            continue

        checksum = record['sha256']
        if not re.fullmatch('[0-9a-f]{64}', checksum):
            raise ValueError(f"Invalid artwork hash: {card['id']}")
        asset = f'artwork/{checksum}.png'
        body = (root / asset).read_bytes()
        if sha256(body).hexdigest() != checksum:
            raise ValueError(f'Damaged artwork: {asset}')
        with Image.open(BytesIO(body), formats=('PNG',)) as image:
            if image.size != size:
                raise ValueError(f'Artwork dimensions disagree: {asset}')
            if _logo(image.convert('RGBA')):
                card.update(artwork=asset, artwork_colors=record['colors'].copy())
                break
    return card
