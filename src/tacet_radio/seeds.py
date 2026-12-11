"""Seed track: ingest human-curated station lists and enrich them.

Downloads curated source repos (shallow clones), parses their m3u playlists
(titles, homepages, genres), merges nominations across sources, and resolves
each against radio-browser so the catalog keeps its connection to the
original upstream entries. The LLM curator consumes the resulting JSON.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .urls import normalize_url

log = logging.getLogger(__name__)

_EXTINF = re.compile(r"^#EXTINF:\s*-?\d+\s*(?:\s[^,]*)?,(.*)$")


@dataclass(frozen=True)
class SeedSource:
    name: str
    repo: str
    branch: str = "main"
    license: str = "unknown"
    # "per-station": one m3u per station at repo root (mikepierce layout)
    # "by-genre": genre playlists under playlists/ (deroverda layout)
    layout: str = "per-station"


DEFAULT_SEED_SOURCES = (
    SeedSource(
        name="mikepierce/internet-radio-streams",
        repo="https://github.com/mikepierce/internet-radio-streams",
        branch="main",
        license="unlicensed (facts only: names and stream URLs; attributed)",
        layout="per-station",
    ),
    SeedSource(
        name="deroverda/recommended-radio-streams",
        repo="https://github.com/deroverda/recommended-radio-streams",
        branch="main",
        license="CC0-1.0",
        layout="by-genre",
    ),
)


def download_source(source: SeedSource, cache_dir: Path) -> tuple[Path, str]:
    """Shallow-clone a source repo fresh; return (path, commit hash)."""
    dest = cache_dir / source.name.replace("/", "__")
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "clone", "--depth", "1", "--branch", source.branch, source.repo, str(dest)],
        check=True,
        capture_output=True,
        text=True,
    )
    commit = subprocess.run(
        ["git", "-C", str(dest), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return dest, commit


@dataclass
class M3UEntry:
    title: str
    urls: list[str] = field(default_factory=list)
    homepage: str | None = None
    genre: str | None = None


def _clean_url(url: str) -> str:
    # Community playlists carry junk like trailing commas/semicolons.
    return url.strip().rstrip(",;")


def parse_m3u(text: str, default_genre: str | None = None) -> list[M3UEntry]:
    """Parse extended m3u: EXTINF titles, Homepage/Group comments, EXTGENRE.

    Handles BOMs, CRLF, blank lines, and multiple entries per file. A
    `# Homepage:` comment attaches to the next entry; `# Group:` and
    `#EXTGENRE:` set the genre for following entries.
    """
    entries: list[M3UEntry] = []
    current: M3UEntry | None = None
    pending_homepage: str | None = None
    genre = default_genre

    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        lower = line.lower()
        if lower.startswith("# homepage:"):
            pending_homepage = line.split(":", 1)[1].strip()
            continue
        if lower.startswith("# group:"):
            genre = line.split(":", 1)[1].strip()
            continue
        if lower.startswith("#extgenre:"):
            genre = line.split(":", 1)[1].strip()
            continue
        match = _EXTINF.match(line)
        if match:
            current = M3UEntry(
                title=match.group(1).strip(),
                homepage=pending_homepage,
                genre=genre,
            )
            pending_homepage = None
            entries.append(current)
            continue
        if line.startswith("#"):
            continue
        url = _clean_url(line)
        if url.startswith(("http://", "https://")) and current is not None:
            current.urls.append(url)

    return [e for e in entries if e.urls]


def _genre_from_filename(path: Path) -> str:
    return path.stem.replace("-", " ").strip().title()


def collect_nominations(source: SeedSource, repo_dir: Path) -> list[dict[str, Any]]:
    """Turn a source repo's m3u files into nomination records."""
    nominations: list[dict[str, Any]] = []

    def add(entry: M3UEntry, file: Path, demoted: bool, fallback_name: str) -> None:
        nominations.append(
            {
                "name": entry.title or fallback_name,
                "homepage": entry.homepage,
                "genre": entry.genre,
                "urls": entry.urls,
                "demoted": demoted,
                "sources": [{"source": source.name, "file": str(file.relative_to(repo_dir))}],
            }
        )

    if source.layout == "per-station":
        files = sorted(repo_dir.glob("*.m3u")) + sorted((repo_dir / "DEMOTED").glob("*.m3u"))
        for file in files:
            demoted = file.parent.name == "DEMOTED"
            fallback = file.stem.replace("-", " ")
            for entry in parse_m3u(file.read_text(encoding="utf-8-sig")):
                add(entry, file, demoted, fallback)
    elif source.layout == "by-genre":
        for file in sorted((repo_dir / "playlists").glob("*.m3u")):
            if file.stem == "all-stations":
                continue  # duplicate of the genre files
            genre = _genre_from_filename(file)
            for entry in parse_m3u(file.read_text(encoding="utf-8-sig"), default_genre=genre):
                add(entry, file, False, genre)
    else:
        raise ValueError(f"unknown seed layout: {source.layout}")
    return nominations


def _name_key(name: str) -> str:
    key = unicodedata.normalize("NFKD", name.casefold())
    key = "".join(c for c in key if not unicodedata.combining(c))
    key = key.replace("_", " ")
    key = key.replace(" - ", " ").replace("–", " ").replace("—", " ")
    key = re.sub(r"[^\w\s]", " ", key)
    return " ".join(key.split())


def _url_keys(urls: list[str]) -> set[str]:
    return {k for u in urls if (k := normalize_url(u)) is not None}


def merge_nominations(nominations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge the same station nominated by multiple sources.

    Conservative: exact normalized-name match or a shared normalized stream
    URL. Near-duplicates with different names/hosts are left for the curator.
    """
    groups: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}
    by_url: dict[str, dict[str, Any]] = {}

    for nom in nominations:
        name_key = _name_key(nom["name"])
        url_keys = _url_keys(nom["urls"])
        group = by_name.get(name_key)
        if group is None:
            for key in url_keys:
                if key in by_url:
                    group = by_url[key]
                    break
        if group is None:
            group = {
                "name": nom["name"],
                "homepage": nom["homepage"],
                "genre": nom["genre"],
                "urls": [],
                "demoted": True,
                "sources": [],
                "_name_keys": set(),
                "_url_keys": set(),
            }
            groups.append(group)
        group["homepage"] = group["homepage"] or nom["homepage"]
        group["genre"] = group["genre"] or nom["genre"]
        group["demoted"] = group["demoted"] and nom["demoted"]
        group["sources"].extend(nom["sources"])
        for url in nom["urls"]:
            if url not in group["urls"]:
                group["urls"].append(url)
        group["_name_keys"].add(name_key)
        group["_url_keys"].update(url_keys)
        for key in group["_name_keys"]:
            by_name[key] = group
        for key in group["_url_keys"]:
            by_url[key] = group

    for group in groups:
        del group["_name_keys"]
        del group["_url_keys"]
    return groups


def homepage_host(homepage: str | None) -> str | None:
    if not homepage:
        return None
    try:
        host = urlsplit(homepage).hostname
    except ValueError:
        return None
    if not host:
        return None
    return host.lower().removeprefix("www.")


def _artwork(station: dict[str, Any]) -> dict[str, str] | None:
    """Best available artwork with provenance.

    Currently the upstream favicon; homepage og:image extraction is the
    planned upgrade for stations whose favicon is missing or tiny.
    """
    upstream = station.get("upstream") or {}
    favicon = ((upstream.get("station") or {}).get("favicon") or "").strip()
    if favicon:
        return {"url": favicon, "source": "upstream-favicon"}
    return None


def _enrich_artwork(stations: list[dict[str, Any]]) -> None:
    """Prefer homepage og:image over the upstream favicon.

    Each homepage is a different host, so a small thread pool is polite
    (one request per host) and much faster than sequential fetching.
    """
    from concurrent.futures import ThreadPoolExecutor

    from .artwork import fetch_homepage_image

    targets = [s for s in stations if s.get("homepage")]

    def work(station: dict[str, Any]) -> None:
        result = fetch_homepage_image(station["homepage"])
        if result:
            url, source = result
            station["artwork"] = {"url": url, "source": source}

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(work, targets))
    log.info(
        "artwork: %d/%d stations (%d homepages checked)",
        sum(1 for s in stations if s["artwork"]),
        len(stations),
        len(targets),
    )


def build_seeds(
    cfg: Any,
    client: Any = None,
    resolve: bool = True,
    limit: int | None = None,
    now: Any = None,
    fetch_artwork: bool = True,
) -> dict[str, Any]:
    """Download seed sources, parse, merge, resolve upstream, write seeds.json."""
    from datetime import datetime, timezone

    from .resolve import resolve_nomination
    from .util import write_json_atomic

    now = now or datetime.now(timezone.utc)
    generated_at = now.isoformat(timespec="seconds")
    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive")

    all_nominations: list[dict[str, Any]] = []
    sources_meta: list[dict[str, Any]] = []
    for source in cfg.seed_sources:
        log.info("downloading %s", source.repo)
        repo_dir, commit = download_source(source, Path(cfg.seed_cache))
        nominations = collect_nominations(source, repo_dir)
        log.info("%s: %d nominations (commit %s)", source.name, len(nominations), commit[:8])
        all_nominations.extend(nominations)
        sources_meta.append(
            {
                "name": source.name,
                "repo": source.repo,
                "branch": source.branch,
                "license": source.license,
                "commit": commit,
                "retrieved_at": generated_at,
                "nominations": len(nominations),
            }
        )

    stations = merge_nominations(all_nominations)
    merged_away = len(all_nominations) - len(stations)
    stations.sort(key=lambda s: ((s["genre"] or "").casefold(), s["name"].casefold()))
    if limit is not None:
        stations = stations[:limit]

    resolved_counts: dict[str, int] = {"exact": 0, "strong": 0}
    weak_candidates = 0
    unresolved = 0
    resolve_errors = 0
    if resolve and client is not None:
        for i, station in enumerate(stations, 1):
            try:
                match = resolve_nomination(client, station)
            except ConnectionError as exc:
                # One bad lookup must not kill the run; keep the nomination.
                log.warning("resolve failed for %r: %s", station["name"], exc)
                station["upstream"] = None
                station["resolve_error"] = str(exc)
                resolve_errors += 1
                continue
            if match is None:
                station["upstream"] = None
                unresolved += 1
            elif match["confidence"] == "weak":
                # A fuzzy match can attach the wrong identity (wrong UUID,
                # wrong clicks, wrong live lookup). Keep it as a candidate
                # for curator review instead of attaching it.
                station["upstream"] = None
                station["upstream_candidate"] = match
                weak_candidates += 1
            else:
                station["upstream"] = match
                resolved_counts[match["confidence"]] += 1
            if i % 25 == 0:
                log.info("resolved %d/%d", i, len(stations))
    else:
        for station in stations:
            station["upstream"] = None
        unresolved = len(stations)

    for station in stations:
        station["artwork"] = _artwork(station)
    if resolve and client is not None and fetch_artwork:
        _enrich_artwork(stations)

    catalog = {
        "schema_version": 1,
        "generated_at": generated_at,
        "sources": sources_meta,
        "stats": {
            "nominations": len(all_nominations),
            "merged_away": merged_away,
            "stations": len(stations),
            "resolved": resolved_counts,
            "weak_candidates": weak_candidates,
            "unresolved": unresolved,
            "resolve_errors": resolve_errors,
            "with_artwork": sum(1 for s in stations if s["artwork"]),
            "artwork_sources": dict(
                sorted(Counter(s["artwork"]["source"] for s in stations if s["artwork"]).items())
            ),
            "demoted": sum(1 for s in stations if s["demoted"]),
        },
        "stations": stations,
    }
    out = Path(cfg.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_json_atomic(out / "seeds.json", catalog)
    log.info("wrote %s", out / "seeds.json")
    return catalog
