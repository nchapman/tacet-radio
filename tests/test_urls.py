from tacet_radio.urls import normalize_url


class TestNormalizeUrl:
    def test_http_and_https_are_one_stream(self):
        assert normalize_url("http://h.example/stream") == normalize_url("https://h.example/stream")

    def test_default_ports_stripped(self):
        assert normalize_url("http://h.example:80/stream") == normalize_url("https://h.example/stream")
        assert normalize_url("https://h.example:443/stream") == normalize_url("https://h.example/stream")

    def test_non_default_port_kept(self):
        assert normalize_url("http://h.example:8000/stream") != normalize_url("http://h.example/stream")

    def test_trailing_slash_and_host_case(self):
        assert normalize_url("https://H.Example/stream/") == normalize_url("https://h.example/stream")

    def test_query_kept_fragment_dropped(self):
        assert normalize_url("https://h.example/s?token=abc#frag") == "h.example/s?token=abc"
        assert normalize_url("https://h.example/s?a=1") != normalize_url("https://h.example/s?a=2")

    def test_unusable_urls(self):
        assert normalize_url("") is None
        assert normalize_url("garbage") is None
        assert normalize_url("http://") is None

    def test_invalid_ports_are_unusable_not_fatal(self):
        assert normalize_url("http://h.example:99999/s") is None
        assert normalize_url("http://h.example:abc/s") is None
