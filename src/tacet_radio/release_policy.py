"""Offline release holds. Never edit a probed URL or include it in a reason."""
from urllib.parse import parse_qsl, urlsplit

_BLUES_ROCK = 'rb-92cc3af2-7f3f-4104-a368-15499aea12d2'
_UKULELE = 'rb-36b2caa4-41e0-11e9-aa55-52543be04c81'
_DISPUTED_REBETIKO = 'rb-f223edcf-6b85-40e5-98e2-3adec1370749'

_CONSENT = {
    'aw_0_req.userconsentv2', 'aw_0_req.userconsent', 'userconsentv2', 'userconsent',
    'consent', 'gdpr_consent', 'us_privacy',
}
_SESSION = {
    'wssession', 'wsipsercert', 'nyprbrowserid', '_ga', 'signature', 'key-pair-id',
    'listenerid', 'listener_id', 'dlid', 'uid', 'triton-uid', 'usid', 'sbmid',
    'aw_0_req_lsid', 'aw_0_1st.skey', 'session', 'session_id', 'sessionid',
    'playsessionid', 'listeningsessionid', 'downloadsessionid', 'token', 'rj-tok',
}


def hold_reason(station: dict, url: str) -> str | None:
    """Return a safe reason for withholding this delivery, not the entire card."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
    except ValueError:
        return 'invalid-url'
    path = parts.path.rstrip('/')
    # parse_qsl drops empty fields but retains every nonempty duplicate.
    query = [(k.casefold(), v) for k, v in parse_qsl(parts.query)]
    keys = {k for k, _ in query}
    sources = set(station.get('source_ids', []))
    key = station.get('id', '')
    sources.add('rb-' + key[6:] if key.startswith('tacet-') else key)

    if _BLUES_ROCK in sources and host == 'stream.rockantenne.de' and path.startswith('/hair-metal/'):
        return 'wrong-hair-metal-mount'
    if _UKULELE in sources:
        if host == 'tunein-ondemand.cdnstream1.com' and path == '/multi_bump_sonic_pre_pre.mp3':
            return 'tunein-bumper'
        if host == 'opml.radiotime.com' and path == '/Tune.ashx' and ('id', 's205522') in query:
            return 'tunein-bumper-wrapper'
    if (_DISPUTED_REBETIKO in sources and path == '/wqcp8gq67vzuv'
            and host.endswith(('.zeno.fm', '.surfernetwork.com'))):
        return 'conflicting-zeno-attribution'

    if keys & _CONSENT:
        return 'captured-consent'
    # Some edge URLs carry an expiring signed token rather than a stable route.
    if any(k == 'zt' and v.startswith('eyJ') and v.count('.') == 2 for k, v in query):
        return 'signed-edge-token'
    # sid also selects stations on SHOUTcast. Restrict ambiguous keys to known edge patterns.
    if (keys & _SESSION or (host.endswith('.rndfnk.com') and 'sid' in keys)
            or (host.endswith('.stream.laut.fm') and {'uuid', 't302'} <= keys)):
        return 'captured-session'
    return None
