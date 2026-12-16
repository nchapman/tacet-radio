"""Process one eligible registry group without rebuilding the frozen pipeline inputs."""
from hashlib import sha256
import math
import re

from . import (admission, automation, curate, enrich, genre_check, harvest, listening, logos,
               release, research, search, selection, staged, verify)
from .editorial import digest
from .intake import stream_hold


def _playback(key, group, workers, live):
    urls = list(group['urls'])
    for listing in group['listings'].values():
        if not listing['hold']:
            urls.extend((listing['url'], listing['url_resolved']))
    options = {url: key for raw in urls if (url := raw.strip()) and not stream_hold(url)
               and harvest.destination(url) and not release.hold_reason({'id': key}, url)}
    checks = verify.verify({key: options}, fetch=harvest.fetch if live else None,
                           retry_failed=live, workers=workers)[key]['checks']
    playable = [s for s in checks if s['verified'] is True]
    if not playable:
        raise ValueError('No verified playback')
    return [s['url'] for s in sorted(playable, key=listening.option_rank, reverse=True)]


def _research(group, live):
    pages = harvest.evidence(group)
    if pages is None:
        if not live:
            raise ValueError('Missing homepage evidence')
        pages = [harvest.harvest(url) for url in harvest.pages(group)]
    # Reuse admission's metadata normalization, not a second paid screening rubric.
    payload, source = admission.request_for(group, pages)
    state = payload['state']
    view = {'name': listening.display_name(state['name']),
            'country': next((m['countrycode'] for m in state['metadata'] if m.get('countrycode')), ''),
            'domain': next((m['domain'].removeprefix('www.') for m in state['metadata'] if m.get('domain')), '')}
    # research.gather reads the old edition's homepage index. Use this group's
    # harvested sources instead, with the same single optional follow-up page.
    home = next((p['source'] for p in pages if harvest.destination(p['source'], page=True)), None)
    excerpts = []
    if home:
        if live:
            research.CACHE.mkdir(parents=True, exist_ok=True)
        page = research.collect(home, live)
        excerpts.append(page)
        if page.get('follow') and page['follow'] != home:
            excerpts.append(research.collect(page['follow'], live))
    item = {'name': view['name'], 'metadata': state.get('homepage_description', ''),
            'metadata_url': source.get('source', home), 'pages': excerpts}
    return view, item, pages


def _select(key, view, item, complete, parallel, search_limit, usage):
    def verdict(sources, sites):
        output = complete(selection.request_for(view['name'], sources, selection.CALIBRATED))
        return selection.calibrated_decision(output, sources, original, sites, False)['verdict']

    sources = enrich.sources(item, True)
    original = len(sources)
    decision = verdict(sources, {}) if sources else 'no_evidence'
    if decision in ('unknown', 'no_evidence'):
        marker = search.CACHE / f'{digest(search.query(view))}.attempt'
        reserved = marker.exists()
        try:
            expanded, audit = search.augment({key: item}, {key: view}, parallel, search_limit, once=True)
        finally:
            if not reserved and marker.exists():
                usage['searches'] += 1
        if audit[key].get('status') == 'failed':
            raise ValueError('Uncertain Fast search')
        sources = enrich.sources(expanded[key], True)
        if len(sources) > original:
            decision = verdict(sources, audit[key]['sites'])
    if decision in ('routine', 'no_evidence'):
        return None
    if decision != 'case':
        raise ValueError('Uncertain selection')
    return {'name': view['name'], 'sources': sources}


def _draft(run, complete):
    stage = 'identify'
    while stage in staged.PROMPTS:
        payload = staged.request_for(stage, run, cards=True)
        if stage in ('write', 'shorten'):
            # Replay existing requests (including reservations) before buying a
            # caption-sized draft. Never truncate or edit copy after verification.
            if not (enrich.CACHE / f'{digest(payload)}.json').exists():
                system = payload['messages'][0]
                system['content'] = system['content'].replace(
                    'one or two short natural English sentences, aim for 130 characters, maximum 200.',
                    'one plain English sentence or phrase, maximum 90 characters including spaces. No markup.'
                ).replace('under 120 characters', 'under 90 characters')
        output = complete(payload)
        status = staged.advance(stage, run, output, cards=True)
        if status == 'verify':
            text = run['candidate']['description']
            if len(text) > 90 or re.search(r'[<>*`]|\[[^]]+\]\(', text):
                status = 'shorten' if stage == 'write' else 'invalid'
        stage = status
    if stage in ('thin_evidence', 'abstained', 'rejected'):
        return None
    if stage != 'draft':
        raise ValueError(f'Uncertain description: {stage}')
    return run['card']


def _evaluate(station, run, complete, fit_holds):
    fits = {}
    # Use curate's nomination and assessment rules, but not its edition-wide
    # abstentions file or concurrent batches that can overshoot the stop threshold.
    for label, _, payload in curate.requests([station.copy()], {station['id']: run}, curate.briefs()):
        if label and digest(payload) in fit_holds:
            continue
        output = complete(payload)
        if label is None:
            audit = genre_check.assess(station, output)
            if not audit['valid'] or any(d['outcome'] == 'uncertain' for d in audit['decisions']):
                raise ValueError('Uncertain genre assessment')
            station.update(genres=audit['genres'], content_type=audit['content_type'])
        else:
            fit = curate.assessment(output, run)
            if fit.get('invalid'):
                raise ValueError('Uncertain collection assessment')
            if fit['score'] in (3, 4):
                fits[label] = {'score': fit['score'], 'facet': fit['facet'], 'request': digest(payload)}
    return fits


def _artwork(station, group, pages, root, live):
    icons = [r.get('favicon') for r in group['listings'].values() if not r['hold']]
    for candidates in (icons, [p.get('og_image') for p in pages]):
        url = next((u for u in candidates if u and harvest.destination(u, page=True)), None)
        if not url:
            continue
        try:
            try:
                cached = logos.acquire(url, False)
            except ValueError:
                if not live or not (result := harvest.fetch(url, logos.LIMIT + 1, page=True)):
                    continue
                body = result[0]
            else:
                if cached['status'] != 'ok':
                    continue
                body = (logos.OUTPUT / f"{cached['sha256']}.png").read_bytes()
            if not (decoded := logos.normalize(body)):
                continue
            size, png, colors = decoded
            path = f'artwork/{sha256(png).hexdigest()}.png'
            if (min(size) * 4 < max(size) * 3 or path in release.REJECTED_ART
                    or path == release.WRONG_ART.get(station['id'])):
                continue
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                with target.open('xb') as out:
                    out.write(png)
            if target.read_bytes() == png:
                station.update(artwork=path, artwork_colors=colors)
                return
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue


def process(key, group, *, token, parallel, budget, search_limit, workers, root, live,
            usage=None, revision=None, fit_holds=()):
    """Return a verified frozen card and positive fits, None for rejection, or raise to defer."""
    if (not math.isfinite(budget) or budget < 0 or type(search_limit) is not int or search_limit < 0
            or type(workers) is not int or not 1 <= workers <= 32):
        raise ValueError('Invalid intake budget, search limit or worker count')
    if not live:
        token = parallel = None
    if live and (not token or not budget):
        raise ValueError('Live intake requires an OpenRouter token and positive budget')
    costs = []
    if usage is None:
        usage = {'searches': 0, 'usd': 0, 'calls': 0}

    def complete(payload):
        if revision:
            # Keep ordinary cached decisions intact and make a forced run resumable.
            path = enrich.CACHE / f'{digest(payload)}.json'
            if path.exists():
                enrich.completion(payload, None)  # Never bypass uncertain billing.
            system, user = payload['messages']
            system = {**system, 'content': system['content'] + f'\nEditorial revision: {revision}.'}
            payload = {**payload, 'messages': [system, user]}
        answer, new = enrich.completion(payload, token)
        if new:
            costs.append(enrich.reported_cost(answer, payload))
            usage['usd'] += costs[-1]
            usage['calls'] += 1
            if math.fsum(costs) >= budget:
                raise ValueError('OpenRouter budget exhausted')
        return staged.decode(answer)

    urls = _playback(key, group, workers, live)
    view, item, pages = _research(group, live)
    run = _select(key, view, item, complete, parallel, search_limit, usage)
    if not run or not (card := _draft(run, complete)):
        return None
    station = {'id': key, 'name': card['title'], 'country': view['country'],
               'description': card['description'], 'genres': card['genres'], 'content_type': card['content_type'],
               'homepage': item['metadata_url'], 'source_ids': [key], 'network_id': group['network_id'],
               'artwork': None, 'artwork_colors': [], 'urls': urls}
    fits = _evaluate(station, run, complete, fit_holds)
    _artwork(station, group, pages, root, live)
    return {'station': {k: station[k] for k in (*automation.CARD_FIELDS, 'urls')}, 'fits': fits}
