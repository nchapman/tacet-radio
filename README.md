# Tacet Radio

A curated catalog of music radio from around the world. Find a station by what it plays, or start with a collection like **Slow Mornings**, **College Radio**, or **Sounds of Brazil**.

[Download the complete catalog](https://github.com/nchapman/tacet-radio/releases/latest/download/tacet-radio.v1.zip) · [Browse releases](https://github.com/nchapman/tacet-radio/releases)

[Version 0.5.0](https://github.com/nchapman/tacet-radio/releases/tag/v0.5.0) includes **4,063 stations in 110 countries**, 4,893 playback-checked streams, and 22 collections. The catalog points to broadcasters’ streams; it doesn't contain or host the audio.

## Try a collection

The ZIP contains the station catalog, ordered collections, and artwork from the same release. No Python setup or API keys are needed. With `curl`, `unzip`, and `jq`, run this in an empty directory to see the first three stations in Slow Mornings and their primary stream URLs:

```sh
curl -fL https://github.com/nchapman/tacet-radio/releases/latest/download/tacet-radio.v1.zip -o radio.zip
unzip -q radio.zip
jq -r --slurpfile catalog catalog.json '
  INDEX($catalog[0].stations[]; .id) as $stations
  | .collections[] | select(.id == "slow-mornings")
  | .station_ids[:3][] | $stations[.]
  | [.name, .streams[0].url] | @tsv
' collections.json
```

Open a URL in a player that supports internet radio. If a stream is unavailable or the player doesn't support its format, try another entry in the station's `streams` list.

## How stations earn a place

[Radio Browser](https://www.radio-browser.info/) supplies candidates. The editorial question is **what would bring a listener back?** A distinctive repertoire matters as much as a recognizable programming voice. A continuous dub stream can earn a place alongside a freeform college station or a broadcaster with a deep concert archive. The same standard applies across languages, eras, and musical traditions. There's no target size, minimum bitrate, or logo requirement.

- **Identify the feed.** Combine alternate ways to hear the same programming while keeping distinct regional and specialist feeds separate. FIP Jazz, for example, has one card with multiple streams. A shared name alone isn't enough to merge stations.
- **Check the description.** Model-assisted selection and writing use cached sources about the specific feed. A separate verification pass checks the claims. Evidence about a sibling channel or a single episode doesn't establish the whole station's sound.
- **Build collections for listening.** Each [collection brief](editorial/collections.toml) describes a listening experience. The pipeline checks playback and reselects from qualifying stations when a stream goes down. Collections need at least six stations; they aren't padded to meet a quota. Featuring and network assignments remain human decisions.

## Use the release in a player

Prefer the ZIP when you need artwork or a consistent snapshot. For metadata alone, the two JSON files are also published separately:

| Asset | How to use it |
| --- | --- |
| [catalog.json](https://github.com/nchapman/tacet-radio/releases/latest/download/catalog.json) · schema 4 | Index `stations` by `id`, not by name. Each card includes a description, ordered `genres`, and one or more `streams` in playback preference order. `urls` mirrors that order. |
| [collections.json](https://github.com/nchapman/tacet-radio/releases/latest/download/collections.json) · schema 1 | Preserve the order of `collections` and each collection's `station_ids`. Resolve those IDs against the matching catalog. |
| `artwork/` · ZIP only | Resolve each station's `artwork` path relative to the bundle root. Use a fallback when it's `null`. |

A stream's `checked_at` records when it was tested, not a guarantee of availability. Use its `format` and optional codec and bitrate metadata to choose a compatible stream. Keep playback fallbacks even if the first URL works today.

For Radio Browser attribution, `radiobrowser` is a list of upstream records. Use the selected stream's `stationuuids` for exact URL matches. Don't report a play against an arbitrary station-level record when the stream has no match.

## Work on the pipeline

Use Python 3.11+ and [uv](https://docs.astral.sh/uv/) to run the tests from a checkout:

```sh
uv run --locked pytest -q
```

Building a new edition also requires FFmpeg's `ffprobe` and local production data. A checkout doesn't include the registry, evidence caches, or editorial evaluations. To use the catalog, download a release instead of rebuilding it.

- [Catalog production](MIGRATION.md) — discovery, evidence, editorial review, and [local release staging](MIGRATION.md#stage-a-local-release-candidate).
- [Collection design](COLLECTIONS.md) — how briefs, scoring, and sequencing work.
- [Playback automation](AUTOMATION.md) — refresh a frozen edition without buying new searches or model evaluations. Staging does not publish a release.

Station artwork and broadcasts belong to their respective rights holders. Inclusion in the catalog doesn't grant permission to redistribute them.
