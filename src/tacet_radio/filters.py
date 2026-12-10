"""Quality gates for raw radio-browser stations.

We trust the upstream health check (lastcheckok) rather than probing streams
ourselves, but we still require a recent successful check, a usable stream URL,
and some evidence of popularity. Bitrate/codec are kept as reported — 0 means
"unknown", never "bad".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any


@dataclass(frozen=True)
class FilterConfig:
    # Popularity gate. clickcount (recent reported plays) is the honest signal;
    # upstream votes are heavily farmed, so the votes path is disabled by
    # default (0 = disabled). With both disabled, popularity is not checked.
    min_votes: int = 0
    min_clickcount: int = 25
    # "any": popular by votes OR clicks; "all": require both enabled paths.
    popularity_match: str = "any"
    # Reject stations whose last successful check is older than this.
    # Upstream's check cycle runs ~7-10 days, so 14 covers a full cycle
    # plus buffer. 0 disables the age check.
    max_check_age_days: int = 14

    def __post_init__(self) -> None:
        if self.popularity_match not in ("any", "all"):
            raise ValueError("popularity_match must be 'any' or 'all'")


def parse_timestamp(value: str | None) -> datetime | None:
    """Parse radio-browser's 'YYYY-MM-DD HH:MM:SS' UTC timestamps."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def rejection_reason(
    station: dict[str, Any],
    cfg: FilterConfig,
    now: datetime | None = None,
) -> str | None:
    """Return why a station is rejected, or None if it passes."""
    if _int(station.get("lastcheckok")) != 1:
        return "broken"

    url = (station.get("url_resolved") or "").strip()
    if not url.startswith(("http://", "https://")):
        return "bad_url"

    if not (station.get("name") or "").strip():
        return "no_name"

    if cfg.max_check_age_days > 0:
        now = now or datetime.now(timezone.utc)
        checked = parse_timestamp(station.get("lastcheckoktime")) or parse_timestamp(
            station.get("lastchecktime")
        )
        if checked is None or now - checked > timedelta(days=cfg.max_check_age_days):
            return "stale_check"

    votes = _int(station.get("votes"))
    clicks = _int(station.get("clickcount"))
    checks = []
    if cfg.min_votes > 0:
        checks.append(votes >= cfg.min_votes)
    if cfg.min_clickcount > 0:
        checks.append(clicks >= cfg.min_clickcount)
    if checks:
        popular = any(checks) if cfg.popularity_match == "any" else all(checks)
        if not popular:
            return "unpopular"

    return None
