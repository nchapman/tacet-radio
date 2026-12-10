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
checks, and player click reporting. The LLM curator (next stage) judges the
seeds and *nominates* further stations from world knowledge, resolved the
same way. Discovery by taste, not by plays.

## Pipeline

1. **Download** — shallow-clone each curated source repo (commit recorded).
   Sources live in `config.toml` (`[[seed_sources]]`), attributed with license.
2. **Parse** — m3u playlists: `#EXTINF` titles, `# Homepage:` comments,
   `# Group:` / `#EXTGENRE:` genres; per-station and by-genre layouts;
   `DEMOTED/` entries flagged, not dropped.
3. **Merge** — same station across sources via normalized name or shared
   stream URL; sources, URLs, and metadata unioned with provenance.
4. **Resolve** — match each nomination against radio-browser (shared stream
   URL = exact; name similarity = strong). Exact/strong matches attach the
   upstream record; weak matches are kept as `upstream_candidate` for curator
   review, never attached (a wrong identity means wrong clicks and live
   lookup). Transient API errors are retried with backoff; a failed lookup
   never kills the run — the nomination is kept with `resolve_error` for the
   next pass. Unresolved nominations stay as seed-only entries.
5. **Artwork** — each station gets an `artwork` field with provenance.
   Homepage `og:image` / `twitter:image` / apple-touch-icon extraction is
   preferred (proper logos/hero images); the upstream favicon is the
   fallback. Homepages are fetched in a small thread pool (one request per
   host), bounded to the first 256 KB of HTML. `--no-artwork` skips the pass.

Output: `data/seeds.json` — nominations + genres + homepages + stream URLs +
upstream matches + artwork + per-source provenance. This is the LLM curator's
input.

## Usage

```sh
uv sync
uv run tacet-radio                # full run: download, merge, resolve
uv run tacet-radio --no-resolve   # parse/merge only, offline
uv run tacet-radio --limit 20     # quick dev run
uv run pytest
```

## Etiquette & licensing

This project follows the radio-browser API rules: DNS mirror discovery with
failover, a real User-Agent, and polite request rates. Player apps (not this
pipeline) must report plays via `/json/url/{stationuuid}` at play time.

Seed sources are attributed in `seeds.json` with repo, commit, and license.
We ingest facts (station names, stream URLs) and community metadata; check
each source's license before redistributing its creative content.

## Planned

- LLM curator over `seeds.json` (OpenRouter): genre normalization, brand
  families, tiering, descriptions, and nominations that feed back into the
  seed pool
- Editorial overlays as code (YAML in this repo), human overrides win
- Publish the catalog as a GitHub release artifact (`releases/latest`)
