"""Pipeline configuration, loaded from TOML with defaults in code."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from .seeds import DEFAULT_SEED_SOURCES, SeedSource


@dataclass(frozen=True)
class Config:
    timeout: float = 120.0
    output_dir: Path = Path("data")
    seed_sources: tuple[SeedSource, ...] = DEFAULT_SEED_SOURCES
    seed_cache: Path = Path(".cache/seeds")
    exclude: tuple[str, ...] = ()  # station names kept out of catalog.json


def load_config(path: Path | None) -> Config:
    if path is None or not path.exists():
        return Config()
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    fetch = data.get("fetch", {})
    out = data.get("output", {})
    seeds = data.get("seeds", {})
    sources = tuple(
        SeedSource(
            name=s["name"],
            repo=s["repo"],
            branch=s.get("branch", "main"),
            license=s.get("license", "unknown"),
            layout=s.get("layout", "per-station"),
        )
        for s in data.get("seed_sources", [])
    ) or DEFAULT_SEED_SOURCES
    return Config(
        timeout=fetch.get("timeout", Config.timeout),
        output_dir=Path(out.get("dir", str(Config.output_dir))),
        seed_sources=sources,
        seed_cache=Path(seeds.get("cache_dir", str(Config.seed_cache))),
        exclude=tuple(data.get("catalog", {}).get("exclude", [])),
    )
