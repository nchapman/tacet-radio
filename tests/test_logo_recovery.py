from copy import deepcopy
from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageDraw
import pytest

from tacet_radio.logo_recovery import recover


STATION = {'id': 'a', 'name': 'Radio A', 'artwork': None, 'artwork_colors': []}


def logo(size=(240, 120), color='red'):
    image = Image.new('RGBA', size)
    ImageDraw.Draw(image).polygon([(0, 0), (0, size[1]), (size[0], size[1] // 2)], fill=color)
    return image


def cache(root, image):
    output = BytesIO()
    image.save(output, format='PNG')
    body = output.getvalue()
    key = sha256(body).hexdigest()
    (root / 'artwork').mkdir(exist_ok=True)
    (root / 'artwork' / f'{key}.png').write_bytes(body)
    return {'status': 'ok', 'width': image.width, 'height': image.height, 'sha256': key,
            'url': 'https://example.org/logo.png', 'colors': ['#FE0000', '#111111']}


def row(**sources):
    return {'artwork': {'selected': None, 'sources': sources}}


def test_recover_prefers_favicon_without_modifying_inputs_or_png(tmp_path):
    icon = cache(tmp_path, logo())
    social = cache(tmp_path, logo((400, 200), 'blue'))
    source = row(og_image=social, favicon=icon)
    before = deepcopy((STATION, source))
    card = recover(STATION, source, tmp_path)
    assert card == dict(STATION, artwork=f"artwork/{icon['sha256']}.png", artwork_colors=icon['colors'])
    assert sha256((tmp_path / card['artwork']).read_bytes()).hexdigest() == icon['sha256']
    assert card['artwork_colors'] is not icon['colors']
    assert (STATION, source) == before
    assert recover(card, {}, tmp_path) == card


def test_fallback_to_explicit_social_logo(tmp_path):
    social = cache(tmp_path, logo())
    source = row(favicon={'status': 'unavailable'}, og_image=social)
    assert recover(STATION, source, tmp_path)['artwork'] == f"artwork/{social['sha256']}.png"


@pytest.mark.parametrize('url', ['share.png?logo=1', 'logo-banner.png', 'logo.png?fit=crop', 'click-logo.png'])
def test_reject_social_promotions_and_crops(tmp_path, url):
    social = cache(tmp_path, logo())
    social['url'] = 'https://example.org/' + url
    assert recover(STATION, row(og_image=social), tmp_path) == STATION


@pytest.mark.parametrize('size', [(120, 120), (160, 120), (160, 79), (401, 100), (100, 401)])
def test_only_reconsider_moderate_rectangles(tmp_path, size):
    assert recover(STATION, row(favicon=cache(tmp_path, logo(size))), tmp_path) == STATION


@pytest.mark.parametrize('kind', ['opaque', 'empty', 'tiny', 'padded', 'photo'])
def test_reject_non_logos(tmp_path, kind):
    image = Image.new('RGBA', (240, 120))
    if kind == 'opaque':
        image = image.convert('RGB')
    elif kind == 'tiny':
        ImageDraw.Draw(image).ellipse((0, 0, 20, 20), fill='red')
    elif kind == 'padded':
        ImageDraw.Draw(image).rectangle((30, 30, 210, 90), fill='red')
    elif kind == 'photo':
        # Transparent cutout with a continuous gradient instead of flat colors.
        image = logo()
        for y in range(image.height):
            for x in range(image.width):
                image.putpixel((x, y), (x, y, 0, image.getpixel((x, y))[3]))
    assert recover(STATION, row(favicon=cache(tmp_path, image)), tmp_path) == STATION


@pytest.mark.parametrize('error', ['Invalid artwork hash', 'Damaged artwork', 'Artwork dimensions disagree'])
def test_fail_closed_on_inconsistent_cache(tmp_path, error):
    icon = cache(tmp_path, logo())
    if error == 'Invalid artwork hash':
        icon['sha256'] = '../outside'
    elif error == 'Damaged artwork':
        (tmp_path / 'artwork' / f"{icon['sha256']}.png").write_bytes(b'wrong')
    else:
        icon['width'] += 1
    with pytest.raises(ValueError, match=error):
        recover(STATION, row(favicon=icon), tmp_path)
