"""Bounded HTTP(S) downloads for stream probes and complete HLS samples."""

from __future__ import annotations

import logging
import socket
import zlib
from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException, HTTPMessage, HTTPResponse, HTTPSConnection
from threading import Event, Thread
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit

from .radiobrowser import USER_AGENT

log = logging.getLogger(__name__)
_MAX_REDIRECTS = 5
_MIN_TIMED_PREFIX = 4096


def _body(resp: HTTPResponse, max_bytes: int, complete: bool, prefix: bytearray) -> bytes | None:
    headers = resp.headers
    encoding = ",".join(headers.get_all("Content-Encoding", ["identity"])).lower()
    if resp.status not in (200, 206) or encoding not in ("identity", "gzip"):
        return None
    expected = resp.length
    if not complete and encoding == "identity":
        if expected is None:
            # Stop early for live audio, but keep the full probe budget for playlists.
            mime = headers.get_content_type()
            audio = mime.startswith("audio/") and "mpegurl" not in mime and mime != "audio/x-scpls"
            if audio or mime == "application/octet-stream" or "Content-Type" not in headers:
                max_bytes = min(max_bytes, 32 * 1024)
        while len(prefix) < max_bytes:
            chunk = resp.read1(max_bytes - len(prefix))
            if not chunk:
                break
            prefix.extend(chunk)
        return bytes(prefix) or None

    # Even a prefix probe must receive and validate the entire gzip member.
    if resp.status != 200 or "Content-Range" in headers:
        return None
    if "Transfer-Encoding" in headers and not resp.chunked:
        return None
    lengths = headers.get_all("Content-Length", [])
    if lengths and (len(lengths) != 1 or not lengths[0].isdigit()
                    or expected is None or not 0 < expected < max_bytes):
        return None
    # Fixed storage even if the peer advertises arbitrarily large chunks.
    body = bytearray(max_bytes)
    size = resp.readinto(body)
    if not size or size == max_bytes or (expected is not None and size != expected):
        return None
    wire = memoryview(body)[:size]
    if encoding == "gzip":
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = decoder.decompress(wire, max_bytes)
        if not decoder.eof or decoder.unused_data or len(data) == max_bytes:
            return None
        return data or None
    return bytes(wire)


def _get(
    conn: HTTPConnection, target: str, deadline: float, read: float, max_bytes: int, complete: bool,
) -> tuple[bytes, HTTPMessage] | str | None:
    """One hop. Return a Location without ever consuming the redirect body."""
    connected = Event()
    connect_by = min(deadline, monotonic() + conn.timeout)
    sock = None
    result = None
    # Only identity prefixes publish progress for the deadline fallback.
    prefix = bytearray()
    headers = None

    def timed_prefix():
        if headers is not None and len(prefix) >= _MIN_TIMED_PREFIX:
            return bytes(prefix), headers
        return None

    def run():
        nonlocal sock, result, headers
        try:
            with closing(conn):
                conn.connect()
                sock = conn.sock  # getresponse may detach it for Connection: close
                connected.set()
                if monotonic() >= connect_by:
                    return
                sock.settimeout(read)
                conn.request("GET", target, headers={"User-Agent": USER_AGENT, "Connection": "close"})
                with conn.getresponse() as resp:
                    headers = resp.headers
                    if resp.status in (301, 302, 303, 307, 308):
                        result = headers.get("Location")
                    elif (body := _body(resp, max_bytes, complete, prefix)) is not None:
                        result = body, headers
        except TimeoutError:
            result = timed_prefix()
        except (OSError, HTTPException, ValueError, OverflowError, zlib.error) as exc:
            log.debug("download failed for %s: %s", conn.host, exc)
        finally:
            connected.set()

    # Socket timeouts neither bound DNS nor stop trickling headers or bodies.
    # Bound the caller's wait, and interrupt any in-progress socket read.
    worker = Thread(target=run, daemon=True)
    worker.start()
    if not connected.wait(connect_by - monotonic()):
        return None
    worker.join(min(read, deadline - monotonic()))
    if worker.is_alive():
        partial = timed_prefix()
        if sock is not None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        return partial
    return result


def fetch(
    url: str,
    timeout: tuple[float, float],
    max_bytes: int,
    *,
    complete: bool,
) -> tuple[bytes, str, HTTPMessage] | None:
    """Return a prefix, or a complete nonempty body strictly below the cap.

    All hops share a connect + read deadline. Headers are case insensitive.
    """
    connect, read = timeout
    deadline = monotonic() + connect + read
    if max_bytes <= 0 or connect <= 0 or read <= 0:
        return None
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return None
            remaining = deadline - monotonic()
            if remaining <= 0:
                return None
            client = HTTPSConnection if parts.scheme == "https" else HTTPConnection
            conn = client(parts.hostname, parts.port, timeout=min(connect, remaining))
            target = parts.path or "/"
            if parts.query:
                target += "?" + parts.query
            # http.client expects ASCII; preserve escapes and signed query delimiters.
            target = quote(target, safe="/%?:@!$&'()*+,;=[]")
            result = _get(conn, target, deadline, read, max_bytes, complete)
            if not result:
                return None
            if isinstance(result, str):
                url = urljoin(url, result)
                continue
            body, headers = result
            return body, url, headers
    except (OSError, HTTPException, ValueError) as exc:
        log.debug("invalid download URL: %s", exc)
    return None
