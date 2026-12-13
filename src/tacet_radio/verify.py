"""Check admitted streams with bounded local audio scans; replay cached results by default."""

from __future__ import annotations

import argparse
import hashlib
import re
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

from . import audio
from .hls import parse_media_playlist
from .intake import Row, stream_hold
from .probe import _parse_hls_master, _parse_pls, detect_format
from .triage import triage
from .util import write_json_atomic

SAMPLE_BYTES = 32 * 1024
SEGMENT_BYTES = 256 * 1024
MAX_FETCHES = 6
CACHE = Path('.cache/stream-checks-v1')


def sources(groups: dict[str, Row], admission: Row, hints: Row) -> dict[str, dict[str, str]]:
    """Exact URL -> source ID per verdict. A cohort is evidence, not an ID rewrite."""
    choices = {key: row['choice'] for key, row in admission.items()}
    included = sorted(key for key, choice in choices.items() if choice == 'include')
    missing = set(included) - groups.keys()
    if missing:
        raise ValueError(f'Included ID not eligible: {min(missing)}')

    # A stale assessment must not carry new or disputed streams across identities.
    current = triage(groups)
    disputed = set(current['queues'].get('identity_review', []))
    disputed.update(hints['queues'].get('identity_review', []))
    proposed = {tuple(sorted(ids)) for ids in hints['cohorts']}
    peers = {key: [other for other in ids if other != key]
             for ids in current['cohorts'] if ids in proposed for key in ids}

    result = {}
    for key in included:
        urls = {}
        # Measure disputed candidates independently without resolving their identity.
        for owner in (key, *peers.get(key, ())):
            if owner != key and (owner in disputed or key in disputed or choices.get(owner) != 'include'):
                continue
            group = groups[owner]
            options = list(group['urls'])
            for row in group['listings'].values():
                if not row['hold']:
                    options.extend((row['url'], row['url_resolved']))
            for url in options:
                url = url.strip()
                if url and not stream_hold(url):
                    urls.setdefault(url, owner)
        result[key] = urls
    return result


def quality(check: Row) -> tuple:
    return (check['codec'] == 'flac', check.get('bitrate', 0),
            check.get('channels', 0), check.get('sample_rate', 0))


def check_stream(url: str, fetch: Callable, ffprobe: str) -> Row:
    """Fetch only via harvest, including wrapper targets, variants and segments."""
    seen = set()

    def get(target: str, limit: int):
        if len(seen) >= MAX_FETCHES or target in seen or stream_hold(target):
            return None
        seen.add(target)
        return fetch(target, limit)

    def scan(body: bytes, *, fragmented: bool = False) -> Row | None:
        # Even a short response can be a timed prefix, including HLS segments.
        sample = audio.scan_audio(ffprobe, body, prefix=True, fragmented=fragmented)
        if not sample or not sample.facts.get('sample_rate'):
            return None
        return audio.summarize([sample])

    def visit(target: str, *, wrapper: bool = True, master: bool = True) -> Row | None:
        response = get(target, SAMPLE_BYTES)
        if not response:
            return None
        body, headers, final = response
        raw_type = headers.get('Content-Type') or ''
        kind = detect_format(raw_type, body, final)
        # Publish only the media type, never arbitrary header parameters.
        content_type = raw_type.partition(';')[0].strip().lower()
        if not re.fullmatch(r'[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}', content_type):
            content_type = None
        if kind == 'playlist' and b'#EXT-X-' in body:
            kind = 'hls'  # Tags may follow a long preamble beyond the format sniffer.
        if not master and kind != 'hls':
            return None  # A master variant must itself be a media playlist.
        if kind not in ('playlist', 'hls'):
            if facts := scan(body):
                return {'format': 'audio', 'content_type': content_type, **facts}
            return None
        # Avoid following a URI cut off at the byte cap or a timed prefix.
        if len(body) >= SAMPLE_BYTES or (len(body) >= 4096 and not body.endswith((b'\n', b'\r'))):
            return None
        body = body.strip()
        if kind == 'playlist' and wrapper:
            if body.lower().startswith(b'[playlist]'):
                targets = _parse_pls(body)
            else:
                lines = body.decode('utf-8', 'replace').splitlines()
                targets = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith('#')]
            # A wrapper may list unrelated services. Check in order, don't cherry-pick.
            for entry in targets[:3]:
                try:
                    child = urljoin(final, entry)
                except ValueError:
                    continue
                if result := visit(child, wrapper=False):
                    return {**result, 'format': 'playlist', 'content_type': content_type,
                            'target_format': result['format'], 'target_content_type': result['content_type']}
        if kind != 'hls' or not body.startswith(b'#EXTM3U'):
            return None
        if b'#EXT-X-STREAM-INF' in body:
            if not master:
                return None
            if any(len(line) > 4096 for line in body.splitlines()):
                return None
            variants = _parse_hls_master(body, final)
            variants.sort(key=lambda v: v['bandwidth_kbps'] or 0, reverse=True)
            for variant in variants[:2]:
                if variant.get('_audio_group'):
                    continue
                if result := visit(variant['url'], wrapper=False, master=False):
                    # Only this variant supplied verified audio. Keep its advertised
                    # CODECS and delivery bandwidth distinct from the measured track.
                    rendition = {**variant, **result}
                    if not re.fullmatch(r'[A-Za-z0-9_.+-]+(?: *, *[A-Za-z0-9_.+-]+)*', variant['codecs'] or ''):
                        rendition['codecs'] = None
                    return {**result, 'content_type': content_type, 'renditions': [rendition]}
            return None
        init = b''
        if b'#EXT-X-MAP' in body:
            # Only a single initialization file before the first segment, no byte ranges.
            lines = [line.strip() for line in body.splitlines()]
            maps = [line for line in lines if line.startswith(b'#EXT-X-MAP')]
            if len(maps) != 1 or body.find(b'#EXTINF') < body.find(b'#EXT-X-MAP'):
                return None
            match = re.fullmatch(rb'#EXT-X-MAP:URI="([^"\r\n]+)"', maps[0])
            if not match:
                return None
            body = b'\n'.join(line for line in lines if line != maps[0])
            if not parse_media_playlist(body, final):
                return None
            try:
                init_url = urljoin(final, match[1].decode('utf-8'))
                if not urlsplit(init_url).path.lower().endswith(('.mp4', '.m4a', '.m4s')):
                    return None
            except ValueError:
                return None
            response = get(init_url, SAMPLE_BYTES)
            if not response or len(response[0]) >= SAMPLE_BYTES or response[0][4:8] != b'ftyp':
                return None
            init = response[0]
        for _, segment in parse_media_playlist(body, final)[-2:]:
            response = get(segment, 2_000_000 if init else SEGMENT_BYTES)
            if response and (facts := scan(init + response[0], fragmented=bool(init))):
                return {'format': 'hls', 'content_type': content_type, **facts}
        return None

    facts = visit(url)
    return {'url': url, 'checked_at': datetime.now(timezone.utc).isoformat(),
            'verified': bool(facts), **(facts or {})}


def verify(options: dict[str, dict[str, str]], *, fetch: Callable | None = None,
           workers: int = 12, refresh: bool = False, retry_failed: bool = False,
           cache: Path | None = None) -> Row:
    """Cache successes and failures separately per input URL, never per decision."""
    ffprobe = shutil.which('ffprobe') if fetch else None
    if fetch and not ffprobe:
        raise RuntimeError('Live verification requires ffprobe on PATH')
    cache = CACHE if cache is None else cache
    if fetch:
        cache.mkdir(parents=True, exist_ok=True)

    def cached(url: str) -> Row:
        path = cache / (hashlib.sha256(url.encode()).hexdigest() + '.json')
        if not refresh and path.exists():
            previous = json.loads(path.read_text())
            if previous['verified'] or not retry_failed:
                return previous
        if not fetch:
            raise ValueError(f'Missing stream check {path}; rerun with --live')
        result = check_stream(url, fetch, ffprobe)
        write_json_atomic(path, result)
        return result

    urls = dict.fromkeys(url for entries in options.values() for url in entries)
    checks = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result in pool.map(cached, urls):
            checks[result['url']] = result
            if fetch and len(checks) % 250 == 0:
                print(f'{len(checks)}/{len(urls)} stream checks', flush=True)
    output = {}
    for key, entries in options.items():
        rows = [{**checks[url], 'source_id': owner} for url, owner in entries.items()]
        # Stable ties prefer the candidate's own listing, then registry order.
        best = max((r for r in rows if r['verified']), key=quality, default=None)
        output[key] = {'best': best, 'checks': rows}
    return output


def main() -> None:
    from . import harvest

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='Fetch missing stream checks')
    parser.add_argument('--refresh', action='store_true', help='Repeat cached checks with --live')
    parser.add_argument('--workers', type=int, default=12, choices=range(1, 65))
    parser.add_argument('--retry-failed', action='store_true', help='Retry inconclusive streams only')
    args = parser.parse_args()
    if (args.refresh or args.retry_failed) and not args.live:
        parser.error('--refresh and --retry-failed require --live')
    admission = json.loads(Path('data/admission.json').read_text())
    hints = json.loads(Path('.cache/triage.json').read_text())
    options = sources(harvest.candidates(), admission, hints)
    output = verify(options, fetch=harvest.fetch if args.live else None,
                    workers=args.workers, refresh=args.refresh, retry_failed=args.retry_failed)
    write_json_atomic(Path('data/verified.json'), output)
    print(f"Verified {sum(bool(row['best']) for row in output.values())}/{len(output)} included IDs")


if __name__ == '__main__':
    main()
