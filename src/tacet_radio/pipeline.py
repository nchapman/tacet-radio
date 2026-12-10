"""Fetch -> filter -> dedupe -> publish (local files for now).

Outputs two artifacts under the output directory:
  raw_stations.json  verbatim upstream snapshot (provenance, replay)
  stations.json      the clean catalog: normalized records + stats + aliases
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config
from .dedupe import dedupe
from .filters import _int, rejection_reason
from .radiobrowser import MAX_LIMIT, RadioBrowserClient

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
# First top-clicks pull size; doubled until the tail falls below the gate.
POPULAR_PULL_START = 5000

# Upstream fields we ship in the catalog; everything else stays in the raw snapshot.
_CATALOG_FIELDS = (
    "stationuuid",
    "changeuuid",
    "name",
    "url",
    "url_resolved",
    "homepage",
    "favicon",
    "country",
    "countrycode",
    "state",
    "language",
    "codec",
    "bitrate",
    "hls",
    "votes",
    "clickcount",
    "clicktrend",
    "lastcheckok",
    "lastchecktime",
    "lastcheckoktime",
    "ssl_error",
    # Broadcast-origin coords when upstream has them (~27% coverage, ~99%
    # within their country; null/absent = unknown).
    "geo_lat",
    "geo_long",
)


def _split_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return value
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def catalog_record(station: dict[str, Any]) -> dict[str, Any]:
    """Normalized, type-clean view of a kept station for the catalog."""
    record: dict[str, Any] = {}
    for key in _CATALOG_FIELDS:
        record[key] = station.get(key)
    record["name"] = (record["name"] or "").strip()
    record["tags"] = station.get("tags") or []
    record["languagecodes"] = _split_list(station.get("languagecodes"))
    record["hls"] = bool(station.get("hls"))
    try:
        record["bitrate"] = int(station.get("bitrate") or 0)  # 0 = unknown, not bad
    except (TypeError, ValueError):
        record["bitrate"] = 0
    record["alias_stationuuids"] = station.get("alias_stationuuids") or []
    return record


def _require_order_honored(raw: list[dict[str, Any]]) -> None:
    """The API silently ignores unknown order keys; verify it honored ours.

    A wrongly-ordered response would end in low-click rows that pass the
    boundary guard, publishing a truncated catalog. Real data interleaves
    low-click entries among high ones, so the property that matters is the
    tail falling below the head, not strict monotonicity.
    """
    if raw and _int(raw[-1].get("clickcount")) > _int(raw[0].get("clickcount")):
        raise RuntimeError("server ignored order=clickcount; refusing a possibly truncated snapshot")


def _fetch_raw(
    cfg: Config,
    client: RadioBrowserClient,
    max_stations: int | None = None,
) -> list[dict[str, Any]]:
    """Fetch the candidate set as cheaply as the gate allows.

    The API has no minimum-clickcount filter, but it can order by clickcount:
    for a clicks-only gate, pull the top stations and require the tail to fall
    below the gate — proof that everything popular enough was captured. If the
    votes path is enabled (not expressible server-side), fall back to a full
    pull with the /json/stats completeness check.
    """
    f = cfg.filters
    clicks_only = f.min_clickcount > 0 and f.min_votes == 0
    if not clicks_only:
        return client.fetch_stations(max_stations=max_stations)
    if max_stations is not None:
        raw = client.fetch_stations(max_stations=max_stations, order="clickcount", reverse=True)
        _require_order_honored(raw)
        return raw

    limit = POPULAR_PULL_START
    while True:
        raw = client.fetch_stations(max_stations=limit, order="clickcount", reverse=True)
        _require_order_honored(raw)
        if not raw or _int(raw[-1].get("clickcount")) < f.min_clickcount:
            return raw
        if limit >= MAX_LIMIT:
            log.warning("popularity gate spans the whole table; falling back to full pull")
            return client.fetch_stations()
        log.info("tail still above gate at limit %d; widening", limit)
        limit = min(limit * 2, MAX_LIMIT)


def run_pipeline(
    cfg: Config,
    client: RadioBrowserClient,
    max_stations: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    fetched_at = now.isoformat(timespec="seconds")

    log.info("fetching stations from %s", client.current_server)
    raw = _fetch_raw(cfg, client, max_stations=max_stations)
    log.info("fetched %d stations", len(raw))

    rejected: Counter[str] = Counter()
    passing: list[dict[str, Any]] = []
    for station in raw:
        reason = rejection_reason(station, cfg.filters, now=now)
        if reason is None:
            passing.append(station)
        else:
            rejected[reason] += 1

    stations, merged = dedupe(passing)
    stats = {
        "fetched": len(raw),
        "rejected": dict(sorted(rejected.items())),
        "duplicates_merged": merged,
        "stations": len(stations),
    }

    catalog = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": fetched_at,
        "source": {
            "name": "radio-browser.info",
            "server": client.current_server,
            "fetched_at": fetched_at,
        },
        "stats": stats,
        "stations": [catalog_record(s) for s in stations],
    }

    out = Path(cfg.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    _write_json(out / "raw_stations.json", raw)
    _write_json(out / "stations.json", catalog)
    log.info("wrote %s and %s", out / "raw_stations.json", out / "stations.json")
    return catalog


def _write_json(path: Path, payload: Any) -> None:
    # Atomic: a crash mid-write must never leave a corrupt catalog behind.
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)
