"""Consolidate corroborated alternate audio deliveries on curated station cards."""
from collections import defaultdict
import re
from urllib.parse import urlsplit

from .consolidate import _combine, _rank
from .urls import normalize_url


# These services have alternate listings that cannot safely be inferred
# from general rules for generic mounts, translated titles or Icecast ports.
_SERVICE_FEEDS = {
    'montecarlo.ru/online/monte-carlo-bossa': {
        ('Радио Монте Карло — Bossa Nova', 'https://mc-mcbossa.hostingradio.ru/mcbossa96.aacp'),
        ('Radio Monte Carlo - Bossa Nova',
         'https://mc-mcbossa.hostingradio.ru/mcbossa96.aacp?listening-from-radio-garden=1645969315'),
    },
    'imer.mx/tropicalisima': {
        ('Tropicalísima 660', 'https://s2.mexside.net/8030/stream'),
        ('Tropicalísima 660', 'https://securestreams7.autopo.st/?uri=https://s2.mexside.net/8030/stream'),
    },
    'gnisios.gr': {
        ('Γνήσιος', 'https://streamyourdream.org:8138/stream'),
        ('Gnisios.gr — Γνήσια Ελληνική μουσική από τα παλιά',
         'https://streamyourdream.org:8138/stream?.mp3'),
    },
    'wxyc.org': {
        ('WXYC 89.3', 'http://audio-mp3.ibiblio.org:8000/wxyc.mp3'),
        ('WXYC 89.3FM', 'https://audio-mp3.ibiblio.org/wxyc.mp3'),
    },
}
_CODEC = re.compile(r'(?:\.(?:flac\.ogg|flac|ogg|opus|aac|mp3)|-(?:[0-9]{2,3}k-)?(?:aac|mp3))$')
_GENERIC = {'live', 'stream', 'radio', 'audio', 'listen', 'main', 'default', 'autodj', 'icecast'}


def _parts(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme in {'http', 'https'} and parts.hostname and parts.username is None
                and parts.port != 0 and not parts.fragment):
            return parts
    except ValueError:
        return None


def _page(url):
    if _parts(url):
        return normalize_url(url).removeprefix('www.')


def _endpoint(url, words):
    parts = _parts(url)
    if not parts:
        return None
    host, path, query = parts.hostname, parts.path, parts.query
    # Only known provider attribution values; query parameters can select
    # different services even on otherwise identical paths.
    if (host, query) in {('icecast.radiofrance.fr', 'id=radiofrance'),
                         ('streams.bigfm.de', 'usid=0-0-H-M-D-12')}:
        query = ''
    if host in {'streams.bigfm.de', 'streams.regenbogen.de'}:
        mount = re.sub(r'-(?:64|128)-(?:mp3|aac)$', '', path)
    else:
        mount = _CODEC.sub('', path)
    if mount == path:
        return None
    slug = mount.rsplit('/', 1)[-1]
    if slug == 'stream' and re.fullmatch(r'/listen/[\w-]+/stream', mount):
        slug = mount.split('/')[2]
    # Require a brand or programme word, not a shared /stream1 or /live-hq.
    if not any(len(w) >= 4 and w.isalpha() and w not in _GENERIC and w in slug.casefold()
               for w in words):
        return None
    return host, parts.port, mount, query


def _basis(page, rows):
    if page in _SERVICE_FEEDS:
        feeds = {(r['name'], url) for r in rows for url in r['urls']}
        if feeds == _SERVICE_FEEDS[page]:
            return 'homepage_and_service_feeds'
        return None
    # A shared network page, even with a fallback stream, isn't specific.
    titles = {re.sub(r' [–:] ', ' ', r['name'].casefold()) for r in rows}
    if len(titles) != 1:
        return None
    # A common fallback must not bridge otherwise distinct named mounts.
    words = re.findall(r'\w+', titles.pop())
    options = [{key for url in r['urls'] if (key := _endpoint(url, words))} for r in rows]
    if len(options[0]) == 1 and all(keys == options[0] for keys in options):
        return 'homepage_and_audio_mount'


def _channel(url):
    """Provider-scoped service IDs, not general URL equivalence rules."""
    parts = _parts(url)
    if not parts or parts.port is not None:
        return None
    host, path, query = parts.hostname, parts.path, parts.query
    if host in {'icecast.radiofrance.fr', 'stream.radiofrance.fr'} and query in ('', 'id=radiofrance'):
        pattern = (r'/([a-z0-9]+)-(?:hifi\.aac|midfi\.mp3)' if host == 'icecast.radiofrance.fr'
                   else r'/([a-z0-9]+)/\1(?:_hifi)?\.m3u8')
        if match := re.fullmatch(pattern, path):
            return 'radiofrance', match[1]
    if re.fullmatch(r'(?:[a-z0-9-]+\.)?stream\.laut\.fm', host):
        if query and not re.fullmatch(r't302=[0-9_-]+&uuid=[a-f0-9-]{36}|ref=web-app&start_time=\d+', query):
            return None
        if match := re.fullmatch(r'/([a-z0-9_-]+)(?:\.m3u|\.pls)?', path):
            relay = match[1].replace('_', '')
            if host in {'stream.laut.fm', f'{relay}.stream.laut.fm'}:
                return 'laut.fm', match[1]
    if query:
        return None
    if host == 'direct.fipradio.fr':
        if match := re.fullmatch(r'/live/(fip[a-z0-9]*)-hifi\.aac', path):
            return 'radiofrance', match[1]
    if host == 'icecast.vrtcdn.be':
        if match := re.fullmatch(r'/(stubru(?:_[a-z0-9]+)?)(?:-(?:mid|high)\.mp3|\.aac)', path):
            return host, match[1]
    if host in {'live.radioart.com', 'air-tunein.radioart.com'}:
        if re.fullmatch(r'/f[A-Za-z0-9_]+\.mp3', path):
            return 'radioart', path
    if match := re.fullmatch(r'([a-z0-9]+)\.stream\.publicradio\.org', host):
        if path in {f'/{match[1]}.aac', f'/{match[1]}.mp3'}:
            return host, match[1]
    if host == 'dancewave.online':
        if match := re.fullmatch(r'/(dance|retrodance)\.(?:flac\.ogg|opus|ogg|aac|mp3)', path):
            return host, match[1]
    if host == 'stream.radioparadise.com':
        if match := re.fullmatch(r'/([a-z0-9]+)(?:-(?:32|128|192|320|flacm?))?', path):
            return host, match[1]
    if (host == 'streaming.live365.com' or re.fullmatch(r'ais-edge\d+-live365-dal02\.cdnstream\.com', host)):
        if re.fullmatch(r'/a\d{5}', path):
            return 'live365', path
    if re.fullmatch(r'stream(?:-\d+)?\.zeno\.fm', host) and re.fullmatch(r'/[a-z0-9]{12,}', path):
        return 'zeno.fm', path
    if re.fullmatch(r'(?:stream|s\d+-webradio|mp3channels\.webradio)\.rockantenne\.de', host):
        if match := re.fullmatch(r'/([a-z0-9-]+)(?:/stream(?:/mp3|/aacp)?|\.aac)?', path):
            return 'rockantenne', match[1]
    if host in {'streams.radiobob.de', 'stream.sunshine-live.de'}:
        if match := re.fullmatch(r'/([a-z0-9-]+)/(?:mp3|aac)-\d+(?:/' + re.escape(host) + r')?/?', path):
            return host, match[1]
    if re.fullmatch(r'\d+\.live\.streamtheworld\.com', host):
        if match := re.fullmatch(r'/([A-Z0-9_]+)AAC_[HL]\.aac', path):
            return host, match[1]
    if host == 'playerservices.streamtheworld.com':
        if match := re.fullmatch(r'/api/livestream-redirect/([A-Z0-9]+FM)(?:AAC\.aac|\.mp3)', path):
            return host, match[1]


def _groups(stations):
    pages = defaultdict(list)
    channels = defaultdict(list)
    ambiguous = set()
    grouped = set()
    for row in stations:
        if page := _page(row.get('homepage') or ''):
            pages[page].append(row)
        # A fallback or unrecognised second URL is not corroboration. Never
        # connect channel groups through a multi-service card.
        keys = {_channel(url) for url in row['urls']}
        if len(keys) == 1 and None not in keys:
            channels[keys.pop()].append(row)
        elif len(keys) > 1:
            ambiguous.update(keys)
            grouped.add(row['id'])

    for channel, rows in sorted(channels.items()):
        if len(rows) < 2:
            continue
        grouped.update(r['id'] for r in rows)
        if channel in ambiguous:
            continue
        # Keep the established audit basis when the complete page already matches.
        page = _page(rows[0].get('homepage') or '')
        if page and pages[page] == rows and (basis := _basis(page, rows)):
            yield rows, basis
            continue
        titles = {re.sub(r'[\s!–-]+', '', r['name'].casefold()) for r in rows}
        if len(titles) == 1 and '' not in titles:
            yield rows, 'provider_channel_and_title'
    # Do not retry a subset of a conflicting or multiply pinned channel on
    # the weaker page rule, or fold a survivor into another group.
    for page, rows in sorted(pages.items()):
        if len(rows) > 1 and not any(r['id'] in grouped for r in rows):
            if basis := _basis(page, rows):
                yield rows, basis


def _compatible(rows, registry):
    listings = [listing for row in rows for source in row['source_ids']
                for listing in registry[source]['listings'].values() if not listing['hold']]
    for field in ('countrycode', 'iso_3166_2'):
        if len({listing[field] for listing in listings if listing[field]}) > 1:
            return False
    languages = [{v.strip().casefold() for v in listing['language'].split(',') if v.strip()}
                 for listing in listings]
    known = [language for language in languages if language]
    return not known or bool(set.intersection(*known))


def resolve(stations, protected, *, registry=None):
    """Keep surviving catalog order and pinned IDs; report each retired alias."""
    available = {r['id']: r for r in stations}
    report = []
    for rows, basis in _groups(available.values()):
        ids = {r['id'] for r in rows}
        pinned = ids & protected
        if len(ids) < 2 or len(pinned) > 1:
            continue
        if any(len({r[field] for r in rows if r.get(field)}) > 1
               for field in ('language', 'content_type')):
            continue
        if registry is not None and not _compatible(rows, registry):
            continue
        # Keep the fuller editorial card; _combine ranks its audio separately.
        primary = max(pinned or ids, key=lambda k: (len(available[k].get('genres', [])),
                                                    max(map(_rank, available[k]['streams'])), k))
        aliases = sorted(ids - {primary})
        merged = _combine([available[k] for k in [primary, *aliases]])
        if merged is None:
            continue
        available[primary] = merged
        for key in aliases:
            del available[key]
        report.append({'id': primary, 'aliases': aliases, 'basis': basis})
    return list(available.values()), report
