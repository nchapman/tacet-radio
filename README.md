# Tacet Radio — catalog pipeline

Builds a curated internet-radio catalog for an audiophile music server:
the cream of the crop, for people who care about music and sound.

The catalog is **seed-first**: human-curated station lists are the source
of taste. [radio-browser.info](https://www.radio-browser.info/) is the
enrichment layer — each station resolves to its upstream `stationuuid`
for live metadata, health checks, and player click reporting. Stations
that don't resolve upstream stay in the catalog as seed-only entries and
play straight from their seed URLs.

Every stream URL is **probed at generation time** with a bounded GET and
classified (HLS / playlist wrapper / direct audio). URLs that fail to
probe are dropped; stations with no surviving URL leave the catalog.
Players never have to guess or probe at playback time.

## Pipeline

1. **Download** — shallow-clone each curated source repo (commit recorded).
   Sources live in `config.toml` (`[[seed_sources]]`), attributed with license.
2. **Parse** — m3u playlists: `#EXTINF` titles, `# Homepage:` comments,
   `# Group:` / `#EXTGENRE:` genres; `DEMOTED/` entries flagged, not dropped.
3. **Merge** — the same station across sources is matched by normalized name
   or shared stream URL; sources, URLs, and metadata are unioned with provenance.
4. **Resolve** — each nomination is matched against radio-browser: the seed's
   own stream URL first (exact identity), then a hybrid name matcher. Weak
   matches are kept for review, never attached — a wrong identity means wrong
   clicks. Near-tied same-family candidates prefer higher bitrate.
5. **Artwork** — homepage `og:image` / `twitter:image` / apple-touch-icon
   extraction is preferred; the upstream favicon is the fallback.
6. **Probe** — check each stream URL with a bounded GET (5s connect,
   8s read, 64 KiB cap, one retry). Open-ended audio normally needs only
   32 KiB; slower streams can use a partial sample at the deadline. Format is sniffed from the body
   first (`#EXTM3U`/`#EXT-X-` → HLS, `[playlist]` → wrapper, audio magic
   bytes or `audio/*` header → direct), then the header. Failures are
   dropped, not guessed. `--no-probe` ships unverified URLs.

Outputs:

- **`data/catalog.json` — the integration artifact.** Flat, stable schema;
  everything a player needs (see below). Published as a GitHub release asset.
- `data/seeds.json` — the working file: full provenance, match scores, weak
  candidates, and resolve metadata for review and debugging.

## Integration artifact (`catalog.json`)

```jsonc
{
  "schema_version": 3,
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
      "urls": ["https://…/stream"],    // probe-verified; first is primary
      "streams": [                     // per-URL probe results (schema v3)
        {
          "url": "https://…/stream",
          "format": "audio",           // audio | hls | playlist | unknown
          "content_type": "audio/mpeg",
          // Optional audio-quality facts, present only when detected:
          "codec": "mp3",              // mp3 | aac | opus | vorbis | flac
          "profile": "AAC-LC",         // AAC profile when parsed
          "bitrate": 128,              // kbps
          "bitrate_source": "icy-br",  // icy-br | measured
          "sample_rate": 44100,        // Hz
          "channels": 2,
          "renditions": [              // HLS masters only: advertised variants
            {
              "bandwidth_kbps": 320,   // delivery bandwidth, not audio bitrate
              "codecs": "mp4a.40.2",
              "bitrate": 256,          // measured audio bitrate, when probed
              "bitrate_source": "measured",
              "url": "https://…/hi.m3u8"
            }
          ]
        }
      ],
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

Fetch the latest release:

```sh
curl -sL https://github.com/nchapman/tacet-radio/releases/latest/download/catalog.json
```

The generator runs `ffprobe` offline on a bounded direct-stream sample
or up to two complete HLS segments (2 MB each). It reads codec, profile,
sample rate, and channel count from the audio track when available.
A failed metadata scan doesn't remove an otherwise responsive stream.
`.pls` wrappers are resolved one level deep and their playable targets
are appended to `streams`.

`bitrate` is in kbps. Its `bitrate_source` distinguishes:

- `icy-br`: the direct stream's server-advertised rate, used when available.
- `measured`: total audio packet bits divided by total audio packet duration
  as reported by FFprobe, rounded to the nearest kbps. This sample estimate
  can vary with the program and may include codec framing such as ADTS headers.
  Direct samples omit the last packet because it may be incomplete.

HLS `renditions[].bandwidth_kbps` is advertised delivery bandwidth, never
a substitute for audio bitrate. Ambiguous tracks, encrypted segments,
byte ranges, and playlists requiring initialization segments are left
unmeasured.

Demoted entries and an explicit exclusion list (`[catalog] exclude` in
`config.toml`) are omitted. Seasonal and novelty stations are kept —
listener choice, not editorial filtering. Players report plays via
`/json/url/{stationuuid}` when `radiobrowser` is present.

## Usage

Install FFmpeg (which supplies `ffprobe`) and put `ffprobe` on the catalog
generator's `PATH` for audio metadata and bitrate measurements. Without it,
URL checks, playlist parsing, and server-advertised rates still work.
Players don't need FFmpeg to read the catalog.

```sh
uv sync
uv run tacet-radio                # full run: download, merge, resolve
uv run tacet-radio --no-resolve   # parse/merge only, offline
uv run tacet-radio --limit 20     # quick dev run
uv run pytest
```

## Credit

Every station name, stream URL, homepage, and genre traces back to one of
two human-curated lists; the commit each release was built from is recorded
in `catalog.json` (`sources[]`):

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

We ingest facts (station names, stream URLs) and community metadata; check
each source's license before redistributing its creative content.
