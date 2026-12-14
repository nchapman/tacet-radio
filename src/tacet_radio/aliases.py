"""Consolidate corroborated alternate audio deliveries on a station-specific page."""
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
_CODEC = re.compile(r'\.(?:flac\.ogg|flac|ogg|opus|aac|mp3)$')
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


def resolve(stations, protected):
    """Keep surviving catalog order and pinned IDs; report each retired alias."""
    available = {r['id']: r for r in stations}
    pages = defaultdict(list)
    for row in available.values():
        if page := _page(row.get('homepage') or ''):
            pages[page].append(row)
    report = []
    for page, rows in sorted(pages.items()):
        ids = {r['id'] for r in rows}
        pinned = ids & protected
        if len(ids) < 2 or len(pinned) > 1:
            continue
        if any(len({r[field] for r in rows if r.get(field)}) > 1
               for field in ('language', 'content_type')):
            continue
        basis = _basis(page, rows)
        if not basis:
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
