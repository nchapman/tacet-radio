import pytest

from tacet_radio.release_policy import hold_reason


@pytest.mark.parametrize('key', [
    'aw_0_req.userConsentV2', 'aw_0_req.userConsent', 'consent',
    'gdpr_consent', 'us_privacy', 'LiStEnErId', 'listen%65rid',
    'playSessionID', 'listeningSessionID', 'downloadSessionID', 'session', 'session_id',
    'wsSession', 'wsIPSercert', 'nyprBrowserId', '_ga', 'Signature', 'Key-Pair-Id',
    'token', 'rj-tok', 'aw_0_req_lsid', 'aw_0_1st.skey', 'triton-uid', 'dlid', 'UID', 'usid', 'sbmid',
])
def test_nonempty_identifiers_are_held_without_echoing_the_url(key):
    url = f'https://radio.example/live?{key}=&{key}=synthetic&{key}='
    reason = hold_reason({'id': 'any'}, url)
    assert reason and 'synthetic' not in reason and 'radio.example' not in reason


@pytest.mark.parametrize('query', [
    'aw_0_req.userConsentV2=&listenerid=&uid', 'sid=1&rid=123&aw_0_req.gdpr=1',
    'id=s123&partnerId=app&aw_0_1st.playerid=web&aw_0_1st.stationId=123',
    'ref=uid&uuid=station&zt=route&mp=stream',
])
def test_routing_and_empty_fields_are_not_captures(query):
    assert hold_reason({}, f'https://radio.example/live?{query}') is None


def test_signed_edge_token_is_not_a_permanent_route():
    assert hold_reason({}, 'https://stream.example/live?zt=eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjF9.signature')
    assert not hold_reason({}, 'https://stream.example/live?zt=route')


def test_malformed_host_is_held_before_probing():
    assert hold_reason({}, 'https://[::1/live') == 'invalid-url'


def test_redirect_session_ids_are_not_station_selectors():
    assert hold_reason({}, 'https://d111.rndfnk.com/live?sid=synthetic-session&token=route')
    assert hold_reason({}, 'https://test.stream.laut.fm/live?t302=1&uuid=synthetic')


def test_hair_metal_is_only_wrong_for_blues_rock_even_after_release_id_change():
    key = 'rb-92cc3af2-7f3f-4104-a368-15499aea12d2'
    wrong = 'https://stream.rockantenne.de/hair-metal/stream/mp3?ref=web'
    for station in [{'id': key}, {'id': key.replace('rb-', 'tacet-')}, {'source_ids': [key]}]:
        assert hold_reason(station, wrong)
        assert hold_reason(station, wrong.replace('hair-metal', 'blues-rock')) is None
    assert hold_reason({'id': 'hair-metal'}, wrong) is None


def test_ukulele_bumper_and_its_wrapper_are_not_independent_streams():
    station = {'id': 'rb-36b2caa4-41e0-11e9-aa55-52543be04c81'}
    assert hold_reason(station, 'https://tunein-ondemand.cdnstream1.com/multi_bump_sonic_pre_pre.mp3')
    wrapper = 'http://opml.radiotime.com/Tune.ashx?partnerId=app&id=s205522'
    assert hold_reason(station, wrapper)
    assert hold_reason(station, wrapper.replace('s205522', 's123')) is None
    assert hold_reason(station, 'https://radio.example/live') is None


def test_conflicting_attribution_is_scoped_to_one_card_and_mount():
    station = {'id': 'rb-f223edcf-6b85-40e5-98e2-3adec1370749'}
    for host in ['stream-177.zeno.fm', 'stream-177.surfernetwork.com']:
        url = f'https://{host}/wqcp8gq67vzuv?zt=route'
        assert hold_reason(station, url)
        assert hold_reason({'id': 'rb-851b010a-bf42-4a78-a59b-9af0da444da7'}, url) is None
        assert hold_reason(station, url.replace('wqcp8gq67vzuv', 'other')) is None
