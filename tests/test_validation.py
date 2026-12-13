import pytest

from tacet_radio import validation


def sample_cards():
    sample = {f'{group}-{i}': {'name': f'{group}-{i}', 'stratum': group, 'metadata': 'Music',
                               'metadata_url': 'https://radio.example', 'pages': []}
              for group in validation.STRATA for i in range(20)}
    view = {k: {'name': k, 'members': [k]} for k in sample}
    view['previous'] = {'members': ['old']}
    return sample, view


def test_shared_alternate_blocks_fresh_evaluation_before_search():
    sample, view = sample_cards()
    view['unique-19']['members'].append('old')
    with pytest.raises(ValueError, match='overlapping'):
        validation.prepare(sample, view, ['previous'], None, 0)


def test_only_search_when_neither_page_nor_metadata_has_text(monkeypatch):
    sample, view = sample_cards()
    sample['absent-0']['metadata'] = sample['absent-1']['metadata'] = ''
    page = {'final': 'https://radio.example/shows', 'text': 'Recorded sessions'}
    sample['absent-1']['pages'].append(page)

    def augment(empty, cards, token, limit):
        assert list(empty) == ['absent-0']
        return {'absent-0': {'metadata': '', 'pages': [page]}}, {'absent-0': {'sites': {page['final']: True}}}

    monkeypatch.setattr(validation, 'augment', augment)
    rows = validation.prepare(sample, view, ['previous'], None, 0)
    assert rows['absent-0']['sources'] == []
    assert rows['absent-0']['extra']['sources'] == rows['absent-1']['sources']
    assert 'extra' not in rows['absent-1']
