"""Compare reversible pre-enrichment policies on identical first-pass units."""

from __future__ import annotations

import argparse
import json
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

from .intake import Row
from .pilot import health_signal
from .registry import candidates
from .triage import homepage, triage


def promising_audio(row: Row) -> bool:
    codec = row['codec']
    if codec == 'FLAC':
        return True
    floor = {'MP3': 128, 'AAC': 64, 'AAC+': 48, 'OGG': 96}.get(codec)
    return floor is not None and row['bitrate'] >= floor


def coverage_sample(records: list[tuple], *, boost: bool = False) -> set[tuple]:
    """Take the strongest half per country, plus representation for sparse languages."""
    ranked = defaultdict(list)
    selected = set()
    for unit, sources, signals in records:
        if any(not key.startswith('rb-') for key in unit):
            selected.add(unit)
        score = len(signals & {'specific_page', 'metadata', 'audio_floor', 'audio_and_metadata'})
        if boost and 'ten_votes' in signals:
            score += 2
        for code in {r['countrycode'] for r in sources}:
            ranked['country', code].append((-score, unit))
        for code in {c for r in sources for c in r['languagecodes'].split(',') if c}:
            ranked['language', code].append((-score, unit))
    for (kind, _), items in ranked.items():
        # A reproducible tie-breaker, not a claim about the quality of tied stations.
        n = max(5, (len(items) + 1) // 2) if kind == 'country' else 5
        selected.update(unit for _, unit in sorted(items)[:n])
    return selected


def policy_signals(unit: tuple, sources: list[Row], raw: dict[str, Row], page_counts: Counter) -> set[str]:
    signals = {'baseline'}
    for r in sources:
        original = raw[r['stationuuid']]
        if health_signal(original) == 'ordinary':
            signals.add('aligned_check')
        if (original.get('votes') or 0) >= 10:
            signals.add('ten_votes')
        page = homepage(r)
        specific = bool(page and page_counts[page] <= 5)
        if specific:
            signals.add('specific_page')
        tagged = bool(r['tags'].strip())
        if specific or (page and tagged):
            signals.add('metadata')
        if promising_audio(r):
            signals.add('audio_floor')
            if specific or (page and tagged):
                signals.add('audio_and_metadata')
        # A second route for speech, local stations and unknown-rate HLS.
        if specific and (tagged or r['languagecodes'] or r['state']):
            signals.add('priority')
    if 'audio_and_metadata' in signals or any(not k.startswith('rb-') for k in unit):
        signals.add('priority')
    return signals


def compare(rows: list[Row], decisions: Row, benchmark: list[Row]) -> Row:
    groups, missing = candidates(rows, decisions)
    eligible = {key: g for key, g in groups.items()
                if g['urls'] or any(not r['hold'] for r in g['listings'].values())}
    plan = triage(eligible)
    units = [(key,) for key in plan['queues'].get('ready', [])] + plan['cohorts']
    raw = {row['stationuuid']: row for row in rows}
    controls = {st['id']: (st.get('radiobrowser') or {}).get('stationuuid') for st in benchmark}
    controls = {key: uid for key, uid in controls.items() if uid}
    page_counts = Counter(page for g in eligible.values() for r in g['listings'].values()
                          if not r['hold'] and (page := homepage(r)))
    policies = ('baseline', 'aligned_check', 'ten_votes', 'audio_floor', 'specific_page',
                'metadata', 'audio_and_metadata', 'priority', 'coverage_sample', 'coverage_boost')
    counts = Counter()
    countries = {p: Counter() for p in policies}
    languages = {p: set() for p in policies}
    retained = {p: set() for p in policies}
    records = []
    for unit in units:
        sources = [r for key in unit for r in eligible[key]['listings'].values() if not r['hold']]
        signals = policy_signals(unit, sources, raw, page_counts)
        records.append((unit, sources, signals))

    sample = coverage_sample(records)
    boosted = coverage_sample(records, boost=True)
    waves = {'sample': [], 'priority': [], 'later': []}
    for unit, sources, signals in records:
        if unit in sample:
            signals.add('coverage_sample')
        if unit in boosted:
            signals.add('coverage_boost')
            waves['sample'].append(unit)
        elif 'priority' in signals:
            waves['priority'].append(unit)
        else:
            waves['later'].append(unit)
        counts.update(signals)
        for policy in signals:
            retained[policy].update(r['stationuuid'] for r in sources)
            countries[policy].update({r['countrycode'] for r in sources if r['countrycode']})
            for r in sources:
                languages[policy].update(filter(None, r['languagecodes'].split(',')))

    def summary(policy: str) -> Row:
        selected = retained[policy]
        return {
            'units': counts[policy],
            'country_codes': len(countries[policy]),
            'language_codes': len(languages[policy]),
            'countries_below_half': sorted(code for code, n in countries['baseline'].items()
                                           if n >= 20 and countries[policy][code] * 2 < n),
            'benchmark_ids': sum(uid in selected for uid in controls.values()),
            'deferred_benchmark_ids': sorted(key for key, uid in controls.items()
                                             if uid in retained['baseline'] and uid not in selected),
        }

    return {'policies': {p: summary(p) for p in policies}, 'waves': waves, 'missing_uuids': missing}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--catalog', type=Path, help='optional benchmark, never selection input')
    parser.add_argument('--editorial', type=Path, default=Path('editorial/stations.toml'))
    args = parser.parse_args()
    rows = json.loads(args.snapshot.read_text())
    decisions = tomllib.loads(args.editorial.read_text())
    benchmark = json.loads(args.catalog.read_text())['stations'] if args.catalog else []
    print(json.dumps(compare(rows, decisions, benchmark), sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
