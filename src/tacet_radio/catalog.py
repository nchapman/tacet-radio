"""The integration artifact: catalog.json.

A stable, flat projection of the working file (seeds.json) for player and
curator integration. Review scaffolding (weak candidates, match scores,
resolve metadata) stays in seeds.json; consumers only get what they need
to play, display, and attribute stations.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


# Optional per-stream playback and audio quality facts, projected only when known.
_STREAM_META_FIELDS = (
    "target_format",
    "target_content_type",
    "codec",
    "profile",
    "bitrate",
    "bitrate_source",
    "sample_rate",
    "channels",
    "renditions",
)


def _stream_entry(st: dict[str, Any]) -> dict[str, Any]:
    entry = {
        "url": st["url"],
        "format": st["format"],
        "content_type": st.get("content_type"),
    }
    for key in _STREAM_META_FIELDS:
        value = st.get(key)
        if value is not None:
            entry[key] = value
    return entry


def _slug(name: str) -> str:
    key = unicodedata.normalize("NFKD", name.casefold())
    key = "".join(c for c in key if not unicodedata.combining(c))
    key = re.sub(r"[^a-z0-9]+", "-", key).strip("-")
    return key or "station"


def build_catalog(seeds: dict[str, Any], exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    """Project the working catalog into the integration schema."""
    excluded = {n.casefold() for n in exclude}
    stations: list[dict[str, Any]] = []
    used: set[str] = set()
    for s in seeds["stations"]:
        if s["demoted"] or s["name"].casefold() in excluded:
            continue
        base = _slug(s["name"])
        slug = base
        n = 1
        while slug in used:  # suffix until unique (a literal "FIP 2" can collide)
            n += 1
            slug = f"{base}-{n}"
        used.add(slug)

        upstream = (s.get("upstream") or {}).get("station")
        radiobrowser = None
        if upstream:
            radiobrowser = {
                "stationuuid": upstream["stationuuid"],
                "codec": upstream.get("codec"),
                "bitrate": upstream.get("bitrate"),
                "country": upstream.get("country"),
                "language": upstream.get("language"),
                "lastcheckok": bool(upstream.get("lastcheckok")),
                "lastchecktime": upstream.get("lastchecktime_iso8601"),
            }

        stations.append(
            {
                "id": slug,
                "name": s["name"],
                "genre": s.get("genre"),
                "homepage": s.get("homepage"),
                "artwork": (s.get("artwork") or {}).get("url"),
                # Verified-playable stream URLs (schema v1 had no probing;
                # absent `streams` means unverified).
                "urls": s["urls"],
                "streams": [_stream_entry(st) for st in s.get("streams", [])],
                "radiobrowser": radiobrowser,
            }
        )

    return {
        "schema_version": 3,
        "generated_at": seeds["generated_at"],
        "sources": [
            {k: src[k] for k in ("name", "repo", "license", "commit")}
            for src in seeds["sources"]
        ],
        "station_count": len(stations),
        "stations": stations,
    }
