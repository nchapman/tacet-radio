"""Resolve listening-review identities offline, not admission or release decisions."""
from collections import defaultdict
from copy import deepcopy
import re

from .banks import mount
from .intake import Row, stream_hold
from .listening import compatible, display_name, option_rank
from .onair import SITES
from .triage import homepage, service_name
from .urls import normalize_url


_REASONS = {'identity_review', 'similar_name', 'shared_stream', 'borrowed_only'}


def _title(name: str, endpoint: str) -> str:
    # Keep edition words, frequencies, numbers and '+' channels. Restrict
    # network abbreviations to the provider's actual stream namespace.
    name = service_name(display_name(name))
    name = re.sub(r'\s+(?:\((?:low|high|hifi\.aac|128|320)\)|\[(?:https?|hq|lq)\]|- (?:high|low))$',
                  '', name)
    if re.match(r'(?:jazz|jzr)[a-z0-9-]*\.ice\.infomaniak\.ch/', endpoint):
        name = re.sub(r'^jazz(?:radio\.fr| radio)?\b', 'jazz', name)
    elif endpoint.startswith('drive.uber.radio/uber/cr'):
        name = re.sub(r'^(?:c\.r\.?|classical radio)\s*-\s*|\s*-\s*classical radio$', '', name)
    elif endpoint.startswith('radiorecord.hostingradio.ru/'):
        name = re.sub(r'^радио рекорд\b', 'radio record', name)
    elif endpoint.startswith('streams.radiobob.de/'):
        name = re.sub(r'^radio bob!?(?:\s*-)?\s+bobs\b', 'radio bob', name)
    elif endpoint.startswith(('streams.kcrw.com/e24_', 'media.kcrw.com/pls/kcrwmusic.pls')):
        name = name.removesuffix(' - high')
    elif endpoint == 'stream-relay-geo.ntslive.net/stream':
        name = re.sub(r'^nts radio channel (\d+)$', r'nts radio \1', name)
    # Don't collapse 10.1 into 101.
    name = re.sub(r'(?<=\d)[.,](?=\d)', 'decimal', name)
    return re.sub(r'[^\w+]|_', '', name)


def _rows(group):
    return [row for row in group['listings'].values() if not row['hold']]


def _conflict(ids, endpoint, groups):
    if len(ids) < 2:
        return None
    titles = {_title(groups[k]['name'], endpoint) for k in ids}
    if len(titles) != 1 or '' in titles:
        return 'different_programs'
    rows = [r for k in ids for r in _rows(groups[k])]
    countries = {r['countrycode'] for r in rows if r['countrycode']}
    networks = {groups[k]['network_id'] for k in ids if groups[k].get('network_id')}
    if len(countries) != 1 or len(networks) > 1 or not compatible(rows):
        return 'incompatible_editions'
    # Even identical titles may be regional pages on one network.
    paths = defaultdict(set)
    for row in rows:
        if page := homepage(row):
            host, _, path = page.removeprefix('www.').partition('/')
            if path:
                paths[host].add(path)
    if any(len(values) > 1 for values in paths.values()):
        return 'different_service_pages'
    return None


def _registry(groups):
    claimants = defaultdict(set)
    destinations = defaultdict(set)
    channels = defaultdict(set)
    channel_for = {}
    for key, group in groups.items():
        for url in group['urls']:
            if endpoint := normalize_url(url):
                claimants[endpoint].add(key)
        for row in _rows(group):
            raw = normalize_url(row['url'])
            resolved = normalize_url(row['url_resolved'])
            for endpoint in (raw, resolved):
                if endpoint:
                    claimants[endpoint].add(key)
            # Only provider-specific mounts from known bank sites; never
            # treat a generic host/path or an Icecast port as a channel ID.
            site = (homepage(row) or '').removeprefix('www.').partition('/')[0]
            if family := SITES.get(site):
                for endpoint, url in ((raw, row['url']), (resolved, row['url_resolved'])):
                    if endpoint and (slug := mount(family, url)):
                        channels[family, slug].add(key)
                        channel_for[endpoint] = family, slug
            if raw and resolved and raw != resolved:
                destinations[raw].add(resolved)
    siblings = {endpoint: channels[channel] for endpoint, channel in channel_for.items()}
    return claimants, destinations, siblings


def _index(ready, flagged, groups, claimants):
    if ready.keys() & flagged.keys():
        raise ValueError('Overlapping listening views')
    seen = set()
    owners = defaultdict(set)
    options = defaultdict(list)
    for key in [*ready, *sorted(flagged)]:
        card = ready[key] if key in ready else flagged[key]
        ids = set(card['members'])
        if (key not in ids or len(ids) != len(card['members']) or ids & seen or not ids.issubset(groups)
                or card['name'] != display_name(groups[key]['name'][:300])
                or card['country'] not in {row['countrycode'] for row in _rows(groups[key])}):
            raise ValueError(f'Stale or overlapping listening card: {key}')
        if len(ids) > 1:
            rows = [r for m in ids for r in _rows(groups[m])]
            names = {service_name(display_name(groups[m]['name'])) for m in ids}
            if (len(names) != 1 or not compatible(rows)
                    or {r['countrycode'] for r in rows} != {card['country']}):
                raise ValueError(f'Incompatible listening members: {key}')
        seen.update(ids)
        flags = set(card['review'])
        if bool(flags) != (key in flagged) or flags - _REASONS:
            raise ValueError(f'Misplaced listening card: {key}')
        best = card['best']
        if best is None and 'borrowed_only' in flags and not card['alternates']:
            continue
        if not best or best['source_id'] != key or 'borrowed_only' in flags:
            raise ValueError(f'Wrong primary source: {key}')
        for check in [best, *card['alternates']]:
            url, source = check['url'], check['source_id']
            endpoint = normalize_url(url)
            if (check['verified'] is not True or stream_hold(url) or source not in ids
                    or source not in claimants[endpoint]):
                raise ValueError(f'Invalid or stale verified option: {key}')
            if key in ready and owners[endpoint] - {key}:
                raise ValueError(f'Conflicting ready endpoints: {key}')
            owners[endpoint].add(key)
            if key in flagged:
                options[endpoint].append(check)
    return owners, options


def resolve(ready: Row, flagged: Row, groups: Row) -> tuple[Row, Row]:
    """Return only new listening cards and one decision per original review card."""
    claims, destinations, siblings = _registry(groups)
    owners, options = _index(ready, flagged, groups, claims)
    rejected = {}
    proposals = set()
    for endpoint, checks in options.items():
        keys = owners[endpoint]
        if keys & ready.keys():
            rejected[endpoint] = 'reserved_by_ready'
            continue
        # Registry-only listings can veto a mount, never supply options or
        # link cards. Include every member, not just the two best sources.
        members = {m for key in keys for m in flagged[key]['members']}
        conflict = None
        if len(keys) > 1 or claims[endpoint] - members:
            conflict = _conflict(claims[endpoint] | members, endpoint, groups)
        # A shared bank mount is negative evidence only, not permission
        # to fold independent renditions or borrow a sibling's metadata.
        peers = siblings.get(endpoint, set()) - members
        if not conflict and peers and _conflict(peers | members, endpoint, groups):
            conflict = 'disputed_bank_mount'
        if not conflict and any(c['format'] == 'playlist' for c in checks):
            # A different playlist URL pointing back to a disputed feed is
            # not an independent alternative (e.g. SomaFM Black Rock FM).
            for target in sorted(destinations.get(endpoint, ())):
                outside = claims[target] - members
                if owners[target] & ready.keys() or (outside and _conflict(outside | members, target, groups)):
                    conflict = 'disputed_playlist_target'
                    break
        if conflict:
            rejected[endpoint] = conflict
        elif len(keys) > 1:
            proposals.add(tuple(sorted(keys)))

    # Require a common verified endpoint. Prefer larger direct sets; don't
    # let a second endpoint of a bridge card extend the chosen set.
    cluster = {key: (key,) for key in flagged}
    for keys in sorted(proposals, key=lambda ks: (-len(ks), ks)):
        if all(len(cluster[k]) == 1 for k in keys):
            for key in keys:
                cluster[key] = keys

    clean = defaultdict(list)
    removed = defaultdict(dict)
    for endpoint, checks in options.items():
        sets = {cluster[k] for k in owners[endpoint] if k in flagged}
        if len(sets) > 1:
            rejected.setdefault(endpoint, 'overlapping_groups')
        for keys in sets:
            if endpoint in rejected:
                removed[keys][endpoint] = rejected[endpoint]
            else:
                clean[keys].extend(checks)

    extra, audit = {}, {}
    for keys in sorted(set(cluster.values())):
        # Only an original card ID can anchor downstream homepage evidence.
        ranked = sorted(clean[keys], key=option_rank, reverse=True)
        best = next((c for c in ranked if c['source_id'] in keys), None)
        target = best['source_id'] if best else None
        if best:
            unique = {normalize_url(best['url']): best}
            for check in ranked:
                unique.setdefault(normalize_url(check['url']), check)
            card = dict(flagged[target], best=best, alternates=list(unique.values())[1:], review=[])
            if len(keys) > 1:
                card.update(members=sorted(m for k in keys for m in flagged[k]['members']),
                            basis='verified_endpoint')
            extra[target] = deepcopy(card)
        for key in keys:
            if not best:
                action = 'hold'
                reason = 'no_clean_primary' if clean[keys] else 'no_independent_endpoint'
                if not flagged[key]['best']:
                    reason = 'borrowed_only'
            elif len(keys) > 1:
                action = 'process' if key == target else 'consolidate'
                reason = 'same_program_shared_endpoint'
            else:
                action = 'process'
                reason = 'clean_alternative' if removed[keys] else 'independent_verified_endpoint'
            audit[key] = {'action': action, 'reason': reason, 'target': target}
            if removed[keys]:
                audit[key]['removed'] = removed[keys]
    return extra, audit
