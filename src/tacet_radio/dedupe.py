"""Duplicate detection and merging.

radio-browser carries many entries for the same real stream (http vs https,
trailing slashes, renamed copies). We merge conservatively on the normalized
stream URL only — same-brand stations with genuinely different streams (e.g.
Radio Paradise's mixes) must stay separate, so name/homepage similarity is
deliberately NOT a merge signal. Near-duplicates across different CDN hosts
are left for the curator.

The winning record keeps its own upstream values (no invented aggregates);
losing stationuuids are preserved as aliases so provenance and click reporting
survive the merge.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

_METADATA_FIELDS = ("favicon", "homepage", "tags", "language", "countrycode", "codec")


def normalize_url(url: str) -> str | None:
    """Canonical dedupe key for a stream URL, or None if unusable.

    Scheme-agnostic (http/https of the same host+path+query is one station),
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


def _completeness(station: dict[str, Any]) -> int:
    score = sum(1 for f in _METADATA_FIELDS if (station.get(f) or "").strip())
    try:
        if int(station.get("bitrate") or 0) > 0:
            score += 1
    except (TypeError, ValueError):
        pass
    return score


def _safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _winner_key(station: dict[str, Any]) -> tuple:
    # A clean HTTP stream beats an HTTPS one with a broken certificate.
    ssl_ok = 0 if _safe_int(station.get("ssl_error")) == 1 else 1
    https = 1 if (station.get("url_resolved") or "").startswith("https://") else 0
    # Clicks before votes: reported plays are honest, votes are farmed.
    return (
        ssl_ok,
        https,
        _safe_int(station.get("clickcount")),
        _safe_int(station.get("votes")),
        _completeness(station),
    )


def merge_tags(stations: list[dict[str, Any]]) -> list[str]:
    """Union of comma-separated tag strings, case-insensitive, first-seen order."""
    seen: set[str] = set()
    tags: list[str] = []
    for station in stations:
        for tag in (station.get("tags") or "").split(","):
            tag = tag.strip()
            if tag and tag.lower() not in seen:
                seen.add(tag.lower())
                tags.append(tag)
    return tags


def dedupe(stations: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Merge stations sharing a normalized stream URL.

    Returns (kept stations, number of merged-away duplicates). Each kept
    station gains `alias_stationuuids` (may be empty) and a merged `tags` list.
    Stations with unusable URLs pass through unmerged.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    unkeyed: list[dict[str, Any]] = []
    for station in stations:
        key = normalize_url(station.get("url_resolved") or "")
        if key is None:
            unkeyed.append(dict(station, alias_stationuuids=[], tags=merge_tags([station])))
        else:
            groups.setdefault(key, []).append(station)

    kept: list[dict[str, Any]] = []
    merged = 0
    for group in groups.values():
        group.sort(key=_winner_key, reverse=True)
        winner = dict(group[0])
        winner["alias_stationuuids"] = sorted(s["stationuuid"] for s in group[1:])
        winner["tags"] = merge_tags(group)
        kept.append(winner)
        merged += len(group) - 1

    kept.extend(unkeyed)
    kept.sort(key=lambda s: (-_safe_int(s.get("clickcount")), s.get("name") or "", s["stationuuid"]))
    return kept, merged
