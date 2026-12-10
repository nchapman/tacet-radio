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


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get_json(self, path, params=None):
        self.calls.append((path, params))
        return self.responses.pop(0)


class TestResolveNomination:
    def test_falls_through_query_ladder(self):
        client = FakeClient([[], [cand("SomaFM Groove Salad", "http://ice2.somafm.com/groovesalad-128-aac")]])
        match = resolve_nomination(client, nom(name="SomaFM - Groove Salad"), pause=0)
        assert match["confidence"] == "exact"
        assert len(client.calls) == 2
        assert client.calls[1][1]["name"] == "SomaFM Groove Salad"

    def test_no_candidates_anywhere(self):
        client = FakeClient([[], [], []])
        assert resolve_nomination(client, nom(name="Unknown Station"), pause=0) is None
