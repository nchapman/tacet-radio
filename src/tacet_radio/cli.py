"""Command-line entry point: build the enriched seed catalog.

Downloads human-curated station lists, parses and merges them, and resolves
each against radio-browser so every station keeps its upstream connection.
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import replace
from pathlib import Path

from .catalog import build_catalog
from .config import load_config
from .probe import probe_stations
from .radiobrowser import RadioBrowserClient
from .seeds import build_seeds
from .util import write_json_atomic


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tacet-radio",
        description="Build the Tacet Radio catalog from curated seed lists, enriched via radio-browser.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.toml"),
        help="TOML config file (defaults apply if absent)",
    )
    parser.add_argument("--out", type=Path, default=None, help="override output directory")
    parser.add_argument("--server", default=None, help="pin a single API mirror (debugging)")
    parser.add_argument("--limit", type=int, default=None, help="cap stations processed (dev runs)")
    parser.add_argument(
        "--no-resolve", action="store_true", help="parse and merge only; skip radio-browser lookup"
    )
    parser.add_argument(
        "--no-artwork", action="store_true", help="skip homepage artwork fetching"
    )
    parser.add_argument(
        "--no-probe", action="store_true", help="skip stream probing; ship unverified URLs"
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    cfg = load_config(args.config)
    if args.out is not None:
        cfg = replace(cfg, output_dir=args.out)

    client = None
    if not args.no_resolve:
        client = RadioBrowserClient(
            servers=[args.server] if args.server else None,
            timeout=cfg.timeout,
        )
    catalog = build_seeds(
        cfg, client, resolve=not args.no_resolve, limit=args.limit, fetch_artwork=not args.no_artwork
    )

    if not args.no_probe:
        probe_stats = probe_stations(catalog["stations"])
        catalog["stats"]["probe"] = probe_stats
        catalog["stats"]["stations"] = len(catalog["stations"])
        catalog["stats"]["demoted"] = sum(
            1 for s in catalog["stations"] if s["demoted"]
        )
        # build_seeds wrote the file pre-probe; persist the probed state
        # (stream metadata + dropped_urls provenance) as well.
        write_json_atomic(cfg.output_dir / "seeds.json", catalog)

    integration = build_catalog(catalog, exclude=cfg.exclude)
    write_json_atomic(cfg.output_dir / "catalog.json", integration)

    stats = catalog["stats"]
    print(f"\nnominations: {stats['nominations']} from {len(catalog['sources'])} sources")
    print(f"merged:      {stats['merged_away']} cross-source duplicates")
    print(f"stations:    {stats['stations']} ({stats['demoted']} demoted)")
    if not args.no_resolve:
        r = stats["resolved"]
        print(f"resolved:    exact={r['exact']} strong={r['strong']}")
        print(f"candidates:  {stats['weak_candidates']} weak matches (curator review)")
        print(f"unresolved:  {stats['unresolved']} (kept as seed-only)")
        if stats["resolve_errors"]:
            print(f"errors:      {stats['resolve_errors']} (kept; re-run to retry)")
    print(f"artwork:     {stats['with_artwork']}/{stats['stations']} stations {stats['artwork_sources']}")
    if probe_stats := stats.get("probe"):
        hls = f", {probe_stats['hls_measured']} HLS audio measured" if probe_stats.get("hls_measured") else ""
        print(
            f"probe:       {probe_stats['probed']} urls, "
            f"{probe_stats['probed'] - probe_stats['dropped_urls']} survived, "
            f"{probe_stats['dropped_urls']} dropped {probe_stats['formats']}{hls}"
        )
    print(f"output:      {cfg.output_dir / 'seeds.json'} (working)")
    print(f"             {cfg.output_dir / 'catalog.json'} ({integration['station_count']} stations, integration)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
