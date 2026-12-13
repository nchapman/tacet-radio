"""Provisional channel-bank folders for listening. Never merge registry identities."""
from __future__ import annotations

import json
import re
import tomllib
from itertools import zip_longest
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from .intake import Row
from .listening import option_rank, playlist
from .onair import bank, cached
from .util import write_json_atomic


def mount(family: str, url: str) -> str | None:
    """Narrow, provider-specific rendition hints. Paths alone are not global IDs."""
    parts = urlsplit(url)
    host, path = parts.hostname, parts.path
    if not host or not path or parts.query:
        return None
    if family == 'caprice' and parts.port in (8000, 8002, 8004):
        return f'{host}{path.removesuffix(".m3u")}'
    if family == 'radio-art' and host in {'air.radioart.com', 'air-tunein.radioart.com',
                                          'live.radioart.com', 'air.radioart.online'}:
        return path if re.fullmatch(r'/f[\w-]+\.mp3', path) else None
    if (family, host) in {('radio-bob', 'streams.radiobob.de'), ('fluxfm', 'streams.fluxfm.de')}:
        match = re.match(r'/([\w-]+)/(?:mp3|aac)-\d+(?:/|$)', path)
        return match[1] if match else None
    if family == 'somafm' and (host == 'somafm.com' or host.endswith('.somafm.com')):
        # Keep gsclassic, groovesalad, groovesalad2 and gs-surround distinct.
        for pattern in (r'/(?:nossl/|m3u/)?([a-z0-9]+?)(?:130|256|320)?\.(?:pls|m3u)',
                        r'/([a-z0-9]+)-\d+-(?:mp3|aac)', r'/hls/([a-z0-9]+)/(?:FLAC|\d+k)/program.m3u8'):
            if match := re.fullmatch(pattern, path):
                return match[1]
    if family == 'exclusively' and (host == 'streaming.exclusive.radio' or host.endswith('.mystreaming.net')):
        match = re.fullmatch(r'/er(?:-app)?/([\w-]+)/icecast.audio', path)
        return match[1] if match else None
    # In particular, /CONTAINER85 on abm21 and abm22 plays unrelated music.
    return None


def corroboration(family: str, samples: list[list[Row]]) -> str | None:
    if family == 'somafm':
        # SomaFM explicitly encodes the channel slug in its own playlist,
        # Icecast and HLS URLs; HLS does not serve ICY metadata.
        return 'somafm_slug'
    names = {s['name'].casefold() for pair in samples for s in pair if s.get('name')}
    if family in ('radio-bob', 'radio-art', 'fluxfm', 'exclusively'):
        if len(names) > 1 or 'fluxfm - livestream' in names:
            return None
        if all(any(s.get('name') for s in pair) for pair in samples):
            return 'mount_and_station_name'
    for snapshot in zip(*samples):
        titles = {s.get('title', '').casefold() for s in snapshot}
        if len(titles) == 1 and not titles & names and ' - ' in next(iter(titles)):
            return 'mount_and_track'
    return None


def group_channels(view: Row, observations: Row) -> tuple[Row, Row]:
    hints = defaultdict(list)
    for key, row in view.items():
        family = bank(row)
        if family:
            hint = mount(family, row['best']['url']) if key.startswith('rb-') else None
            hints[family, hint or key].append(key)

    folders = {}
    unresolved = defaultdict(list)
    for (family, _), ids in sorted(hints.items()):
        evidence = None
        if len(ids) > 1:
            countries = {view[k].get('country') for k in ids if view[k].get('country')}
            if len(countries) <= 1:
                evidence = corroboration(family, [observations[k] for k in ids])
            if not evidence:
                unresolved[family].append(ids)
        for group in ([ids] if evidence else [[k] for k in ids]):
            # A listening preference only; all options stay in listening.json.
            primary = max(group, key=lambda k: (option_rank(view[k]['best']), view[k]['include'], k))
            folders[primary] = {'bank': family, 'members': sorted(group), 'basis': evidence or 'individual'}
    return folders, dict(unresolved)


def snapshots(view: Row) -> Row:
    return {k: [cached(r['best']['url'], label, False) for label in ('first', 'second')]
            if r['best']['format'] != 'hls' else [] for k, r in view.items() if bank(r)}


def discovery(view: Row, observations: Row, proposals: Row) -> Row:
    folders, unresolved = group_channels(view, observations)
    by_member = {member: k for k, folder in folders.items() for card in folder['members']
                 for member in view[card]['members']}
    queues = []
    reasons = {}
    for family, entries in proposals.items():
        queue = []
        for member, reason in entries.items():
            key = by_member.get(member)
            if not key or folders[key]['bank'] != family or key in reasons:
                raise ValueError(f'Stale, misplaced or duplicate audition: {family}/{member}')
            reasons[key] = reason
            queue.append(key)
        queues.append(queue)
    order = [k for batch in zip_longest(*queues) for k in batch if k]
    # A generic station ID on a specialist mount may mean a fallback feed.
    # Flag it for listening rather than declaring the named channel defunct.
    fallback = sorted(k for k, pair in observations.items() if bank(view[k]) == 'fluxfm'
                      and any(s.get('name', '').casefold() == 'fluxfm - livestream' for s in pair))
    unavailable = sorted(k for k, pair in observations.items() if pair and all(
        s.get('kind') == 'unavailable' for s in pair))
    return {'channels': folders, 'unresolved': unresolved, 'auditions': order,
            'unavailable_both_passes': unavailable,
            'possible_fallback': fallback, 'reasons': reasons, 'observations': observations}


def main():
    view = json.loads(Path('data/listening.json').read_text())
    proposals = tomllib.loads(Path('editorial/bank-auditions.toml').read_text(encoding='utf-8'))
    report = discovery(view, snapshots(view), proposals)
    write_json_atomic(Path('data/banks.json'), report)
    Path('data/banks.m3u8').write_text(playlist(view, report['auditions']), encoding='utf-8')
    print(len(report['observations']), 'cards;', len(report['channels']), 'channels;',
          Counter(r['basis'] for r in report['channels'].values()), len(report['auditions']), 'auditions')


if __name__ == '__main__':
    main()
