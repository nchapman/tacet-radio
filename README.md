# Tacet Radio — catalog pipeline

Builds a clean, curated internet-radio catalog from the community-maintained
[radio-browser.info](https://www.radio-browser.info/) database. The catalog is
the starting point for an LLM curator; the cleaner this list, the less it has
to fix.

## Pipeline (current)

1. **Fetch** — the API has no minimum-click filter, but it orders by
   `clickcount`: we pull the top stations in one request and require the tail
   to fall below the popularity gate (proof nothing popular was missed). A
   full-table pull with a `/json/stats` completeness check is the fallback
   when the votes path is enabled. Mirror discovery + failover, and
   `hidebroken=true` (upstream health checks are trusted; we do not probe
   streams ourselves).
2. **Filter** — recent successful upstream check, usable stream URL, non-empty
   name, and some popularity. The gate is `clickcount` (a rolling window of
   reported plays); upstream votes are heavily farmed and disabled by default.
   Thresholds live in `config.toml`. Unknown bitrate (`0`) is kept and
   represented as unknown.
3. **Dedupe** — merge entries sharing a normalized stream URL (http/https,
   default ports, trailing slashes). The winner keeps its own upstream values;
   losing `stationuuid`s are preserved as `alias_stationuuids` and tags are
   unioned. Same-brand stations with different streams stay separate.

Outputs (under `data/`, gitignored):

- `raw_stations.json` — verbatim upstream snapshot (provenance / replay)
- `stations.json` — the clean catalog: normalized records, run stats, and each
  station's `stationuuid` + aliases for live lookup and click reporting

## Usage

```sh
uv sync
uv run tacet-radio            # full run
uv run tacet-radio --limit 500  # quick dev run
uv run pytest
```

## Etiquette

This project follows the radio-browser API rules: DNS mirror discovery with
failover, a real User-Agent, and polite pagination. Player apps (not this
pipeline) must report plays via `/json/url/{stationuuid}` at play time.

## Planned

- LLM curation pass over the clean list (genres, descriptions, quality notes)
- Editorial overlays as code (YAML in this repo)
- Publish the catalog as a GitHub release artifact (`releases/latest`)
