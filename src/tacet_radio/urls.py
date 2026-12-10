"""Stream URL normalization shared by seed merging and upstream resolution."""

from __future__ import annotations

from urllib.parse import urlsplit


def normalize_url(url: str) -> str | None:
    """Canonical identity key for a stream URL, or None if unusable.

    Scheme-agnostic (http/https of the same host+path+query is one stream),
    host lowercased, default ports and trailing path slashes removed, fragment
    dropped. Query is kept verbatim — some streams carry auth tokens there.
    """
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        port = parts.port  # lazy property: raises on invalid/out-of-range ports
    except ValueError:
        return None
    if not host:
        return None
    host = host.lower()
    if port is not None and not (
        (parts.scheme == "http" and port == 80) or (parts.scheme == "https" and port == 443)
    ):
        host = f"{host}:{port}"
    path = parts.path.rstrip("/")
    key = f"{host}{path}"
    if parts.query:
        key += f"?{parts.query}"
    return key
