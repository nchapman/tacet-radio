"""Resolve seed nominations against radio-browser.

Keeps the catalog's connection to the original upstream entries: each
nomination is matched by stream URL (strongest signal) or name similarity,
and the best upstream record is attached with an explicit confidence so the
curator knows what to trust. Unresolved nominations stay in the output as
seed-only entries — never silently dropped.
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from typing import Any

from .urls import normalize_url
from .radiobrowser import RadioBrowserClient
from .seeds import _name_key, _url_keys, homepage_host

log = logging.getLogger(__name__)

STRONG_THRESHOLD = 0.75
WEAK_THRESHOLD = 0.5


def search_queries(name: str) -> list[str]:
    """Query ladder: full name, separator-normalized, then brand token."""
    queries = [name]
    normalized = re.sub(r"\s*[-–—:]\s*", " ", name).strip()
    if normalized != name:
        queries.append(normalized)
    first = name.split()[0] if name.split() else ""
    if len(first) > 2 and first not in queries:
        queries.append(first)
    return queries[:3]


def _similarity(a: str, b: str) -> float:
    seq = difflib.SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    jaccard = len(ta & tb) / len(ta | tb) if ta | tb else 0.0
    return max(seq, jaccard)


def score_match(nomination: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the best upstream candidate for a nomination, or None.

    A shared normalized stream URL is an exact match regardless of name.
    Otherwise name similarity (sequence or token overlap) decides, with a
    small homepage bonus. Confidence: exact / strong / weak.
    """
    nom_urls = _url_keys(nomination["urls"])
    nom_name = _name_key(nomination["name"])
    nom_host = homepage_host(nomination.get("homepage"))

    best: tuple[float, dict[str, Any], str] | None = None
    for cand in candidates:
        cand_url = normalize_url(cand.get("url_resolved") or "")
        url_match = cand_url is not None and cand_url in nom_urls
        sim = _similarity(nom_name, _name_key(cand.get("name") or ""))
        host_bonus = 0.1 if nom_host and nom_host == homepage_host(cand.get("homepage")) else 0.0
        score = 1.0 + sim if url_match else sim + host_bonus
        if url_match:
            confidence = "exact"
        elif score >= STRONG_THRESHOLD:
            confidence = "strong"
        elif score >= WEAK_THRESHOLD:
            confidence = "weak"
        else:
            continue
        if best is None or score > best[0]:
            best = (score, cand, confidence)

    if best is None:
        return None
    score, cand, confidence = best
    return {
        "confidence": confidence,
        "score": round(min(score, 1.0), 3),
        "alternatives": len(candidates) - 1,
        "station": cand,
    }


def resolve_nomination(
    client: RadioBrowserClient,
    nomination: dict[str, Any],
    pause: float = 0.25,
) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for query in search_queries(nomination["name"]):
        candidates = client.get_json(
            "/json/stations/search",
            {"name": query, "limit": 25, "order": "clickcount", "reverse": "true"},
        )
        if pause:
            time.sleep(pause)
        if candidates:
            break
    if not isinstance(candidates, list) or not candidates:
        return None
    return score_match(nomination, candidates)
