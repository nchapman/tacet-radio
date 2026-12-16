# Tacet Radio

Tacet Radio is a curated guide to music radio around the world. Discover stations by what they play, from freeform college radio to round-the-clock dub, or choose a collection to suit your mood.

Each station comes with a short description of what you’ll hear. Tacet checks the streams before publication, and your player connects directly to the broadcaster.

[Download the complete catalog](https://github.com/nchapman/tacet-radio/releases/latest/download/tacet-radio.v1.zip) · [Browse releases](https://github.com/nchapman/tacet-radio/releases)

## Try a collection

The ZIP contains the station catalog, ordered collections, and artwork from the same release. No Python setup or API keys are needed. With `curl`, `unzip`, and `jq`, run this in an empty directory to see the first collection’s name and three stations with their primary stream URLs:

```sh
curl -fL https://github.com/nchapman/tacet-radio/releases/latest/download/tacet-radio.v1.zip -o radio.zip
unzip -q radio.zip
jq -r --slurpfile catalog catalog.json '
  INDEX($catalog[0].stations[]; .id) as $stations
  | .collections[0]
  | .name, (.station_ids[:3][] | $stations[.] | [.name, .streams[0].url] | @tsv)
' collections.json
```

Open a URL in a player that supports internet radio. If a stream is unavailable or the player doesn't support its format, try another entry in the station's `streams` list.

## How stations earn a place

```mermaid
flowchart LR
    A[Radio Browser] --> B[Identify feeds]
    B --> C[Review programming]
    C --> D[Check playback]
    D --> E[Catalog and collections]
```

[Radio Browser](https://www.radio-browser.info/) supplies candidates. The editorial question is **what would bring a listener back?** A distinctive repertoire matters as much as a recognizable programming voice. The same standard applies across languages, eras, and musical traditions. There's no target size, minimum bitrate, or logo requirement.

- **Identify the feed.** Combine alternate ways to hear the same programming while keeping distinct regional and specialist feeds separate. A shared name alone isn't enough to merge stations.
- **Check the description.** Model-assisted selection and writing use cached sources about the specific feed. A separate verification pass checks the claims. Evidence about a sibling channel or a single episode doesn't establish the whole station's sound.
- **Build collections for listening.** Each [collection brief](editorial/collections.toml) describes a listening experience. The pipeline checks playback and reselects from qualifying stations when a stream goes down. Collections need at least six stations; they aren't padded to meet a quota. Featuring and network assignments remain human decisions.

## Use the release in a player

Prefer the ZIP when you need artwork or a consistent snapshot. For metadata alone, the two JSON files are also published separately:

| Asset | How to use it |
| --- | --- |
| [catalog.json](https://github.com/nchapman/tacet-radio/releases/latest/download/catalog.json) | Index `stations` by `id`, not by name. Each card includes a description, ordered `genres`, and one or more `streams` in playback preference order. `urls` mirrors that order. |
| [collections.json](https://github.com/nchapman/tacet-radio/releases/latest/download/collections.json) | Preserve the order of `collections` and each collection's `station_ids`. Resolve those IDs against the matching catalog. |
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
- [Weekly releases](AUTOMATION.md) — reconcile directory changes, check playback and refresh collections every Tuesday. Releases use the UTC date and a revision number, starting at `.0`.

## Licensing

- **Software:** [Apache License 2.0](LICENSE).
- **Original catalog work:** [CC BY 4.0](src/tacet_radio/LICENSE-CATALOG.md) covers Tacet Radio’s editorial writing, collection briefs, and selection and arrangement of stations. You can reuse and adapt this work, including commercially, with credit and an indication of any changes.
- **Third-party material:** See [sources and credits](src/tacet_radio/THIRD_PARTY.md). Neither license grants rights to station artwork, trademarks, or broadcasts.
