"""Command-line entry point: build the clean station list."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import replace
from pathlib import Path

from .config import load_config
from .pipeline import run_pipeline
from .radiobrowser import RadioBrowserClient


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tacet-radio",
        description="Fetch radio-browser stations and build a clean, deduped catalog.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config.toml"),
        help="TOML config file (defaults apply if absent)",
    )
    parser.add_argument("--out", type=Path, default=None, help="override output directory")
    parser.add_argument("--limit", type=int, default=None, help="cap stations fetched (dev runs)")
    parser.add_argument("--server", default=None, help="pin a single API mirror (debugging)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )

    cfg = load_config(args.config)
    if args.out is not None:
        cfg = replace(cfg, output_dir=args.out)

    client = RadioBrowserClient(
        servers=[args.server] if args.server else None,
        timeout=cfg.timeout,
        page_pause=cfg.page_pause,
    )
    catalog = run_pipeline(cfg, client, max_stations=args.limit)

    stats = catalog["stats"]
    print(f"\nsource:   {catalog['source']['server']}")
    print(f"fetched:  {stats['fetched']}")
    for reason, count in stats["rejected"].items():
        print(f"rejected: {count:>6}  ({reason})")
    print(f"merged:   {stats['duplicates_merged']} duplicate entries")
    print(f"catalog:  {stats['stations']} stations -> {cfg.output_dir / 'stations.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
