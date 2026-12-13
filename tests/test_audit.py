import pytest

from tacet_radio.audit import audit, main
from tacet_radio.intake import hold_reason


def listing(uuid, **fields):
    return {
        'stationuuid': uuid, 'name': 'CBC Radio One Toronto', 'countrycode': 'CA',
        'url': f'https://radio.example/{uuid}', 'codec': 'AAC', 'bitrate': 48,
        'lastcheckok': 1, 'votes': 0, **fields,
    }


def station(id, uuid=None, *urls):
    return {'id': id, 'urls': urls, 'radiobrowser': {'stationuuid': uuid} if uuid else None}


@pytest.mark.parametrize(('fields', 'reason'), [
    ({'url': 'ftp://example.org/audio'}, 'invalid_url'),
    ({'url': 'https://example.org:bad/audio'}, 'invalid_url'),
    ({'url': 'https://user@example.org/audio'}, 'invalid_url'),
    ({'url': 'https://a.AH.fm/audio'}, 'excluded_host'),
    ({'url': 'https://farah.fm/audio'}, None),
    ({'name': '  TEST station '}, 'placeholder'),
    ({'name': 'Test Match Special'}, None),
    ({'lastcheckok': 0, 'codec': 'MP3'}, 'failed_check'),
    ({'codec': 'AAC,H.264'}, 'possible_video'),
    ({'codec': 'MP3', 'bitrate': 95}, 'low_mp3'),
    ({'codec': 'MP3', 'bitrate': 96}, None),
    ({'codec': 'MP3', 'bitrate': 0}, None),
])
def test_first_reason_to_defer(fields, reason):
    assert hold_reason(listing('a', **fields), defer_low_mp3=True) == reason


def test_compare_policies_without_merging_regional_services():
    rows = [listing('a'), listing('b', name='CBC Radio 1 Ottawa', bitrate=0, codec='UNKNOWN'),
            listing('c', name='CBC Music', bitrate=128), listing('d', name='World Service', codec='MP3')]
    result = audit(rows, [station('toronto', 'a'), station('world', 'd'), station('local')])
    assert result['candidates']['cbc_one_ca'] == ['CBC Radio 1 Ottawa', 'CBC Radio One Toronto']
    assert result['held_uuids'] == {'low_mp3': ['d']}
    assert result['lost_baseline_ids'] == ['world']
    assert result['scenarios']['allow_low_mp3']['lost_baseline_ids'] == []
    assert result['scenarios']['minimum_96'] == {
        'listings': 1, 'cbc_one_ca': [], 'lost_baseline_ids': ['toronto', 'world'],
    }


def test_stream_collisions_and_resolved_urls_are_only_evidence():
    rows = [listing('a', url_resolved='https://other.example/live'),
            listing('b', url='http://radio.example/a/')]
    result = audit(rows, [station('old', None, 'https://other.example/live'), station('new', 'b')])
    assert result['shared_normalized_streams'] == [['a', 'b']]
    assert result['candidates']['listings'] == 2
    assert result['baseline_after']['url_only'] == ['old']
    assert result['baseline_after']['uuid_only'] == ['new']


def test_sparse_rows_do_not_discard_usable_listings():
    result = audit([{'name': 'Community', 'url': 'https://radio.example/live',
                     'stationuuid': 'a', 'lastcheckok': 1, 'languagecodes': None,
                     'bitrate': None}, {}], [])
    assert result['held_counts'] == {'missing_uuid': 1}
    assert result['candidates']['kbps'] == {'unknown': 1}
    assert result['candidates']['missing']['languagecodes'] == 1


def test_fetch_cannot_overwrite_default_catalog_without_comparison(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr('sys.argv', ['audit', '--fetch', 'data/catalog.json'])
    monkeypatch.setattr('tacet_radio.audit.RadioBrowserClient', lambda: pytest.fail('unexpected fetch'))
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2


def test_empty_snapshot_does_not_claim_filter_losses():
    result = audit([], [station('old')])
    assert result['baseline_before']['neither'] == ['old']
    assert result['lost_baseline_ids'] == []
