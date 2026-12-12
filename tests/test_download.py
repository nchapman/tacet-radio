"""Exercise bounded downloads against real HTTP framing and sockets."""

import gzip
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import monotonic, sleep

import pytest

from tacet_radio.download import fetch
from tacet_radio.radiobrowser import USER_AGENT


PLAYLIST = b"#EXTM3U\n" + b"segment.ts\n" * 500
COMPRESSED = gzip.compress(PLAYLIST)


@pytest.fixture
def server():
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            try:
                self.respond()
            except OSError:  # The client deliberately closes before EOF.
                pass

        def respond(self):
            if self.path in ("/huge", "/loop", "/external"):
                self.send_response(302)
                target = {"/huge": "audio?q=1", "/loop": "/loop", "/external": "file:///tmp/test"}
                self.send_header("Location", target[self.path])
                self.send_header("Content-Length", str(1 << 30))
                self.end_headers()
                if self.path == "/huge":
                    # Never finish the redirect body. Draining it would time out.
                    self.wfile.write(b"x" * 65536)
                    self.connection.settimeout(2)
                    self.connection.recv(1)
                return
            if self.path == "/slow-headers":
                for byte in b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nx":
                    self.wfile.write(bytes([byte]))
                    sleep(0.04)
                return
            if self.path.startswith("/gzip"):
                body = COMPRESSED
                self.send_response(206 if self.path == "/gzip-partial" else 200)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                if self.path == "/gzip-truncated":
                    body = body[:-1]
                if self.path == "/gzip-corrupt":
                    body = body[:-8] + bytes(8)
                if self.path == "/gzip-trailing":
                    body += b"junk"
                if self.path == "/gzip-wire":
                    body = gzip.compress(b"#EXTM3U\n")
                length = len(body) + 1 if self.path == "/gzip-short" else len(body)
                self.send_header("Content-Length", str(length))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response({"/partial": 206, "/error": 404}.get(self.path, 200))
            self.send_header("X-Agent", self.headers.get("User-Agent", ""))
            if self.path == "/playlist":
                self.send_header("Content-Type", "audio/x-mpegurl")
                self.end_headers()
                self.wfile.write(b"x" * 70000)
                return
            if self.path in ("/live", "/low-rate", "/too-small"):
                self.send_header("Content-Type", "audio/aac")
                self.end_headers()
                size = {"/low-rate": 4096, "/too-small": 4095}.get(self.path, 32768)
                self.wfile.write(b"x" * 2048)
                sleep(0.02)
                self.wfile.write(b"x" * (size - 2048))
                self.connection.settimeout(2)
                self.connection.recv(1)
                return
            if self.path == "/range":
                self.send_header("Content-Range", "bytes 0-3/12")
            if self.path == "/short":
                self.send_header("Content-Length", "5")
            if self.path == "/audio?q=1":
                self.send_header("Content-Length", "4")
            if self.path.startswith("/chunked"):
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if self.path == "/slow-body":
                for _ in range(40):
                    self.wfile.write(b"x")
                    sleep(0.04)
            elif self.path.startswith("/chunked"):
                self.wfile.write(b"4\r\ndata\r\n")
                if self.path == "/chunked":
                    self.wfile.write(b"0\r\n\r\n")
            else:
                self.wfile.write(b"data")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = Thread(target=httpd.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}", paths
        finally:
            httpd.shutdown()
            thread.join()


def test_redirect_ignores_huge_body_and_returns_final_url_and_headers(server):
    base, paths = server
    body, url, headers = fetch(base + "/huge", (1, 1), 5, complete=True)
    assert paths == ["/huge", "/audio?q=1"]
    assert body == b"data"
    assert url == base + "/audio?q=1"
    assert headers.get("x-AGENT") == USER_AGENT


def test_redirect_limit(server):
    base, paths = server
    assert fetch(base + "/loop", (1, 1), 4, complete=False) is None
    assert paths == ["/loop"] * 6


@pytest.mark.parametrize("path", ["/slow-body", "/slow-headers"])
def test_trickle_cannot_extend_deadline(server, path):
    base, _ = server
    start = monotonic()
    assert fetch(base + path, (0.2, 0.2), 64, complete=False) is None
    assert monotonic() - start < 1


@pytest.mark.parametrize("path", ["/audio?q=1", "/chunked", "/eof"])
def test_prefix_and_complete_caps(server, path):
    base, _ = server
    url = base + path
    assert fetch(url, (1, 1), 3, complete=False)[0] == b"dat"
    assert fetch(url, (1, 1), 4, complete=True) is None
    assert fetch(url, (1, 1), 5, complete=True)[0] == b"data"


@pytest.mark.parametrize("path", ["/partial", "/range", "/short", "/chunked-short", "/error", "/external"])
def test_reject_incomplete_or_invalid_download(server, path):
    base, _ = server
    assert fetch(base + path, (1, 1), 8, complete=True) is None


@pytest.mark.parametrize("url", ["file:///tmp/test", "http://bad host/", "https://h:bad/", "http://[bad"])
def test_bad_url(url):
    assert fetch(url, (1, 1), 8, complete=False) is None


def test_connect_timeout_bounds_dns_wait(monkeypatch):
    release = Event()

    def slow_lookup(*args, **kwargs):
        release.wait(2)
        raise socket.gaierror()

    monkeypatch.setattr(socket, "getaddrinfo", slow_lookup)
    start = monotonic()
    try:
        assert fetch("http://slow.invalid/", (0.1, 1), 4, complete=False) is None
        assert monotonic() - start < 1
    finally:
        release.set()


def test_live_audio_prefix_does_not_wait_for_full_cap(server):
    base, _ = server
    assert fetch(base + "/live", (1, 0.3), 65536, complete=False)[0] == b"x" * 32768
    assert fetch(base + "/live", (1, 0.3), 65536, complete=True) is None


def test_playlist_prefix_keeps_full_probe_budget(server):
    base, _ = server
    assert len(fetch(base + "/playlist", (1, 1), 65536, complete=False)[0]) == 65536


def test_unicode_request_target_preserves_existing_escapes(server):
    base, paths = server
    url = base + "/café live%3d1?q=音&token=a%2Fb+z"
    assert fetch(url, (1, 1), 8, complete=False)
    assert paths == ["/caf%C3%A9%20live%3d1?q=%E9%9F%B3&token=a%2Fb+z"]


def test_deadline_keeps_only_useful_prefixes(server):
    base, _ = server
    timeout = (1, 0.2)
    assert fetch(base + "/low-rate", timeout, 65536, complete=False)[0] == b"x" * 4096
    assert fetch(base + "/too-small", timeout, 65536, complete=False) is None
    assert fetch(base + "/low-rate", timeout, 65536, complete=True) is None


@pytest.mark.parametrize("complete", [False, True])
def test_gzip_playlist_requires_complete_bounded_body(server, complete):
    base, _ = server
    cap = len(PLAYLIST) + 1
    assert fetch(base + "/gzip", (1, 1), cap, complete=complete)[0] == PLAYLIST
    assert fetch(base + "/gzip", (1, 1), len(PLAYLIST), complete=complete) is None
    assert fetch(base + "/gzip", (1, 1), 256, complete=complete) is None
    assert fetch(base + "/gzip-wire", (1, 1), 16, complete=complete) is None
    for path in ("/gzip-partial", "/gzip-short", "/gzip-truncated", "/gzip-trailing", "/gzip-corrupt"):
        assert fetch(base + path, (1, 1), cap, complete=complete) is None
