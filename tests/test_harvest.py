import socket
from http.client import HTTPMessage

import pytest

from tacet_radio import harvest


def test_metadata_is_local_to_head_and_images_are_only_references():
    body = b'''<title>Latin &amp; Jazz</title><meta content="by DJs" name="description">
    <meta name="description" content="ignore"><meta property="og:description" content="Other">
    <meta property="og:image" content="../art.jpg"><meta name="twitter:description" content="Live">
    <body><meta property="og:title" content="unexpected">'''
    assert harvest.extract(body, HTTPMessage(), 'https://radio.test/a/page') == {
        'title': 'Latin & Jazz', 'description': 'by DJs', 'og_description': 'Other',
        'og_image': 'https://radio.test/art.jpg', 'twitter_description': 'Live'}


def test_decode_declared_encoding_and_bound_untrusted_descriptions():
    body = '<meta charset="windows-1252"><meta name="description" content="' + 'é' * 800 + '">'
    assert harvest.extract(body.encode('cp1252'), HTTPMessage(), 'http://radio.test')['description'] == 'é' * 500


@pytest.mark.parametrize('url', ['file:///etc/passwd', 'https://a:b@radio.test', 'http://localhost',
                                  'http://example.com:25','https://example.test:99999','https://host.test/\\a'])
def test_reject_invalid_targets(url):
    assert harvest.destination(url) is None


def test_nonstandard_stream_port_is_not_a_homepage_port():
    url = 'https://radio.test:8443/live'
    assert harvest.destination(url)
    assert not harvest.destination(url, page=True)


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.0.0.1', '100.64.0.1', '169.254.169.254', '224.0.0.1'])
def test_reject_even_one_nonpublic_answer_before_connect(monkeypatch, ip):
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args: [
        (None, None, None, None, (addr, 443)) for addr in ['8.8.8.8', ip]])
    monkeypatch.setattr(socket, 'socket', lambda *args: pytest.fail('unexpected socket'))
    conn = harvest.PublicConnection(harvest.destination('https://example.test'))
    with pytest.raises(OSError, match='public'):
        conn.connect()


def test_literal_public_ip_does_not_go_through_hostname_resolution(monkeypatch):
    connected = []

    class Connection:
        def settimeout(self, timeout):
            pass

        def connect(self, address):
            connected.append(address)

    monkeypatch.setattr(socket, 'getaddrinfo', lambda *args: pytest.fail('unexpected DNS'))
    monkeypatch.setattr(socket, 'socket', lambda *args: Connection())
    harvest.PublicConnection(harvest.destination('http://8.8.8.8:8000/live')).connect()
    assert connected == [('8.8.8.8', 8000)]
    with pytest.raises(OSError, match='public'):
        harvest.PublicConnection(harvest.destination('http://10.0.0.1/live')).connect()
    assert len(connected) == 1


def test_redirect_to_invalid_target_does_not_make_second_request(monkeypatch):
    calls = []

    def get(conn, target, *args):
        calls.append((conn.host, target))
        return 'http://example.test:25/foo'

    monkeypatch.setattr(harvest, '_get', get)
    assert harvest.fetch('https://example.test/path?a=b', 1000) is None
    assert calls == [('example.test', '/path?a=b')]


def test_evidence_distinguishes_pending_missing_and_failed_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(harvest, 'CACHE', tmp_path)
    calls = []
    monkeypatch.setattr(harvest, 'fetch', lambda url, *args, **kwargs: calls.append(url))
    group = {'listings': {'a': {'homepage': 'https://held.test', 'hold': 'blocked'}}}
    assert harvest.evidence(group) == []
    url = 'https://station.test/'
    group['listings']['b'] = {'homepage': url + '#section', 'hold': None}
    assert harvest.evidence(group) is None
    first = harvest.harvest(url)
    assert first['status'] == 'unavailable'
    assert harvest.evidence(group) == [first] == [harvest.harvest(url)]
    assert calls == [url]
