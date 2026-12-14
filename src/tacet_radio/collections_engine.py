"""Sequence approved briefs from judgments on the surviving preview cards."""
from collections import Counter
import re
import unicodedata
from urllib.parse import urlsplit

from .urls import normalize_url

MINIMUM = 6
LIMIT = 16
SIBLING_LIMIT = 2


def _key(text):
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold()) if c.isalnum())


def _host(url):
    try:
        return (urlsplit(url).hostname or '').removeprefix('www.')
    except ValueError:
        return ''


def _signals(station, bank):
    # A site can host many different programs. Use it for spacing, never as
    # identity on its own. Likewise, don't infer a network from a stream CDN.
    home = station.get('homepage') or ''
    host = _host(home)
    groups = {('site', host), ('bank', bank), ('network', station.get('network_id'))}
    groups = {(kind, value) for kind, value in groups if value}

    urls = set(station.get('urls', []))
    urls.update(s['url'] for s in station.get('streams', []))
    identity = {('url', key) for url in urls if (key := normalize_url(url))}
    # Same CDNStream channel, different bitrate/codec. Keep both catalog cards.
    mounts = {match[1] for _, key in identity
              if (match := re.fullmatch(r'(ais-sa2\.cdnstream1\.com/\d+)_\d+\.(?:mp3|aac)', key))}
    identity.update(('cdnstream', mount) for mount in mounts)
    identity.update(('source', key) for key in station.get('source_ids', []))

    # Strip delivery labels but retain editions, frequencies and channel numbers.
    name = re.sub(r'(?:[\s(/\[–-]+(?:mp3|aac\+?|flac|hls|\d+\s*kbps)[)\]]*)+$', '',
                  station['name'].strip(), flags=re.I)
    title = _key(re.sub(r'\s+radio$', '', name, flags=re.I))
    if title:
        identity.add(('title', title))
        if host:
            # Brand-only stations can append their site's country suffix.
            stem, _, suffix = host.partition('.')
            brand = _key(stem)
            if len(brand) >= 6 and len(suffix) == 2 and title in {brand, brand + suffix, brand + 'radio' + suffix}:
                identity.add(('brand-only', brand))
            subtitle = _key(re.split(r'\s+[–—-]\s+|:\s+', name, maxsplit=1)[-1])
            # In "Funk - Radio Caprice" the suffix names the bank, not the program.
            brands = {brand, _key(bank or '')}
            if host == 'radcap.ru':
                brands.add('radiocaprice')
            if subtitle and subtitle not in brands and subtitle.removeprefix('radio') not in brands:
                identity.add(('site-channel', host, subtitle))
        # E.g. "SomaFM: Groove Salad" and "Groove Salad" on the same bank.
        for kind, value in groups:
            brand = _key(value.split('.')[0] if kind == 'site' else value)
            channel = title.removeprefix(brand).removesuffix(brand)
            if channel:
                identity.add((kind, value, channel))
    # Fill gaps in spacing only, not identity or catalog network membership.
    if not bank and re.search(r'^radio art\b|\bradio art$', name, re.I):
        if any(re.search(r'(?:^|\.)radioart\.(?:com|online)$', _host(url)) for url in urls | {home}):
            groups.add(('bank', 'radio-art'))
    return identity, groups


def _exposure(counts, signals):
    # A bank, network and homepage can all describe the same relationship.
    return max((counts[key] for key in signals), default=0)


def sequence(stations, briefs, judgments, families):
    """Return release rows and private selection evidence, in approved brief order.

    The judgments encode the prose brief. Stable ID ties keep unrelated edits,
    catalog ordering and changes to the candidate count out of the sequence.
    """
    signals, primary = {}, {}
    for station in stations:
        key = station['id']
        if key in signals:
            raise ValueError(f'Duplicate station: {key}')
        signals[key] = _signals(station, families.get(key))
        primary[key] = next(iter(station.get('genres', [])), None)

    collections, audit = [], {}
    openings, appearances = Counter(), Counter()
    for brief in briefs:
        label = brief['id']
        if label in audit:
            raise ValueError(f'Duplicate brief: {label}')
        fits = judgments.get(label, {})
        pool = {k for k in signals.keys() & fits.keys() if fits[k]['score'] in (3, 4)}
        facets = {k: _key(fits[k]['facet']) for k in pool}
        picked, duplicates, overexposed = [], {}, []
        local = Counter()
        sounds, genres = Counter(), Counter()

        def rank(k):
            identity, groups = signals[k]
            fit = -fits[k]['score']
            if not picked:
                priority = (fit, _exposure(openings, identity), _exposure(openings, groups))
            else:
                # Show different voices and sounds early, then deepen the set.
                priority = (_exposure(local, groups), sounds[facets[k]], fit, genres[primary[k]])
            return (*priority, _exposure(appearances, identity), _exposure(appearances, groups), k)

        while pool and len(picked) < LIMIT:
            winner = min(pool, key=rank)
            picked.append(winner)
            identity, groups = signals[winner]
            local.update(groups)
            sounds[facets[winner]] += 1
            genres[primary[winner]] += 1
            pool.remove(winner)
            # Leave room for a contrasting sibling, but don't build a shelf
            # from one programmer. A shared website alone is too weak to cap.
            full = {g for g in groups if g[0] != 'site' and local[g] >= SIBLING_LIMIT}
            for other in sorted(pool):
                aliases, siblings = signals[other]
                if identity & aliases:
                    duplicates[other] = winner
                    pool.remove(other)
                elif full & siblings:
                    overexposed.append(other)
                    pool.remove(other)

        suppressed = len(picked) < MINIMUM
        audit[label] = {'suppressed': suppressed, 'duplicates': duplicates, 'overexposed': overexposed,
                        'picks': [{'id': k, **fits[k]} for k in picked], 'overflow': sorted(pool)}
        if suppressed:
            continue
        collections.append({'id': label, 'name': brief['name'], 'description': brief['description'],
                            'station_ids': picked})
        for k in picked:
            identity, groups = signals[k]
            appearances.update(identity | groups)
            if k == picked[0]:
                openings.update(identity | groups)
    return collections, audit
