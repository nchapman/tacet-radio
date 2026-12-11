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
import unicodedata
from typing import Any
from urllib.parse import quote

from requests import HTTPError

from .urls import normalize_url
from .radiobrowser import RadioBrowserClient
from .seeds import _url_keys, homepage_host

log = logging.getLogger(__name__)

STRONG_THRESHOLD = 0.75
WEAK_THRESHOLD = 0.5
# Candidates scoring within this band of the best are treated as the same
# station family; among them prefer the higher-quality stream.
QUALITY_TIE_BAND = 0.05
_GENERIC_WORDS = {"fm", "radio", "of", "the", "a", "and"}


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


def _match_key(name: str) -> str:
    """Aggressive normalization for matching only (not for merge identity).

    Folds accents, treats underscores/separators as spaces, drops broadcast
    frequencies and generic words (fm/radio), and naively de-pluralizes, so
    'FIP Nouveautes' == 'FIP Nouveautés' and 'OpenLab FM' == 'OpenLab Radio'.
    """
    key = unicodedata.normalize("NFKD", name.casefold())
    key = "".join(c for c in key if not unicodedata.combining(c))
    key = re.sub(r"\b\d{2,3}\.\d\b", " ", key)  # frequencies, before punctuation strip
    key = key.replace("_", " ")
    key = re.sub(r"\s*[-–—:|]\s*", " ", key)
    key = re.sub(r"[^\w\s]", " ", key)
    tokens = [t[:-1] if t.endswith("s") and len(t) > 4 else t for t in key.split()]
    return " ".join(t for t in tokens if t not in _GENERIC_WORDS)


def _similarity(a: str, b: str) -> float:
    """Hybrid name similarity, validated against hand-labeled match audits.

    Token blend (coverage + Jaccard) is primary; character sequence ratio is
    a fallback for concatenated/abbreviated names, halved when one name is a
    strict substring of the other (the 'TM Radio' vs 'GTM Radio' trap).
    """
    qk, ck = _match_key(a), _match_key(b)
    if not qk or not ck:
        return 0.0  # nothing left to compare (e.g. name was only "FM")
    ta, tb = set(qk.split()), set(ck.split())
    coverage = len(ta & tb) / len(ta) if ta else 0.0
    jaccard = len(ta & tb) / len(ta | tb) if ta | tb else 0.0
    blend = 0.5 * coverage + 0.5 * jaccard
    seq = difflib.SequenceMatcher(None, qk, ck).ratio()
    if qk and ck and qk != ck and (qk in ck or ck in qk):
        seq *= 0.5
    return max(blend, seq)


def score_match(nomination: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick the best upstream candidate for a nomination, or None.

    A shared normalized stream URL is an exact match regardless of name.
    Otherwise name similarity (sequence or token overlap) decides, with a
    small homepage bonus. Confidence: exact / strong / weak.
    """
    nom_urls = _url_keys(nomination["urls"])
    nom_host = homepage_host(nomination.get("homepage"))

    scored: list[tuple[float, dict[str, Any], str]] = []
    for cand in candidates:
        cand_url = normalize_url(cand.get("url_resolved") or "")
        url_match = cand_url is not None and cand_url in nom_urls
        sim = _similarity(nomination["name"], cand.get("name") or "")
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
        scored.append((score, cand, confidence))

    if not scored:
        return None
    best_score = max(s for s, _, _ in scored)
    # Among near-tied candidates (same station family), prefer the higher
    # bitrate, then the shorter name — fixes 32k variants winning on string
    # similarity over their 128k/320k siblings.
    best_confidence = next(c for s, _, c in scored if s == best_score)
    # Quality tiebreak only within the same confidence tier, so a weak
    # candidate can never outrank a strong match inside the band.
    near = [
        t
        for t in scored
        if t[2] == best_confidence and t[0] >= best_score - QUALITY_TIE_BAND
    ]
    near.sort(key=lambda t: (-(t[1].get("bitrate") or 0), len(t[1].get("name") or ""), -t[0]))
    score, cand, confidence = near[0]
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
    # URL identity first: the seed's own stream URL against the upstream
    # registry is exact, with no name-scoring ambiguity. The URL must be
    # percent-encoded as a single path segment.
    for url in nomination["urls"]:
        try:
            hits = client.get_json(f"/json/stations/byurl/{quote(url, safe='')}")
        except ConnectionError:
            break  # mirrors down for byurl; fall back to name search
        except HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                continue  # this URL is not registered; try the next one
            break
        if pause:
            time.sleep(pause)
        if isinstance(hits, list) and hits:
            best = max(hits, key=lambda h: h.get("bitrate") or 0)
            return {
                "confidence": "exact",
                "score": 1.0,
                "alternatives": len(hits) - 1,
                "station": best,
            }

    candidates: list[dict[str, Any]] = []
    for query in search_queries(nomination["name"]):
        # Wide window: clickcount ordering shifts daily, and a narrow
        # top-N can miss high-bitrate siblings the quality tiebreak needs.
        candidates = client.get_json(
            "/json/stations/search",
            {"name": query, "limit": 50, "order": "clickcount", "reverse": "true"},
        )
        if pause:
            time.sleep(pause)
        if candidates:
            break
    if not isinstance(candidates, list) or not candidates:
        return None
    return score_match(nomination, candidates)
