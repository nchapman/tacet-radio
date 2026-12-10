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
from .filters import rejection_reason
from .radiobrowser import RadioBrowserClient

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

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


def run_pipeline(
    cfg: Config,
    client: RadioBrowserClient,
    max_stations: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    fetched_at = now.isoformat(timespec="seconds")

    log.info("fetching stations from %s", client.current_server)
    raw = list(client.iter_stations(page_size=cfg.page_size, max_stations=max_stations))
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
