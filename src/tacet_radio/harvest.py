"""Collect homepage evidence for the eligible registry. No JS, links or image downloads."""
from __future__ import annotations

import argparse
import json
import re
import socket
import sqlite3
import ssl
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from html.parser import HTMLParser
from http.client import HTTPConnection, HTTPMessage
from ipaddress import IPv4Address
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from urllib.parse import quote, urljoin, urlsplit

from .download import _get
from .editorial import digest
from .intake import Row
from .util import write_json_atomic

CACHE = Path('.cache/homepages-v1')
TLS = ssl.create_default_context()
SLOTS = BoundedSemaphore(80)
LOCKS = [Lock() for _ in range(4096)]
LAST: dict[str, float] = {}


def candidates() -> dict[str, Row]:
    with closing(sqlite3.connect('file:data/registry.sqlite?mode=ro', uri=True)) as db:
        return {key: json.loads(payload) for key, payload in db.execute(
            'SELECT id,payload FROM candidates WHERE present AND eligible ORDER BY id')}


def destination(url: str, *, page: bool = False):
    if len(url) > 4096 or re.search(r'[\x00-\x1f\\\x7f]', url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname or ''
    except ValueError:
        return None
    if (parts.scheme not in ('http', 'https') or parts.username is not None
            or not re.fullmatch(r'[a-z0-9.-]+\.[a-z0-9]+', host) or len(host) > 253
            or parts.path.startswith('//') or host.endswith(('.internal', '.local', '.localhost', '.localdomain'))):
        return None
    if port is not None and port not in (80, 443) and (page or port < 1024):
        return None
    return parts


class PublicConnection(HTTPConnection):
    """Pin the validated IPv4 address while retaining Host, SNI and certificate checks."""
    def __init__(self, parts):
        self.secure = parts.scheme == 'https'
        self.default_port = 443 if self.secure else 80
        super().__init__(parts.hostname, parts.port, timeout=4)

    def connect(self):
        try:
            ips = [IPv4Address(self.host)]
        except ValueError:
            if not SLOTS.acquire(blocking=False):
                raise OSError('DNS capacity exhausted')
            try:
                answers = socket.getaddrinfo(self.host + '.', self.port, socket.AF_INET, socket.SOCK_STREAM)
            finally:
                SLOTS.release()
            ips = [IPv4Address(a[4][0]) for a in answers]
        if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
            raise OSError('Not a public IPv4 destination')
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect((str(ips[0]), self.port))
        if self.secure:
            self.sock = TLS.wrap_socket(self.sock, server_hostname=self.host)


class IcyConnection(PublicConnection):
    def putrequest(self, method, url, **kwargs):
        super().putrequest(method, url, **kwargs)
        self.putheader('Icy-MetaData', '1')


def fetch(url: str, limit: int, *, page: bool = False, icy: bool = False) -> tuple[bytes, HTTPMessage, str] | None:
    seen = set()
    deadline = monotonic() + 18
    for _ in range(5):
        parts = destination(url, page=page)
        if not parts or url in seen:
            break
        seen.add(url)
        target = (parts.path or '/') + ('?' + parts.query if parts.query else '')
        host = parts.hostname
        with LOCKS[hash(host) % len(LOCKS)]:
            # Serialize each host, including redirects to shared streaming infrastructure.
            delay = LAST.get(host, 0) + 0.35 - monotonic()
            if delay > 0:
                sleep(delay)
            if monotonic() >= deadline:
                break
            LAST[host] = monotonic()
            connection = IcyConnection if icy else PublicConnection
            result = _get(connection(parts), quote(target, safe="/%?:@!$&'()*+,;=[]"),
                          deadline, 6, limit, False)
        if not result:
            break
        if not isinstance(result, str):
            return *result, url
        try:
            url = urljoin(url, result)
        except ValueError:
            break
    return None


class Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields = {}
        self.done = self.in_title = False
        self.title = []

    def handle_starttag(self, tag, attrs):
        if tag == 'body':
            self.done = True
        if self.done:
            return
        if tag == 'title':
            self.in_title = True
        if tag != 'meta':
            return
        a = dict(attrs)
        key = (a.get('name') or a.get('property') or '').lower()
        text = ' '.join((a.get('content') or '').split())
        if text and key in ('description', 'og:description', 'twitter:description', 'og:image', 'og:title'):
            self.fields.setdefault(key.replace(':', '_'), text[:2048 if key == 'og:image' else 500])

    def handle_data(self, data):
        if self.in_title and not self.done:
            self.title.append(data)

    def handle_endtag(self, tag):
        if tag == 'head':
            self.done = True
        if tag == 'title':
            self.in_title = False


def decode_html(body: bytes, headers: HTTPMessage) -> str:
    enc = headers.get_content_charset()
    if not enc:
        match = re.search(rb'<meta\s[^>]*?charset=[\s\'\"]*([\w-]+)', body[:4096], re.I)
        enc = match[1].decode('ascii').lower() if match else 'utf-8'
    if not re.fullmatch('utf-?8|iso-8859-[0-9]+|windows-125[0-8]|gbk|gb2312|big5|shift_jis|euc-kr', enc):
        enc = 'utf-8'
    return body.decode(enc, 'replace')


def extract(body: bytes, headers: HTTPMessage, final: str) -> Row:
    head = Head()
    head.feed(decode_html(body, headers))
    fields = head.fields
    title = ' '.join(''.join(head.title).split())[:300]
    if title:
        fields['title'] = title
    if image := fields.pop('og_image', None):
        absolute = urljoin(final, image)
        if destination(absolute, page=True):
            fields['og_image'] = absolute
    return fields


def pages(group: Row) -> list[str]:
    return sorted({r['homepage'].strip().split('#')[0] for r in group['listings'].values()
                   if not r['hold'] and r['homepage'].strip().split('#')[0]})


def path_for(url: str) -> Path:
    key = digest(url)
    return CACHE / key[:2] / (key + '.json')


def evidence(group: Row) -> list[Row] | None:
    files = [path_for(u) for u in pages(group)]
    if not all(p.exists() for p in files):
        return None
    return [json.loads(p.read_text()) for p in files]


def harvest(url: str) -> Row:
    path = path_for(url)
    if path.exists():
        return json.loads(path.read_text())
    record = {'source': url, 'retrieved_at': datetime.now(timezone.utc).isoformat(), 'status': 'unsupported'}
    if destination(url, page=True):
        record['status'] = 'unavailable'
        result = fetch(url, 131072, page=True)
        if result:
            body, headers, final = result
            record.update(final=final, status='non_html')
            if headers.get_content_type() in ('text/html', 'application/xhtml+xml'):
                try:
                    record.update(extract(body, headers, final), status='html')
                except (AssertionError, ValueError, LookupError):
                    record['status'] = 'parse_failed'
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(path, record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--workers', type=int, default=32, choices=range(1, 65))
    args = parser.parse_args()
    groups = candidates()
    urls = list(dict.fromkeys(url for group in groups.values() for url in pages(group)))
    print(len(groups), 'candidates;', len(urls), 'distinct pages', flush=True)
    counts = Counter()
    if not args.live:
        urls = [url for url in urls if path_for(url).exists()]
    with ThreadPoolExecutor(args.workers) as pool:
        for i, row in enumerate(pool.map(harvest, urls), 1):
            counts[row['status']] += 1
            if any(row.get(k) for k in ('description', 'og_description', 'twitter_description')):
                counts['with_description'] += 1
            if i % 5000 == 0:
                print(i, counts, flush=True)
    print(counts)


if __name__ == '__main__':
    main()
