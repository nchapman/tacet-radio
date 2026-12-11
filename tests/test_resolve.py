import requests

from tacet_radio.resolve import resolve_nomination, score_match, search_queries


def nom(name="Groove Salad", urls=("http://ice2.somafm.com/groovesalad-128-aac",), homepage=None):
    return {"name": name, "urls": list(urls), "homepage": homepage}


def cand(name, url, homepage=None, **extra):
    return {"name": name, "url_resolved": url, "homepage": homepage, **extra}


class TestSearchQueries:
    def test_ladder(self):
        assert search_queries("SomaFM - Groove Salad") == [
            "SomaFM - Groove Salad",
            "SomaFM Groove Salad",
            "SomaFM",
        ]

    def test_simple_name_no_duplicates(self):
        assert search_queries("KEXP") == ["KEXP"]


class TestScoreMatch:
    def test_url_match_is_exact_even_with_odd_name(self):
        match = score_match(
            nom(name="GS", urls=["https://ice2.somafm.com/groovesalad-128-aac"]),
            [cand("SomaFM Groove Salad (128k MP3)", "http://ice2.somafm.com/groovesalad-128-aac")],
        )
        assert match["confidence"] == "exact"

    def test_strong_name_match(self):
        match = score_match(
            nom(name="Nightwave Plaza", urls=["http://other/stream"]),
            [cand("Nightwave Plaza", "http://upstream/plaza")],
        )
        assert match["confidence"] == "strong"

    def test_weak_match_flagged_not_hidden(self):
        match = score_match(
            nom(name="NTS 1 London", urls=["http://other/nts"]),
            [cand("NTS Radio 1", "http://upstream/nts1")],
        )
        assert match is not None
        assert match["confidence"] == "weak"

    def test_below_threshold_unresolved(self):
        assert score_match(nom(name="FIP"), [cand("Totally Different", "http://x/y")]) is None

    def test_best_candidate_wins(self):
        match = score_match(
            nom(name="FIP"),
            [cand("FIP Jazz", "http://a/fipjazz"), cand("FIP", "http://a/fip")],
        )
        assert match["station"]["name"] == "FIP"

    def test_homepage_bonus_breaks_tie(self):
        match = score_match(
            nom(name="Some Radio", homepage="https://someradio.com"),
            [
                cand("Some Radio", "http://a/1", homepage="https://elsewhere.com"),
                cand("Some Radio", "http://a/2", homepage="https://someradio.com"),
            ],
        )
        assert match["station"]["url_resolved"] == "http://a/2"

    def test_empty_candidates(self):
        assert score_match(nom(), []) is None

    def test_generic_only_names_do_not_match(self):
        # "FM" normalizes to nothing; must not score 1.0 via empty-string seq
        match = score_match(nom(name="FM", urls=["http://x/f"]), [cand("Radio", "http://y/r")])
        assert match is None


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get_json(self, path, params=None):
        self.calls.append((path, params))
        return self.responses.pop(0)


class TestResolveNomination:
    def test_falls_through_query_ladder(self):
        client = FakeClient(
            [[], [], [cand("SomaFM Groove Salad", "http://ice2.somafm.com/groovesalad-128-aac")]]
        )
        match = resolve_nomination(client, nom(name="SomaFM - Groove Salad"), pause=0)
        assert match["confidence"] == "exact"
        assert len(client.calls) == 3
        assert client.calls[2][1]["name"] == "SomaFM Groove Salad"

    def test_no_candidates_anywhere(self):
        client = FakeClient([[], [], [], []])
        assert resolve_nomination(client, nom(name="Unknown Station"), pause=0) is None


class TestIdentityPrecision:
    """Regression: wrong identities that the old char-similarity attached as strong."""

    def test_prefix_substring_not_strong(self):
        # "tm radio" is a substring of "gtm radio" — different stations
        match = score_match(nom(name="TM Radio", urls=["http://x/tm"]),
                            [cand("GTM Radio", "http://y/gtm")])
        assert match is None or match["confidence"] != "strong"

    def test_different_station_not_strong(self):
        match = score_match(nom(name="Great Big Radio", urls=["http://x/gb"]),
                            [cand("Greatest Hits Radio", "http://y/gh")])
        assert match is None or match["confidence"] != "strong"

    def test_sibling_channel_not_strong(self):
        match = score_match(nom(name="Jazz Radio - Afro Jazz", urls=["http://x/afro"]),
                            [cand("Jazz Radio Soul", "http://y/soul")])
        assert match is None or match["confidence"] != "strong"

    def test_bbc_1dance_not_radio_one(self):
        match = score_match(nom(name="BBC - Radio 1Dance", urls=["http://x/1dance"]),
                            [cand("BBC Radio One", "http://y/one")])
        assert match is None or match["confidence"] != "strong"


class TestNormalizationKeepsCorrectMatches:
    """Regression: correct matches that stricter rules must NOT demote."""

    def test_accent_folding(self):
        match = score_match(nom(name="FIP Nouveautes", urls=["http://x/n"]),
                            [cand("FIP Nouveautés", "http://y/n")])
        assert match["confidence"] == "strong"

    def test_underscore_separator(self):
        match = score_match(nom(name="AtomiK_RadiO", urls=["http://x/a"]),
                            [cand("Atomik Radio", "http://y/a")])
        assert match["confidence"] == "strong"

    def test_fm_radio_synonym(self):
        match = score_match(nom(name="OpenLab FM", urls=["http://x/o"]),
                            [cand("OpenLab Radio", "http://y/o")])
        assert match["confidence"] == "strong"

    def test_frequency_suffix(self):
        match = score_match(nom(name="Three D Radio 93.7 FM", urls=["http://x/3d"]),
                            [cand("Three D Radio", "http://y/3d")])
        assert match["confidence"] == "strong"

    def test_concatenated_words(self):
        match = score_match(nom(name="After Hours FM", urls=["http://x/ah"]),
                            [cand("AFTERHOURS | AH.FM", "http://y/ah")])
        assert match["confidence"] == "strong"

    def test_mountain_chill_callsign_suffix(self):
        match = score_match(nom(name="Mountain Chill", urls=["http://x/mc"]),
                            [cand("KRKQ - Mountain Chill 95.5 FM", "http://y/mc")])
        assert match["confidence"] == "strong"


class TestVariantQuality:
    def test_near_tie_prefers_higher_bitrate(self):
        match = score_match(
            nom(name="SomaFM - Secret Agent", urls=["http://x/sa"]),
            [cand("SomaFM Secret Agent (32k AAC)", "http://y/sa32", codec="AAC", bitrate=32),
             cand("SomaFM Secret Agent (128k MP3)", "http://y/sa128", codec="MP3", bitrate=128)],
        )
        assert match["station"]["bitrate"] == 128

    def test_exact_name_beats_extra_token_channel(self):
        match = score_match(
            nom(name="SomaFM - Groove Salad", urls=["http://x/gs"]),
            [cand("SomaFM - Groove Salad Classic", "http://y/gsc", bitrate=128),
             cand("SomaFM Groove Salad", "http://y/gs", bitrate=128)],
        )
        assert match["station"]["name"] == "SomaFM Groove Salad"


class TestByUrlFirst:
    def test_byurl_hit_is_exact_without_search(self):
        client = FakeClient([[cand("Intergalactic FM Disco Fetish", "http://ifm/df", bitrate=320)]])
        match = resolve_nomination(client, nom(name="IntergalacticFM - Disco Fetish", urls=["http://ifm/df"]), pause=0)
        assert match["confidence"] == "exact"
        assert len(client.calls) == 1
        assert client.calls[0][0].startswith("/json/stations/byurl/")

    def test_byurl_empty_falls_back_to_search(self):
        client = FakeClient([[], [cand("Some Station", "http://y/s")]])
        match = resolve_nomination(client, nom(name="Some Station", urls=["http://x/s"]), pause=0)
        assert match is not None
        assert client.calls[1][0] == "/json/stations/search"

    def test_byurl_error_falls_back_to_search(self):
        class ErrClient(FakeClient):
            def get_json(self, path, params=None):
                if path.startswith("/json/stations/byurl/"):
                    raise ConnectionError("mirrors down")
                return super().get_json(path, params)

        client = ErrClient([[cand("Some Station", "http://y/s")]])
        match = resolve_nomination(client, nom(name="Some Station", urls=["http://x/s"]), pause=0)
        assert match is not None

    def test_byurl_404_moves_to_next_url(self):
        class Client404(FakeClient):
            def get_json(self, path, params=None):
                self.calls.append((path, params))
                if path.startswith("/json/stations/byurl/"):
                    if path.endswith("miss"):
                        resp = requests.Response()
                        resp.status_code = 404
                        raise requests.HTTPError(response=resp)
                    return []  # second URL: clean miss
                return [cand("Found Station", "http://y/f")]

        client = Client404([])
        match = resolve_nomination(
            client, nom(name="Found Station", urls=["http://x/miss", "http://x/miss2"]), pause=0
        )
        assert match is not None
        assert sum(1 for p, _ in client.calls if "byurl" in p) == 2

    def test_byurl_other_http_error_falls_back_to_search(self):
        class Err500(FakeClient):
            def get_json(self, path, params=None):
                if path.startswith("/json/stations/byurl/"):
                    resp = requests.Response()
                    resp.status_code = 500
                    raise requests.HTTPError(response=resp)
                return [cand("Found Station", "http://y/f")]

        client = Err500([])
        match = resolve_nomination(client, nom(name="Found Station", urls=["http://x/s"]), pause=0)
        assert match is not None

    def test_byurl_percent_encodes_url(self):
        client = FakeClient([[], [], []])
        resolve_nomination(client, nom(name="X", urls=["https://s3.radio.co/scfd7273b2/listen"]), pause=0)
        assert "https%3A%2F%2Fs3.radio.co%2Fscfd7273b2%2Flisten" in client.calls[0][0]
