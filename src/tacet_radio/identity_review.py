"""Build an offline audition queue for possible alternate deliveries, never merge IDs."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import re

from . import assemble
from .listening import playlist
from .util import write_json_atomic


def title_key(name):
    # A trailing 'radio' is common in variant listings. Keep frequencies, cities,
    # edition names and channel numbers. Even an exact match is only a review lead.
    words = re.findall(r'\w+', name.casefold())
    if len(words) > 1 and words[-1] == 'radio':
        words.pop()
    return ' '.join(words)


def review(stations, banks):
    cards = {s['id']: s for s in stations}
    evidence = defaultdict(list)
    channel_for = {}
    for key, channel in banks['channels'].items():
        members = tuple(sorted(k for k in channel['members'] if k in cards))
        if len(members) < 2:
            continue
        evidence[members].append({'kind': 'channel', 'bank': channel['bank'], 'basis': channel['basis'],
                                  'channel_key': key})
        channel_for.update(dict.fromkeys(members, key))

    # Don't union chains: identical copy across two siblings is not evidence
    # that a third card matching just one sibling's title plays the same feed.
    index = defaultdict(list)
    for key, card in cards.items():
        title = title_key(card['name'])
        if title:
            index['title', title].append(key)
        # Dial position and city may trade places in otherwise identical titles.
        home = card.get('homepage')
        if home and re.search(r'\b\d{2,3}\.\d\b', card['name']):
            words = re.findall(r'\d+\.\d+|\w+', card['name'].casefold())
            site = home.removeprefix('https://').removeprefix('http://').rstrip('/')
            index['frequency_title', site + ' ' + ' '.join(sorted(w for w in words if w != 'fm'))].append(key)
        index['description', card['description'].casefold()].append(key)
        for url in set(card['urls']):
            index['stream', url].append(key)
    for (kind, value), ids in sorted(index.items()):
        if len(ids) < 2:
            continue
        members = tuple(sorted(ids))
        if members not in evidence and ids[0] in channel_for and all(
                channel_for.get(k) == channel_for[ids[0]] for k in ids):
            continue  # Already covered by a larger channel audition.
        evidence[members].append({'kind': kind, 'value': value})

    groups = []
    for members, reasons in evidence.items():
        rows = [cards[k] for k in members]
        conflicts = [field for field in ('country', 'network_id')
                     if len({s[field] for s in rows if s.get(field)}) > 1]
        if set(members).intersection(banks.get('possible_fallback', [])):
            conflicts.append('possible_fallback')
        groups.append({'members': list(members), 'evidence': reasons, 'warnings': conflicts})
    groups.sort(key=lambda g: (g['evidence'][0]['kind'] != 'channel', not g['warnings'],
                               -len(g['evidence']), g['members']))
    return groups


def main():
    catalog, audit, view = assemble.load([], False)
    banks = json.loads(Path('data/banks.json').read_text())
    groups = review(catalog['stations'], banks)
    ids = [key for group in groups for key in group['members']]
    selected = set(ids)
    cards = {s['id']: s for s in catalog['stations'] if s['id'] in selected}
    report = {'snapshot': audit['snapshot'], 'groups': groups, 'cards': cards}
    # Repeat bridge cards for side-by-side listening, with the same order as the report.
    queue = playlist(view, ids)
    write_json_atomic(assemble.ROOT / 'identity-review.json', report)
    (assemble.ROOT / 'identity-review.m3u8').write_text(queue, encoding='utf-8')
    print(len(groups), 'groups;', len(cards), 'cards;', len(ids), 'auditions;',
          Counter(r['kind'] for g in groups for r in g['evidence']))


if __name__ == '__main__':
    main()
