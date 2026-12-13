# Radio Browser migration (#4, #5)

Radio Browser supplies candidates. Tacet decides what to publish, what to feature,
and what belongs in a collection. The current seed-first release pipeline stays
unchanged until the replacement can preserve identities and verified playback.

## Reproduce the intake audit

Use a known published v3 `data/catalog.json` as the compatibility baseline (or
pass `--catalog PATH`). The first command downloads community metadata, **not**
streams, artwork, or homepages. The second replays the same inputs offline.

```sh
mkdir -p .cache
uv run python -m tacet_radio.audit --fetch .cache/radio-browser.json > .cache/audit.json
uv run python -m tacet_radio.audit .cache/radio-browser.json > .cache/replay.json
cmp .cache/audit.json .cache/replay.json
```

Keep snapshots local: stream URLs may contain temporary tokens. The report lists
held UUIDs by first matching reason, input and candidate profiles, possible
collisions, and current IDs with or without upstream evidence. These are **listing**
counts, not distinct stations. Matching uses upstream UUID or the existing URL
normalizer against original and resolved URLs. `both` means both signals occur
somewhere in the subset, not necessarily on the same row. Neither is proof of
identity. Shared normalized URLs, repeated names and network membership are not
merge instructions. Missing coordinate pairs are unknown, not zero.

## First experiment

December 13, 2026, `de1` snapshot vs. release `v0.4.1`. The snapshot contained
68,250 unique UUIDs and as many distinct raw stream URLs. 401 of 500 catalog IDs
had UUID evidence. Another 40 had URL evidence only; 59 had neither. Preserve
all 500 IDs during migration, including the 59 needing independent sources or
manual reconciliation.

| Intake policy | Listings left | Canadian CBC Radio One listings | Previously matched IDs losing all evidence |
| --- | ---: | ---: | ---: |
| Raw | 68,250 | 48 | 0 |
| Basic holds only | 68,109 | 48 | 0 |
| Also defer known MP3 rates below 96 kbps | 65,674 | 48 | 14 |
| Instead require a reported rate of at least 96 for every codec | 47,416 | 37 | 70 |
| MP3 hold plus require homepage and either tags or icon | 50,696 | 46 | 71 |

Basic holds: 3 placeholder names, 1 invalid URL, 6 AH.FM host exclusions,
48 failed upstream checks, 83 possible video listings. One failed check is a
reason to retry later, not to delete an established station. The MP3 experiment
is the report's `candidates` group; `scenarios` compares alternatives to the same
raw baseline. CBC counts match Canadian names containing “CBC Radio 1” or
“CBC Radio One”, not every CBC service.

**Decision:** use low bitrate and incomplete metadata to prioritize review, not
as hard station exclusions. The MP3 hold alone catches BBC World Service and
WEFUNK. A universal minimum also catches BBC Radio 3 and KEXP. There are 9,508
unknown rates and only 25,116 coordinate pairs. Basic holds save very little work;
do not send the remaining directory straight to a model. The MP3 experiment
still has 1,431 shared normalized URL groups and 2,848 repeated name/country
groups. Investigate identity and alternate streams first, then sample across
languages, regions, broadcasters and technical quality before scaling.

## Implementation backlog

- [x] Audit a full snapshot offline against the published catalog and CBC controls.
- [ ] Create the persistent identity registry. Import existing IDs, aliases,
      provenance and stream facts; review KALX and the 40 URL-only matches.
      Keep regional services separate and retain UUIDs per stream. Preserve
      unmatched stations as Tacet-owned additions; retire live seed imports last.
- [ ] Define the editorial rubric and label a representative sample, including
      junk, station farms, niche music, public speech and sparse local listings.
      Measure false exclusions and saved work before adopting more filters.
- [ ] Add versioned, cached accept/review/reject decisions, factual descriptions,
      content types and pinned tacet-rec genres. Measure batch cost on the sample;
      an unchanged replay must make zero model calls.
- [ ] Restrict outbound requests including redirects and nested playlists before
      probing community URLs. Cache verification, audio scans and artwork; require
      a recently verified playable stream for publication and retry outages.
- [ ] Port the 42 Tacet editorial picks, explicit network mappings and nine ordered
      collections. Validate references offline; never infer featured from source,
      network or collection membership.
- [ ] Validate schema and client compatibility, release both artifacts together,
      and switch Tacet discovery separately after coverage and playback checks.
