"""Build an internal listening shortlist and coverage audit, never a release catalog."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from . import admission, harvest, verify
from .editorial import digest
from .intake import Row
from .triage import triage
from .util import write_json_atomic


def coverage(rows: list[Row]) -> Row:
    countries = Counter()
    languages = Counter()
    tags = Counter()
    for row in rows:
        sources = row['state']['metadata']
        countries.update(sorted({m['countrycode'] for m in sources if m.get('countrycode')}))
        for field, counts in (('language', languages), ('tags', tags)):
            counts.update(sorted({v.strip().casefold() for m in sources
                                  for v in m.get(field, '').split(',') if v.strip()}))
    return {'count': len(rows), 'countries': countries, 'languages': languages, 'tags': tags,
            'descriptions': sum(bool(r['state'].get('homepage_description')) for r in rows)}


def build(decisions: Row, results: Row, hints: Row) -> tuple[Row, Row]:
    included = {k: v for k, v in decisions.items() if v['choice'] == 'include'}
    if included.keys() != results.keys():
        raise ValueError('Stream checks and admission differ; rerun verify')
    disputed = set(hints['queues'].get('identity_review', []))
    cohorts = {k: ids for ids in hints['cohorts'] for k in ids}
    descriptions = Counter(d['state']['homepage_description'] for d in decisions.values()
                           if d['state'].get('homepage_description'))
    shortlist = {}
    endpoints = defaultdict(list)
    for key, result in results.items():
        if not (best := result['best']):
            continue
        endpoints[best['url']].append(key)
        shortlist[key] = {**included[key], 'best': best, 'identity_review': key in disputed,
                          'description_uses': descriptions[included[key]['state'].get('homepage_description')],
                          'cohort': cohorts.get(key, [])}
    # Count duplicates without treating a shared endpoint or similar branding as an identity.
    repeated = [ids for ids in endpoints.values() if len(ids) > 1]
    split_verdicts = [ids for ids in hints['cohorts']
                      if len({decisions[k]['choice'] for k in ids}) > 1]
    chosen = [r['best'] for r in shortlist.values()]
    bitrates = [r['bitrate'] for r in chosen if r.get('bitrate')]
    report = {
        'choices': Counter(d['choice'] for d in decisions.values()),
        'models': Counter(d['model'] for d in decisions.values()),
        'eligible': coverage(list(decisions.values())), 'included': coverage(list(included.values())),
        'verified': coverage(list(shortlist.values())),
        'checked_urls': len({c['url'] for r in results.values() for c in r['checks']}),
        'distinct_best_urls': len(endpoints), 'shared_best': repeated,
        'split_cohorts': split_verdicts,
        'identity_review': len(disputed.intersection(shortlist)),
        'distinct_descriptions': len(descriptions),
        'verified_with_shared_description': sum(r['description_uses'] > 1 for r in shortlist.values()),
        'multiple_verified': sum(sum(c['verified'] for c in r['checks']) > 1 for r in results.values()),
        'cohort_alternate_chosen': sum(k != r['best']['source_id'] for k, r in shortlist.items()),
        'codecs': Counter(r['codec'] for r in chosen),
        'sample_rates': Counter(str(r['sample_rate']) for r in chosen),
        'channels': Counter(str(r.get('channels', 'unknown')) for r in chosen),
        'measured_bitrates': len(bitrates), 'median_kbps': median(bitrates) if bitrates else None,
        'kbps_256_or_more': sum(n >= 256 for n in bitrates),
    }
    return shortlist, report


def main() -> None:
    groups = harvest.candidates()
    decisions = json.loads(admission.OUTPUT.read_text())
    results = json.loads(Path('data/verified.json').read_text())
    if decisions.keys() != groups.keys():
        raise ValueError('Incomplete or stale admission; rerun harvest and admission')
    homepages = {}
    for key, group in groups.items():
        pages = harvest.evidence(group)
        if pages is None or digest(admission.request_for(group, pages)[0]) != decisions[key]['provenance']['digest']:
            raise ValueError(f'Stale evidence for {key}; rerun admission')
        homepages[key] = pages
    hints = triage(groups)
    expected = verify.sources(groups, decisions, hints)
    for key, result in results.items():
        if expected.get(key) != {c['url']: c['source_id'] for c in result['checks']}:
            raise ValueError(f'Stale checks for {key}; rerun verify')
    shortlist, report = build(decisions, results, hints)
    report['no_homepage'] = sum(not pages for pages in homepages.values())
    report['homepage_outcomes'] = Counter(p['status'] for pages in homepages.values() for p in pages)
    report['image_references'] = sum(any(p.get('og_image') for p in pages) for pages in homepages.values())
    write_json_atomic(Path('data/homepages.json'), homepages)
    write_json_atomic(Path('data/shortlist.json'), shortlist)
    write_json_atomic(Path('data/intake-audit.json'), report)
    print(len(shortlist), 'verified candidates;', report['distinct_best_urls'], 'distinct best URLs;',
          len(report['verified']['countries']), 'reported countries')


if __name__ == '__main__':
    main()
