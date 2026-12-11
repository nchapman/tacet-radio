# Tacet Radio — catalog pipeline

Builds a curated internet-radio catalog for an audiophile music server:
the cream of the crop, for people who care about music and sound.

## Why seeds, not popularity

We started with a popularity-gated pull from
[radio-browser.info](https://www.radio-browser.info/) and proved it selects
for the wrong audience: `clickcount` only measures plays reported by
radio-browser apps in a rolling 24h window, and `votes` are industrially
farmed. Connoisseur stations (Naim, KCRW, KFJC, Nightwave Plaza…) sit far
below any popularity gate while generic format stations sail through.

So the pipeline is **seed-first**: human-curated lists are the source of
taste; radio-browser is the **enrichment/connection layer** — every station
resolves to its upstream `stationuuid` so we keep live metadata, health
checks, and player click reporting. Discovery by taste, not by plays.

## Pipeline

1. **Download** — shallow-clone each curated source repo (commit recorded).
   Sources live in `config.toml` (`[[seed_sources]]`), attributed with license.
2. **Parse** — m3u playlists: `#EXTINF` titles, `# Homepage:` comments,
   `# Group:` / `#EXTGENRE:` genres; per-station and by-genre layouts;
   `DEMOTED/` entries flagged, not dropped.
3. **Merge** — same station across sources via normalized name or shared
   stream URL; sources, URLs, and metadata unioned with provenance.
4. **Resolve** — match each nomination against radio-browser: the seed's
   own stream URL via `byurl` first (exact identity), then a hybrid name
   matcher (token coverage + sequence similarity, accent-folded). Exact/strong
   matches attach the upstream record; weak matches are kept as
   `upstream_candidate` for review, never attached (a wrong identity means
   wrong clicks and live lookup). Near-tied same-family candidates prefer
   higher bitrate. Transient API errors are retried with backoff; a failed
   lookup never kills the run — the nomination is kept with `resolve_error`
   for the next pass. Unresolved nominations stay as seed-only entries.
5. **Artwork** — each station gets an `artwork` field with provenance.
   Homepage `og:image` / `twitter:image` / apple-touch-icon extraction is
   preferred (proper logos/hero images); the upstream favicon is the
   fallback. Homepages are fetched in a small thread pool (one request per
   host), bounded to the first 256 KB of HTML. `--no-artwork` skips the pass.

Outputs:

- **`data/catalog.json` — the integration artifact.** Flat, stable schema;
  everything a player needs. See below.
- `data/seeds.json` — the working file: full provenance, match scores, weak
  candidates, and resolve metadata for review and debugging.

## Integration artifact (`catalog.json`)

```jsonc
{
  "schema_version": 1,
  "generated_at": "2026-01-01T00:00:00+00:00",
  "sources": [ { "name": "…", "repo": "…", "license": "…", "commit": "…" } ],
  "station_count": 515,
  "stations": [
    {
      "id": "kcrw",                    // stable slug, unique within a release
      "name": "KCRW",
      "genre": "Eclectic",             // from seed curation; may be null
      "homepage": "https://…",         // may be null
      "artwork": "https://…/logo.png", // may be null
      "urls": ["https://…/stream"],    // playable; first is primary
      "radiobrowser": {                // null when seed-only (still playable)
        "stationuuid": "…",            // for live lookup + click reporting
        "codec": "AAC", "bitrate": 256,
        "country": "United States", "language": "english",
        "lastcheckok": true,           // upstream health (~7-day cycle)
        "lastchecktime": "2026-01-01T00:00:00Z"
      }
    }
  ]
}
```

Demoted entries and an explicit exclusion list (`[catalog] exclude` in
`config.toml`) are omitted. Seasonal and novelty stations are kept —
listener choice, not editorial filtering. Players report plays via
`/json/url/{stationuuid}` when `radiobrowser` is present.

## Usage

```sh
uv sync
uv run tacet-radio                # full run: download, merge, resolve
uv run tacet-radio --no-resolve   # parse/merge only, offline
uv run tacet-radio --limit 20     # quick dev run
uv run pytest
```

## Credit

This catalog exists because of two human-curated lists. Every station
name, stream URL, homepage, and genre in it traces back to one of them;
the specific commit each release was built from is recorded in
`catalog.json` (`sources[]`) and `seeds.json`:

- [mikepierce/internet-radio-streams](https://github.com/mikepierce/internet-radio-streams)
  — unlicensed; facts (names, URLs) ingested with attribution
- [deroverda/recommended-radio-streams](https://github.com/deroverda/recommended-radio-streams)
  — CC0-1.0

Upstream station identity, health, and metadata come from
[radio-browser.info](https://www.radio-browser.info/).

## Etiquette & licensing

This project follows the radio-browser API rules: DNS mirror discovery with
failover, a real User-Agent, and polite request rates. Player apps (not this
pipeline) must report plays via `/json/url/{stationuuid}` at play time.

Seed sources are attributed in `seeds.json` with repo, commit, and license.
We ingest facts (station names, stream URLs) and community metadata; check
each source's license before redistributing its creative content.

## Planned

- Publish `catalog.json` as a GitHub release artifact (`releases/latest`)
- Optional LLM cleanup pass over `seeds.json` (genre gaps, weak-match
  adjudication) — only if the shipped catalog warrants it
