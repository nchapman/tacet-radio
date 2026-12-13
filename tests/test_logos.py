from io import BytesIO
import json
import sqlite3

from PIL import Image
import pytest

from tacet_radio import logos


def png(image):
    output = BytesIO()
    image.save(output, 'PNG')
    return output.getvalue()


def test_palette_ignores_transparency_and_groups_similar_shades_by_coverage():
    image = Image.new('RGBA', (100, 100), (255, 0, 0, 0))
    image.paste('#0044FF', (0, 0, 18, 100))
    image.paste('#0044FE', (18, 0, 30, 100))
    image.paste('#FF7700', (30, 0, 50, 100))
    image.paste('#FFFFFF', (50, 0, 55, 100))
    image.paste('#000000', (55, 0, 57, 100))
    assert logos.palette(image) == ['#0044FF', '#FF7700', '#FFFFFF']


def test_normalization_preserves_aspect_and_alpha_without_upscaling():
    image = Image.new('RGBA', (1200, 900), (0, 0, 255, 200))
    size, body, colors = logos.normalize(png(image))
    assert size == (512, 384) and colors == ['#0000FF']
    with Image.open(BytesIO(body)) as result:
        assert result.format == 'PNG' and result.getpixel((0, 0)) == (0, 0, 255, 200)
    assert logos.normalize(png(Image.new('RGB', (80, 80))))[0] == (80, 80)


@pytest.mark.parametrize('body', [b'<html>', b'<svg/>', png(Image.new('RGBA', (100, 100))),
                                  png(Image.new('RGB', (32, 32)))])
def test_skip_unsupported_empty_and_tiny_images(body):
    assert logos.normalize(body) is None


def test_preview_deduplicates_downloads_caches_failures_and_checks_assets(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / 'data'
    data.mkdir()
    icon, banner, broken = ('https://radio.example/' + n for n in ('logo', 'share', 'broken'))
    (data / 'homepages.json').write_text(json.dumps({'a': [{'og_image': banner}], 'b': [{'og_image': banner}]}))
    db = sqlite3.connect(data / 'registry.sqlite')
    db.execute('CREATE TABLE candidates (id, present, payload)')
    for key, url in [('a', icon), ('b', broken)]:
        db.execute('INSERT INTO candidates VALUES (?,1,?)', (key, json.dumps({'listings': {'x': {'favicon': url}}})))
    db.commit()
    db.close()
    calls = []

    def fetch(url, limit, *, page):
        assert page and limit == logos.LIMIT + 1
        calls.append(url)
        if url != broken:
            size = (640, 300) if url == banner else (200, 200)
            return png(Image.new('RGB', size, 'red')), None, url

    monkeypatch.setattr(logos, 'fetch', fetch)
    catalog = {'stations': [{'id': k, 'source_ids': [k]} for k in 'ab']}
    rows = {'a': {}, 'b': {}}
    logos.attach(catalog, rows, True)
    first, second = catalog['stations']
    assert first['artwork_colors'] == ['#FF0000']
    assert second['artwork'] is None and second['artwork_colors'] == []
    assert rows['b']['artwork']['sources']['favicon']['status'] == 'unavailable'
    assert rows['b']['artwork']['sources']['og_image']['status'] == 'ok'
    logos.attach(catalog, rows, False, retry_failed=True)
    logos.attach(catalog, rows, True)
    assert sorted(calls) == sorted([icon, banner, broken])
    calls.clear()

    def recovered(url, limit, *, page):
        calls.append(url)
        return png(Image.new('RGB', (128, 128), 'blue')), None, url

    monkeypatch.setattr(logos, 'fetch', recovered)
    logos.attach(catalog, rows, True, retry_failed=True)
    logos.attach(catalog, rows, False)
    assert calls == [broken]
    assert second['artwork_colors'] == ['#0000FF']
    (data / 'pipeline' / first['artwork']).write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='damaged artwork'):
        logos.attach(catalog, rows, False)


def test_retry_failed_does_not_redownload_unsuitable_images(tmp_path, monkeypatch):
    monkeypatch.setattr(logos, 'CACHE', tmp_path)
    url = 'https://radio.example/invalid'
    monkeypatch.setattr(logos, 'fetch', lambda *a, **kw: (b'<html>', None, url))
    assert logos.acquire(url, True)['status'] == 'unsuitable'
    monkeypatch.setattr(logos, 'fetch', lambda *a, **kw: pytest.fail('unexpected retry'))
    assert logos.acquire(url, True, retry_failed=True)['status'] == 'unsuitable'
