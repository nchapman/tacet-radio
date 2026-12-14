"""Recognize alternate deliveries only within an explicit provider namespace."""
from collections import defaultdict
import re
from urllib.parse import urlsplit

from .listening import compatible, option_rank
from .triage import service_name


def mount(url):
    parts = urlsplit(url)
    host, path = parts.hostname, parts.path
    radiofrance = host in {'icecast.radiofrance.fr', 'direct.fipradio.fr', 'stream.radiofrance.fr'}
    if parts.query and not (radiofrance and parts.query == 'id=radiofrance'):
        return None  # Query parameters may select an edition.
    if radiofrance:
        match = re.fullmatch(r'/(?:live/)?(fip[a-z0-9]*|francemusique[a-z0-9]*)-(?:hi|mid)fi\.(?:aac|mp3)', path)
        if not match:
            match = re.fullmatch(r'/(fip[a-z0-9]*|francemusique[a-z0-9]*)/\1(?:_hifi)?\.m3u8', path)
        if match:
            return 'radiofrance', match[1]
    if host == 'as-hls-ww-live.akamaized.net':
        match = re.fullmatch(r'(/pool_\d+/live/ww/(bbc_\w+)/\2\.isml/\2)-audio(?:%3[dD]|=)\d+\.norewind\.m3u8', path)
        if match:
            return 'bbc', match[1]
    if host == 'stream.kalx.berkeley.edu' and re.fullmatch(r'/kalx(?:-\d+)?\.(?:flac|aac|mp3)(?:\.m3u)?', path):
        return 'kalx', 'kalx'
    if host == 'media.kcrw.com' and path == '/pls/kcrwmusic.pls':
        return 'kcrw', 'e24'
    if host == 'streams.kcrw.com' and re.fullmatch(r'/e24(?:_aac|_mp3)?', path):
        return 'kcrw', 'e24'


def combine(extra, audit, groups):
    buckets = defaultdict(list)
    for key, card in extra.items():
        options = [card['best'], *card['alternates']]
        channels = {mount(c['url']) for c in options}
        if len(channels) == 1 and None not in channels and card['country'] and all(
                m.startswith('rb-') for m in card['members']):
            buckets[channels.pop(), card['country'], service_name(card['name']).removesuffix(' - high')].append(key)
    for (channel, _, _), keys in buckets.items():
        if len(keys) < 2:
            continue
        members = sorted(m for k in keys for m in extra[k]['members'])
        rows = [r for m in members for r in groups[m]['listings'].values() if not r['hold']]
        if channel[0] in ('bbc', 'kcrw'):
            rows = [dict(r, language='english') if r['language'] in ('british english', 'american english')
                    else r for r in rows]
        if not compatible(rows) or len({groups[m].get('network_id') for m in members} - {None}) > 1:
            continue
        # Prefer the provider's channel page over a generic network landing page.
        def rank(k):
            pages = [urlsplit(r['homepage']) for r in groups[k]['listings'].values() if not r['hold']]
            specific = any(p.path.strip('/') not in ('', 'fip') for p in pages)
            return specific, extra[k]['domain'] == 'radiofrance.fr', option_rank(extra[k]['best']), k
        target = max(keys, key=rank)
        card = extra[target]
        for key in keys:
            if key != target:
                other = extra.pop(key)
                card['alternates'].extend([other['best'], *other['alternates']])
        card.update(members=members, basis='provider_rendition')
        for key, item in audit.items():
            if item['target'] in keys:
                item.update(action='process' if key == target else 'consolidate', target=target,
                            reason='provider_rendition')
