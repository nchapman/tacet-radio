import socket

import pytest

from tacet_radio.pilot import _PublicHTTPS, health_signal, main, observe, pilot_host, sample


def test_live_report_creates_missing_output_directory(tmp_path, monkeypatch):
    snapshot = tmp_path / 'snapshot.json'
    snapshot.write_text('[]')
    plan = tmp_path / 'triage.json'
    plan.write_text('{"queues": {}}')
    output = tmp_path / 'results' / 'pilot.json'
    monkeypatch.setattr('sys.argv', ['pilot', str(snapshot), str(plan), str(output), '--live'])
    main()
    assert output.is_file()


def entry(uid, host, **fields):
    return {'stationuuid': uid, 'url': f'https://{host}/radio', 'lastchecktime_iso8601': 'now',
            'lastcheckoktime_iso8601': 'now', **fields}


def test_sample_is_bounded_and_never_repeats_a_host_across_strata():
    rows = [entry('a', 'one.example', ssl_error=1), entry('b', 'one.example'),
            entry('c', 'two.example'), entry('d', 'three.example'), entry('e', 'four.example')]
    queues = {'ready': ['rb-a', 'rb-b', 'rb-c', 'rb-d'], 'sparse_metadata': ['rb-e']}
    expected = {'ssl_flag': [rows[0]], 'ordinary': [rows[2]], 'sparse': [rows[4]], 'check_gap': []}
    assert sample(rows[::-1], queues, size=1) == expected
    assert sample(rows, {}) == {key: [] for key in expected}


def test_missing_checks_are_not_a_clean_signal():
    assert health_signal({}) == 'check_gap'
    assert health_signal(entry('a', 'one.example', lastcheckoktime_iso8601='before')) == 'check_gap'


@pytest.mark.parametrize('url', ['http://radio.example/', 'https://localhost/', 'https://[::1]/',
                                 'https://127.0.0.1/', 'https://radio.example:8443/',
                                 'https://user@radio.example/', 'https://radio.example:bad/'])
def test_pilot_is_limited_to_standard_https_hostnames(url):
    assert pilot_host(url) is None
    with pytest.raises(ValueError):
        observe({'url': url})


def test_mixed_public_and_private_dns_answers_cancel_connection(monkeypatch):
    def resolve(host, port, family, type):
        return [(family, type, 6, '', (ip, port)) for ip in ('8.8.8.8', '127.0.0.1')]

    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    with pytest.raises(OSError, match='Not a public'):
        _PublicHTTPS('radio.example').connect()
