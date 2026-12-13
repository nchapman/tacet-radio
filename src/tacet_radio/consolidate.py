"""Fold corroborated alternate feeds into validated, curated catalog cards only."""
from collections import Counter

from .listening import option_rank


# Only combinations supported by banks.mount and banks.corroboration. A new
# discovery hint must not silently become permission to retire catalog IDs.
_NAMED = {'radio-bob', 'radio-art', 'fluxfm', 'exclusively'}
_BANKS = {'somafm_slug': {'somafm'}, 'mount_and_station_name': _NAMED,
          'mount_and_track': _NAMED | {'caprice'}}


def _rank(stream):
    # Preview streams omit undetected codec metadata.
    return option_rank({'codec': '', **stream})


def _combine(rows):
    card = rows[0].copy()
    for field in ('country', 'state', 'iso_3166_2', 'geo_lat', 'geo_long', 'network_id'):
        known = {r[field] for r in rows if r.get(field) not in (None, '')}
        if len(known) > 1:
            return None
        if known:
            card[field] = next(iter(known))
    if not card.get('artwork'):
        art = next((r for r in rows if r.get('artwork')), None)
        if art:
            card.update(artwork=art['artwork'], artwork_colors=art['artwork_colors'])
    card['source_ids'] = list(dict.fromkeys(k for r in rows for k in r['source_ids']))
    streams = sorted((s for r in rows for s in r['streams']), key=_rank, reverse=True)
    options = {}
    for stream in streams:
        options.setdefault(stream['url'], stream)
    card.update(urls=list(options), streams=list(options.values()))
    return card


def consolidate(stations, banks, protected):
    """Return cards in surviving catalog order and an audit of retired IDs."""
    available = {s['id']: s for s in stations}
    channels = banks.get('channels', {})
    counts = Counter(k for group in channels.values() for k in group['members'])
    unsafe = set(banks.get('possible_fallback', [])) | {k for k, n in counts.items() if n > 1}
    report = []
    for primary, group in sorted(channels.items()):
        members = set(group['members'])
        if (primary not in members or members & unsafe
                or group.get('bank') not in _BANKS.get(group.get('basis'), ())):
            continue
        ids = members & available.keys()
        pinned = ids & protected
        if len(ids) < 2 or len(pinned) > 1:
            continue
        if pinned:
            primary = next(iter(pinned))
        elif primary not in ids:
            # The bank winner may be held or not approved. Break quality ties
            # by ID, independently of catalog order or batch boundaries.
            primary = max(ids, key=lambda k: (max(map(_rank, available[k]['streams'])), k))
        aliases = sorted(ids - {primary})
        merged = _combine([available[k] for k in [primary, *aliases]])
        if merged is None:
            continue
        available[primary] = merged
        for key in aliases:
            del available[key]
        report.append({'id': primary, 'aliases': aliases, 'basis': group['basis']})
    return list(available.values()), report
