import requests

from tacet_radio import artwork
from tacet_radio.artwork import extract_image, fetch_homepage_image


class TestExtractImage:
    def test_og_preferred_over_twitter_and_touch(self):
        html = (
            '<meta property="og:image" content="https://cdn.example/og.png">'
            '<meta name="twitter:image" content="https://cdn.example/tw.png">'
            '<link rel="apple-touch-icon" href="/touch.png">'
        )
        assert extract_image(html, "https://station.example/") == (
            "https://cdn.example/og.png",
            "homepage-og",
        )

    def test_twitter_fallback_with_honest_source(self):
        html = '<meta name="twitter:image" content="https://cdn.example/tw.png">'
        assert extract_image(html, "https://x.example/") == (
            "https://cdn.example/tw.png",
            "homepage-twitter",
        )

    def test_apple_touch_icon_fallback_resolved_relative(self):
        html = '<link rel="apple-touch-icon" href="/icons/180.png">'
        assert extract_image(html, "https://x.example/page") == (
            "https://x.example/icons/180.png",
            "homepage-touch",
        )

    def test_content_before_property_order(self):
        html = '<meta content="https://cdn.example/og.png" property="og:image">'
        assert extract_image(html, "https://x.example/")[0] == "https://cdn.example/og.png"

    def test_protocol_relative_url(self):
        html = '<meta property="og:image" content="//cdn.example/og.png">'
        assert extract_image(html, "https://x.example/")[0] == "https://cdn.example/og.png"

    def test_data_uri_skipped(self):
        html = '<meta property="og:image" content="data:image/png;base64,AAAA">'
        assert extract_image(html, "https://x.example/") is None

    def test_no_image(self):
        assert extract_image("<html><head><title>hi</title></head></html>", "https://x.example/") is None

    def test_empty_content_skipped_to_next_candidate(self):
        html = (
            '<meta property="og:image" content="">'
            '<meta name="twitter:image" content="https://cdn.example/tw.png">'
        )
        assert extract_image(html, "https://x.example/")[0] == "https://cdn.example/tw.png"


class FakeResp:
    def __init__(self, body=b"", ctype="text/html; charset=utf-8", ok=True):
        self._body = body
        self.headers = {"Content-Type": ctype}
        self._ok = ok
        self.closed = False

    def raise_for_status(self):
        if not self._ok:
            raise requests.HTTPError("404")

    def iter_content(self, chunk_size=16384):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class TestFetchHomepageImage:
    def test_extracts_from_html(self, monkeypatch):
        body = b'<head><meta property="og:image" content="https://cdn.example/hero.png"></head>'
        monkeypatch.setattr(artwork.requests, "get", lambda *a, **k: FakeResp(body))
        assert fetch_homepage_image("https://x.example/") == (
            "https://cdn.example/hero.png",
            "homepage-og",
        )

    def test_non_html_content_type_closes_response(self, monkeypatch):
        resp = FakeResp(b"{}", "application/json")
        monkeypatch.setattr(artwork.requests, "get", lambda *a, **k: resp)
        assert fetch_homepage_image("https://x.example/") is None
        assert resp.closed

    def test_http_error_returns_none(self, monkeypatch):
        monkeypatch.setattr(artwork.requests, "get", lambda *a, **k: FakeResp(ok=False))
        assert fetch_homepage_image("https://x.example/") is None

    def test_connection_error_returns_none(self, monkeypatch):
        def boom(*a, **k):
            raise requests.ConnectionError("down")

        monkeypatch.setattr(artwork.requests, "get", boom)
        assert fetch_homepage_image("https://x.example/") is None

    def test_size_cap_bounds_reading(self, monkeypatch):
        og = b'<meta property="og:image" content="https://cdn.example/late.png">'
        body = b"x" * (300 * 1024) + og  # image tag beyond the 256KB cap
        monkeypatch.setattr(artwork.requests, "get", lambda *a, **k: FakeResp(body))
        assert fetch_homepage_image("https://x.example/") is None
