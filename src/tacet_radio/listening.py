"""Offline listening views. Group likely renditions, never rewrite station identities."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from .experiments import promising_audio
from .harvest import candidates
from .intake import Row
from .triage import homepage, same_region, service_name
from .urls import normalize_url
from .util import write_json_atomic
from .verify import quality


# Trim only explicit encoding suffixes in the listening view, not city names,
# frequencies, years, music styles or regional feed identifiers.
_RATE = r'(?:16|24|32|48|64|80|96|112|128|160|192|224|256|320)(?:\s*k(?:bps)?)?'
_CODEC = r'(?:mp3|aac\+?|ogg|opus|flac|he-aac|vorbis)(?:\+meta)?'
_SUFFIX = re.compile(rf'[\s|(/\[]+(?:hls\s+)?(?:{_RATE}\s+{_CODEC}|{_CODEC}\s+{_RATE}|{_CODEC}|hls|\d{{2,3}}k(?:bps)?)[)\]]*$', re.I)


def display_name(raw: str) -> str:
    name = ' '.join(raw.split())
    while match := _SUFFIX.search(name):
        shorter = name[:match.start()].rstrip(' -|/')
        if not shorter:
            break
        name = shorter
    return name


def compatible(rows: list[Row]) -> bool:
    # Missing fields aren't evidence of a conflict. Compare all known values
    # in a proposed group, not just pairs linked through a sparse listing.
    languages = [{s.strip().casefold() for s in r['language'].split(',') if s.strip()} for r in rows]
    known = [lang for lang in languages if lang]
    return same_region(rows) and (not known or bool(set.intersection(*known)))


def grouping(groups: Row, shortlist: Row, verified: Row):
    """Require shared evidence across *every* member; never union a chain."""
    buckets = defaultdict(list)
    pages, streams, rows = {}, {}, {}
    for key in sorted(shortlist):
        group = groups[key]
        rows[key] = [r for r in group['listings'].values() if not r['hold']]
        pages[key] = {page.removeprefix('www.') for r in rows[key] if (page := homepage(r))}
        streams[key] = {c['url'] for c in verified[key]['checks'] if c['source_id'] == key and c['verified']}
        name = service_name(display_name(group['name']))
        country = rows[key][0]['countrycode'] if rows[key] else ''
        if not key.startswith('rb-') or not country or not name or len(rows[key]) != 1:
            yield [key], 'individual'
        else:
            buckets[country, name].append(key)

    for keys in buckets.values():
        remaining = set(keys)
        for evidence, reason in ((pages, 'name_country_page'), (streams, 'verified_endpoint')):
            matches = defaultdict(list)
            for key in sorted(remaining):
                for value in evidence[key]:
                    matches[value].append(key)
            for value in sorted(matches, key=lambda v: (-len(matches[v]), v)):
                ids = [k for k in matches[value] if k in remaining]
                if len(ids) > 1 and compatible([rows[k][0] for k in ids]):
                    remaining.difference_update(ids)
                    yield ids, reason
        for key in sorted(remaining):
            yield [key], 'individual'


def option_rank(check: Row):
    return (*quality(check), check['url'].startswith('https://'))


def assemble(ids: list[str], basis: str, shortlist: Row, verified: Row) -> tuple[str, Row]:
    # Copy own verified options once. Previously borrowed cohort choices must
    # not leak into a different regional or language group.
    options = {}
    for key in ids:
        for check in verified[key]['checks']:
            if check['verified'] and check['source_id'] == key:
                options.setdefault(check['url'], check)
    ranked = sorted(options.values(), key=option_rank, reverse=True)
    best = ranked[0] if ranked else None
    key = best['source_id'] if best else ids[0]
    row = shortlist[key]
    meta = row['state']['metadata']
    return key, {
        'name': display_name(row['state']['name']), 'members': ids, 'basis': basis,
        'country': next((m['countrycode'] for m in meta if m.get('countrycode')), ''),
        'domain': next((m['domain'].removeprefix('www.') for m in meta if m.get('domain')), ''),
        'include': row['probabilities']['include'], 'best': best, 'alternates': ranked[1:],
        'review': (['borrowed_only'] if not best else []) + (
            ['identity_review'] if any(shortlist[i]['identity_review'] for i in ids) else []),
    }


def collisions(view: Row) -> dict[str, list[list[str]]]:
    indexes = {reason: defaultdict(set) for reason in ('shared_stream', 'similar_name')}
    for key, row in view.items():
        name = service_name(row['name'])
        if name and row['country']:
            indexes['similar_name'][row['country'], name].add(key)
        if row['best']:
            for check in (row['best'], *row['alternates']):
                if endpoint := normalize_url(check['url']):
                    indexes['shared_stream'][endpoint].add(key)
    conflicts = {}
    for reason, index in indexes.items():
        sets = sorted({tuple(sorted(ids)) for ids in index.values() if len(ids) > 1})
        conflicts[reason] = [list(ids) for ids in sets]
        for key in sorted({k for ids in sets for k in ids}):
            view[key]['review'].append(reason)
    return conflicts


def sample_audio(best: Row) -> bool:
    codec = {'vorbis': 'OGG', 'opus': 'OGG'}.get(best['codec'], best['codec'].upper())
    return best.get('channels') == 2 and promising_audio({'codec': codec, 'bitrate': best.get('bitrate', 0)})


def site(row: Row) -> str:
    return row['domain'] or urlsplit(row['best']['url']).hostname or ''


def listening_order(view: Row) -> list[str]:
    """Lead with one option per site, then second options, and so on. No site cap."""
    counts = Counter()
    order = []
    for key in sorted(view, key=lambda k: (-view[k]['include'], k)):
        row = view[key]
        if row['review']:
            continue
        host = site(row)
        order.append((counts[host], -row['include'], key))
        counts[host] += 1
    return [key for _, _, key in sorted(order)]


def sampler(view: Row) -> list[str]:
    """An audition, not an admission rule. Spread attention across countries and sites."""
    ranked = sorted((key for key, row in view.items() if row['best'] and not row['review']
                     and row['include'] > 0.5 and sample_audio(row['best'])),
                    key=lambda k: (-view[k]['include'], k))
    countries, sites, names = set(), set(), set()
    selected = []
    for key in ranked:
        row = view[key]
        host = site(row)
        name = service_name(row['name'])
        if not row['country'] or row['country'] in countries or host in sites or name in names:
            continue
        countries.add(row['country'])
        sites.add(host)
        names.add(name)
        selected.append(key)
    return selected


def build(groups: Row, shortlist: Row, verified: Row):
    if shortlist.keys() != {k for k, r in verified.items() if r['best']}:
        raise ValueError('Rerun shortlist before building listening views')
    for key, row in shortlist.items():
        if (row['best'] != verified[key]['best'] or key not in groups
                or groups[key]['name'][:300] != row['state']['name']):
            raise ValueError(f'Stale shortlist: {key}')
    view = dict(assemble(ids, reason, shortlist, verified)
                for ids, reason in grouping(groups, shortlist, verified))
    conflicts = collisions(view)
    picks = sampler(view)
    order = listening_order(view)
    sites = Counter(site(view[k]) for k in order)
    review = sorted((k for k in view if view[k]['review']), key=lambda k: (-view[k]['include'], k))
    report = {'candidates': len(shortlist), 'entries': len(view),
              'grouping': Counter(r['basis'] for r in view.values()),
              'review': len(review), 'review_order': review,
              'browse_order': order, 'countries': len({view[k]['country'] for k in order} - {''}),
              'codecs': Counter(view[k]['best']['codec'] for k in order),
              'review_reasons': Counter(reason for r in view.values() for reason in r['review']),
              'conflicts': conflicts, 'sites': dict(sites.most_common()),
              'listening_order': picks}
    return view, report


def playlist(view: Row, picks: list[str]) -> str:
    lines = ['#EXTM3U']
    for key in picks:
        row = view[key]
        label = ' '.join(f"{row['country']} · {row['name']}".split())
        url = row['best']['url']
        if not url.startswith(('http://', 'https://')) or any(c.isspace() or ord(c) < 32 for c in url):
            raise ValueError(f'Invalid playlist URL for {key}')
        lines.extend([f'#EXTINF:-1,{label}', url])
    return '\n'.join(lines) + '\n'


def main():
    view, report = build(candidates(), json.loads(Path('data/shortlist.json').read_text()),
                         json.loads(Path('data/verified.json').read_text()))
    sample = playlist(view, report['listening_order'])
    write_json_atomic(Path('data/listening.json'), {k: view[k] for k in report['browse_order']})
    write_json_atomic(Path('data/listening-review.json'), {k: view[k] for k in report['review_order']})
    write_json_atomic(Path('data/listening-audit.json'), report)
    Path('data/listening.m3u8').write_text(sample, encoding='utf-8')
    print(len(view), 'entries;', report['grouping'], report['review_reasons'],
          len(report['listening_order']), 'auditions')


if __name__ == '__main__':
    main()
