from hashlib import sha256
import json

from PIL import Image
import pytest

from tacet_radio import artwork_review as review


def test_review_preserves_every_source_and_maps_overview_to_sheet(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = review.assemble.ROOT
    assets = root / 'artwork'
    assets.mkdir(parents=True)
    path = assets / 'test.png'
    Image.new('RGBA', (120, 80), 'red').save(path)
    checksum = sha256(path.read_bytes()).hexdigest()
    path.rename(assets / f'{checksum}.png')
    banner = {'status': 'ok', 'url': 'https://example.org/banner', 'width': 120, 'height': 80,
              'sha256': checksum}
    sources = {'a': {'favicon': banner, 'og_image': banner}, 'b': {'og_image': banner},
               'c': {'favicon': {'status': 'unavailable'}, 'og_image': dict(banner, height=90)},
               'd': {'og_image': banner}}
    stations = [{'id': key, 'name': key, 'artwork': 'chosen.png' if key == 'd' else None} for key in sources]
    rows = {key: {'artwork': {'sources': options}} for key, options in sources.items()}
    batch = root / '0-4.json'
    batch.write_text(json.dumps({'catalog': {'stations': stations}, 'rows': rows}))
    (root / 'catalog-preview.json').write_text('unrelated')
    calls = []
    monkeypatch.setattr(review.assemble, 'load', lambda paths, partial: calls.append((paths, partial)))
    monkeypatch.setattr(review, 'PAGE', 2)
    review.main()
    assert calls == [([batch], False)]
    manifest = json.loads((review.OUTPUT / 'manifest.json').read_text())
    assert manifest['overview'] == [1]
    assert [(s['index'], s['id'], s['source'], s['sheet'], s['tile']) for s in manifest['items']] == [
        (1, 'a', 'favicon', 'sheet-01.png', 1), (2, 'a', 'og_image', 'sheet-01.png', 2),
        (3, 'b', 'og_image', 'sheet-02.png', 1)]
    for name in ('sheet-01.png', 'sheet-02.png', 'overview.png'):
        with Image.open(review.OUTPUT / name) as image:
            assert image.format == 'PNG' and (255, 0, 0) in image.get_flattened_data()


@pytest.mark.parametrize('checksum', ['../outside', 'a' * 64])
def test_invalid_or_damaged_asset_fails_offline(tmp_path, monkeypatch, checksum):
    monkeypatch.chdir(tmp_path)
    assets = review.logos.OUTPUT
    assets.mkdir(parents=True)
    if checksum.startswith('a'):
        (assets / f'{checksum}.png').write_bytes(b'wrong')
    with pytest.raises(ValueError, match='Invalid artwork hash|Damaged artwork'):
        review.thumbnail({'sha256': checksum, 'id': 'a'}, (100, 100))
