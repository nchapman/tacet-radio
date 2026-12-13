from http.client import HTTPMessage

import pytest

from tacet_radio import onair
from tacet_radio.harvest import IcyConnection, destination


def test_icy_requested_only_on_opt_in_connection(monkeypatch):
    conn = IcyConnection(destination('https://station.example'))
    sent = []
    monkeypatch.setattr(conn, 'send', sent.append)
    conn.request('GET', '/')
    assert b'Icy-MetaData: 1\r\n' in b''.join(sent)


def frame(text):
    content = f"StreamTitle='{text}';StreamUrl='';".encode()
    size = (len(content) + 15) // 16
    return b'audio' + bytes([size]) + content.ljust(size * 16, b'\0')


def test_title_preserves_apostrophes_and_requires_a_complete_frame():
    text = "O'Connor - Jours d'été"
    body = frame(text)
    assert onair.stream_title(body, '5') == text
    assert not onair.stream_title(body[:-1], '5')
    for interval in ('', '-1', '0', 'a', '1000'):
        assert not onair.stream_title(body, interval)


def test_wrapper_uses_first_target_and_cache_does_not_store_audio(monkeypatch, tmp_path):
    monkeypatch.setattr(onair, 'CACHE', tmp_path)
    calls = []
    url = 'https://station.example/list.pls'

    def fetch(target, limit, *, icy):
        assert icy
        calls.append(target)
        if target == url:
            return b'[playlist]\nFile1=https://stream.example/main\n', {}, url
        headers = HTTPMessage()
        headers['Icy-MetaInt'] = '5'
        headers['Icy-Name'] = 'FM'
        headers['Content-Type'] = 'audio/mpeg'
        return frame('Artist - Track'), headers, target

    monkeypatch.setattr(onair, 'fetch', fetch)
    row = onair.cached(url, 'first', True)
    assert row['title'] == 'Artist - Track' and row['name'] == 'FM'
    assert set(row) == {'title', 'name', 'observed_at', 'kind'}
    assert onair.cached(url, 'first', False) == row
    assert calls == [url, 'https://stream.example/main']
    with pytest.raises(ValueError, match='--live'):
        onair.cached(url, 'second', False)
