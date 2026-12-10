"""Pipeline configuration, loaded from TOML with defaults in code."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .filters import FilterConfig


@dataclass(frozen=True)
class Config:
    filters: FilterConfig = field(default_factory=FilterConfig)
    page_size: int = 5000
    page_pause: float = 0.5
    timeout: float = 30.0
    output_dir: Path = Path("data")


def load_config(path: Path | None) -> Config:
    if path is None or not path.exists():
        return Config()
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    fetch = data.get("fetch", {})
    filt = data.get("filter", {})
    out = data.get("output", {})
    return Config(
        filters=FilterConfig(
            min_votes=filt.get("min_votes", FilterConfig.min_votes),
            min_clickcount=filt.get("min_clickcount", FilterConfig.min_clickcount),
            popularity_match=filt.get("popularity_match", FilterConfig.popularity_match),
            max_check_age_days=filt.get("max_check_age_days", FilterConfig.max_check_age_days),
        ),
        page_size=fetch.get("page_size", Config.page_size),
        page_pause=fetch.get("page_pause", Config.page_pause),
        timeout=fetch.get("timeout", Config.timeout),
        output_dir=Path(out.get("dir", str(Config.output_dir))),
    )
