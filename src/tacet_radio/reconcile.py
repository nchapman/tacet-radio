"""Incremental catalog decisions, independent of transport and release storage."""
from collections import Counter

from . import collections_engine, harvest, release
from .editorial import digest
from .intake import stream_hold


class AllowanceReached(Exception):
    """Stop this run without losing the remaining queue."""


def fingerprint(group):
    # Health, listener counters, timestamps, reported quality and redirect churn
    # don't invalidate an editorial verdict. Include failed listings in the key.
    return digest([group['name'], group['urls'], {
        uid: [row[k] for k in ('name', 'url', 'homepage', 'countrycode', 'language', 'tags')]
        for uid, row in group['listings'].items()}])


def eligible(group):
    return bool(group['urls']) or any(not v['hold'] for v in group['listings'].values())


def bootstrap(groups, frozen):
    """Adopt both the selected catalog and the old intake's negative decisions."""
    auto = frozen['automatic']
    preview = frozen['preview']
    cards = {}
    for row in preview['stations']:
        key = row['id']
        cards[key] = {'station': row, 'fits': {k: v[key] for k, v in auto['fits'].items() if key in v}}
    return {'version': 1, 'genre_model': preview['genre_model'], 'cards': cards,
            'briefs': auto['briefs'], 'families': auto['families'], 'featured': preview['featured'],
            'seen': {k: fingerprint(g) for k, g in groups.items() if eligible(g)},
            'previous': sorted(uid for g in groups.values() for uid in g['listings']),
            'pending': {}, 'revisions': {},
            'mounts': {uid: row['url'] for entry in cards.values() for source in entry['station']['source_ids']
                       for uid, row in groups[source]['listings'].items()}}


def safe_url(station, url):
    return url and not stream_hold(url) and harvest.destination(url) and not release.hold_reason(station, url)


def project(station, groups):
    """Reconcile individual delivery claims, not whole merged cards, against live sources."""
    active, supported, replacements, fallback = [], set(), [], []
    for key in station['source_ids']:
        group = groups.get(key)
        if not group:
            continue
        claims = list(group['urls'])
        for row in group['listings'].values():
            # A failed upstream probe is not a deletion. Our own check decides.
            if row['hold'] not in (None, 'failed_check'):
                continue
            relay = row['url_resolved'].strip()
            claims.extend([row['url'], relay])
            if not row['hold'] and station['urls']:
                # A card may have had only a resolved relay. If it rotates away,
                # probe its replacement or the original route, never a held URL.
                route = relay if safe_url(station, relay) else row['url']
                if safe_url(station, route):
                    fallback.append(route)
        if claims:
            active.append(key)
            supported.update(claims)
            for url in group['urls']:
                if url not in station['urls'] and safe_url(station, url):
                    replacements.append(url)
    if not active:
        return None
    urls = [u for u in station['urls'] if u in supported and safe_url(station, u)]
    # Public IDs must still be backed by a present source. Keep the original
    # decision privately so a returning UUID needs no editorial regeneration.
    key = station['id'] if station['id'] in active else active[0]
    return {**station, 'id': key, 'source_ids': active, 'urls': list(dict.fromkeys(urls + replacements or fallback))}


def reconcile(state, groups, *, holds=(), force=(), revision=None, process=None):
    """Mutate a private working copy only. Commit it after release validation."""
    cards, seen, pending = state['cards'], state['seen'], state['pending']
    owners = {source: key for key, entry in cards.items() for source in entry['station']['source_ids']}
    held = set(holds)
    stats = Counter()
    previous = set(state['previous'])
    current = {uid for group in groups.values() for uid in group['listings']}
    stats.update(added_listings=len(current - previous), deleted_listings=len(previous - current))
    state['previous'] = sorted(current)
    for key in force:
        if key not in groups or not eligible(groups[key]) or key in held or not revision:
            raise ValueError(f'Invalid or unavailable regeneration target: {key}')
        if key in owners and owners[key] != key:
            raise ValueError(f'Regenerate the primary station instead: {owners[key]}')
        if state['revisions'].get(key) != revision:
            pending[key] = revision
    for key, group in sorted(groups.items()):
        if key in held or not eligible(group):
            continue
        if key not in owners and seen.get(key) != fingerprint(group):
            pending.setdefault(key, None)
    # Remove deleted/held work, not its cached decisions. Failed checks can recover.
    for key in list(pending):
        if key not in groups or key in held:
            del pending[key]
    used = {u: key for key, entry in cards.items()
            if (active := project(entry['station'], groups)) for u in active['urls']}
    for source, owner in owners.items():
        if source not in groups or source in held:
            continue
        station = cards[owner]['station']
        for uid, row in groups[source]['listings'].items():
            url = row['url']
            if row['hold'] or state['mounts'].get(uid) == url or not safe_url(station, url):
                continue
            if url in used and used[url] != owner:
                stats['conflicts'] += 1
                continue
            if url not in station['urls']:
                station['urls'].append(url)
                used[url] = owner
                stats['new_streams'] += 1
            state['mounts'][uid] = url
    for key in dict.fromkeys([*force, *pending]):
        if key not in pending:
            continue
        if process is None:
            break
        group = groups[key]
        if not eligible(group):
            continue
        forced = pending[key]
        try:
            result = process(key, group, forced)
        except AllowanceReached:
            break
        except ValueError:
            stats['deferred'] += 1
            pending[key] = pending.pop(key)  # A single failure must not starve later arrivals.
            continue
        if result:
            row = result['station']
            if row['id'] != key or row['source_ids'] != [key] or not row['urls']:
                raise ValueError('Invalid incremental station')
            if any(u in used and used[u] != key for u in row['urls']):
                # A shared URL is not sufficient evidence of common identity.
                stats['conflicts'] += 1
                result = None
            else:
                if key in cards:
                    old = cards[key]['station']
                    row['source_ids'] = old['source_ids']
                    row['urls'] = list(dict.fromkeys(row['urls'] + old['urls']))
                cards[key] = result
                state['mounts'].update({uid: li['url'] for uid, li in group['listings'].items()})
                used.update(dict.fromkeys(row['urls'], key))
                stats['regenerated' if forced else 'admitted'] += 1
        if not result:
            # A failed replacement must not destroy an existing good card.
            stats['rejected'] += 1
        if forced:
            state['revisions'][key] = forced
        seen[key] = fingerprint(group)
        del pending[key]
    stats['pending'] = len(pending)
    return dict(stats)


def edition(state, groups, holds=(), fit_holds=()):
    rows, active, families = [], {}, {}
    used = set()
    held = set(holds)
    fits = {b['id']: {} for b in state['briefs']}
    for key, entry in state['cards'].items():
        card = entry['station']
        if held.intersection(card['source_ids']):
            continue
        station = project(card, groups)
        if not station:
            continue
        # If an old UUID reappears alongside its replacement, expose the shared
        # delivery once rather than creating a second card or merging identities.
        station['urls'] = [url for url in station['urls'] if url not in used]
        used.update(station['urls'])
        current = station['id']
        active[key] = current
        rows.append(station)
        for label, fit in entry['fits'].items():
            if fit.get('request') not in fit_holds:
                fits[label][current] = fit
        if key in state['families']:
            families[current] = state['families'][key]
    auto = {'briefs': state['briefs'], 'fits': fits, 'families': families}
    lineup, _ = collections_engine.sequence(rows, state['briefs'], fits, families)
    preview = {'complete': True, 'station_count': len(rows), 'stations': rows, 'genre_model': state['genre_model'],
               'featured': [active[k] for k in state['featured'] if k in active], 'collections': lineup}
    return preview, auto
