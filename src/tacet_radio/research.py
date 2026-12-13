"""Collect bounded public page excerpts for an independent description benchmark."""
from __future__ import annotations

import argparse
import json
import re
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

from .editorial import digest
from .harvest import decode_html, destination, fetch
from .intake import Row
from .util import write_json_atomic

CACHE = Path('.cache/research-v1')
STRATA = ('absent', 'reused', 'unique')
LINK = re.compile(r'about|schedule|playlist|program|shows|sendungen|über uns|ueber-uns|sobre|'
                  r'parrilla|grille|émissions|palinsesto|chi siamo|quienes somos|расписание|番組', re.I)


def select(view: Row, shortlist: Row, pilot: set[str], count: int = 30) -> Row:
    counts = Counter()
    selected = {}
    for key in sorted(view, key=lambda k: digest(['description-v1', k])):
        if pilot.intersection(view[key]['members']):
            continue
        entry = shortlist[key]
        group = ('absent' if not entry['state'].get('homepage_description') else
                 'reused' if entry['description_uses'] > 1 else 'unique')
        if counts[group] < count:
            selected[key] = group
            counts[group] += 1
    if any(counts[group] != count for group in STRATA):
        raise ValueError('Insufficient stations for balanced sample')
    return selected


class TextPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = None
        self.lines = []
        self.links = []
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in ('script', 'style', 'svg', 'template', 'noscript'):
            self.skip = tag
        if tag == 'a':
            self.anchor = dict(attrs).get('href')
            if self.anchor and LINK.search(self.anchor):
                self.links.append(self.anchor)

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = None
        if tag == 'a':
            self.anchor = None

    def handle_data(self, data):
        line = ' '.join(data.split())
        if self.skip or not line:
            return
        if self.anchor and LINK.search(line):
            self.links.append(self.anchor)
        self.lines.append(line)


def parse(html: str, url: str) -> Row:
    page = TextPage()
    page.feed(html)
    page.close()
    result = {'text': ' '.join(dict.fromkeys(page.lines))[:4000]}
    origin = destination(url, page=True)
    for link in page.links:
        try:
            candidate = urljoin(url, link).split('#')[0]
        except ValueError:
            continue
        target = destination(candidate, page=True)
        if (origin and target and origin.hostname == target.hostname and not target.query
                and target.path != origin.path and LINK.search(target.path)):
            result['follow'] = candidate
            break
    return result


def collect(url: str, live: bool) -> Row:
    path = CACHE / f'{digest(url)}.json'
    if path.exists():
        try:
            return json.loads(path.read_text())
        except ValueError as exc:
            raise ValueError(f'Corrupt research cache: {path}') from exc
    if not live:
        raise ValueError(f'Missing page {path}; run research --live')
    record = {'url': url, 'at': datetime.now(timezone.utc).isoformat(), 'status': 'unavailable'}
    result = fetch(url, 262144, page=True)
    if result:
        body, headers, final = result
        record.update(final=final, status='non_html')
        if headers.get_content_type() in ('text/html', 'application/xhtml+xml'):
            try:
                record.update(parse(decode_html(body, headers), final), status='html')
            except (AssertionError, ValueError, LookupError):
                record['status'] = 'parse_failed'
    write_json_atomic(path, record)
    return record


def holdout(view: Row, shortlist: Row, pilot: set[str], original: Row) -> Row:
    if set(select(view, shortlist, pilot)) != set(original):
        raise ValueError('Rebuild original research sample before selecting holdout')
    excluded = pilot.union(*(view[k]['members'] for k in original))
    return select(view, shortlist, excluded, 10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    samples = parser.add_mutually_exclusive_group()
    samples.add_argument('--holdout', action='store_true', help='next 10 per stratum for staged evaluation')
    samples.add_argument('--fresh', action='store_true', help='next 20 per stratum for selection validation')
    args = parser.parse_args()
    view = json.loads(Path('data/listening.json').read_text())
    shortlist = json.loads(Path('data/shortlist.json').read_text())
    pilot = tomllib.loads(Path('editorial/description-pilot.toml').read_text())
    output = Path('data/research.json')
    if args.fresh:
        original = json.loads(output.read_text())
        second = holdout(view, shortlist, set(pilot), original)
        if set(second) != set(json.loads(Path('data/research-holdout.json').read_text())):
            raise ValueError('Rebuild research holdout before selecting fresh stations')
        excluded = set(pilot).union(*(view[k]['members'] for k in original.keys() | second.keys()))
        sample = select(view, shortlist, excluded, 20)
        output = Path('data/research-fresh.json')
    elif args.holdout:
        sample = holdout(view, shortlist, set(pilot), json.loads(output.read_text()))
        output = Path('data/research-holdout.json')
    else:
        sample = select(view, shortlist, set(pilot))
    write_json_atomic(output, gather(sample, view, shortlist, args.live))


def gather(sample: Row, view: Row, shortlist: Row, live: bool) -> Row:
    home = json.loads(Path('data/homepages.json').read_text())
    urls = {k: next((p['source'] for p in home.get(k, []) if destination(p['source'], page=True)), '')
            for k in sample}
    pages = {}
    CACHE.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(10) as pool:
        pending = set(urls.values()) - {''}
        for _ in range(2):
            for page in pool.map(lambda u: collect(u, live), sorted(pending)):
                pages[page['url']] = page
            pending = {p['follow'] for p in pages.values() if 'follow' in p} - pages.keys()
    rows = {}
    for k, group in sample.items():
        url = urls[k]
        sources = [pages[url]] if url else []
        if url and 'follow' in pages[url]:
            sources.append(pages[pages[url]['follow']])
        metadata = shortlist[k]['state'].get('homepage_description') or ''
        # Without a description the URL is just the catalog homepage, not an evidence citation.
        metadata_url = shortlist[k]['provenance'].get('source') if metadata else url or None
        rows[k] = {'name': view[k]['name'], 'stratum': group, 'pages': sources,
                   'metadata_url': metadata_url, 'metadata': metadata}
    print(len(rows), 'stations;', len(pages), 'pages;', Counter(p['status'] for p in pages.values()), flush=True)
    return rows


if __name__ == '__main__':
    main()
