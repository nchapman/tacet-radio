# Radio Browser migration (#4, #5)

Radio Browser supplies candidates. Tacet decides what to publish, what to feature,
and what belongs in a collection. This is a greenfield catalog: no legacy IDs,
aliases, guaranteed carryovers, or compatibility path. The old catalog is an
optional evaluation dataset only. The existing release command still builds
from seeds until the new publication pipeline is ready.

## Build the candidate registry

```sh
uv run python -m tacet_radio.audit --fetch .cache/radio-browser.json
uv run python -m tacet_radio.registry .cache/radio-browser.json
```

Only the first command contacts Radio Browser. Neither uses the old catalog,
clones seed sources, probes streams, or runs a model. Supply a **full snapshot**,
not a country sample or delta: absent groups are retired on sync. Use `--db`
to isolate experiments. `data/registry.sqlite` is rebuildable from the snapshot
and versioned decisions. Identical replays write no candidate rows.

- Each unmapped listing gets an independent provisional `rb-<uuid>` identity.
  Renames, shared stream endpoints, similar names and network membership never
  merge broadcasts. Changing a mapping intentionally replaces provisional IDs.
- `editorial/stations.toml` assigns permanent station keys, names, optional
  `network_id` and explicit `uuids`. Optional `urls` supply extra streams or
  standalone additions without inventing an upstream identity. `[holds]` defers
  individual UUIDs with a reason. Missing mapped UUIDs appear in the sync report.
- Each candidate payload separates Tacet URLs from UUID-keyed upstream claims.
  `present` tracks current groups; `eligible` means at least one non-held source
  for further assessment, **not** verified playback or acceptance. Held listings
  remain in the payload for review and must be skipped by downstream consumers.
  The audit's low MP3 experiment is not a registry hold.

The first full replay yielded 68,231 groups from 68,250 rows, with 68,090
eligible for assessment. The initial CBC mapping covers 61 listings across 42
candidate services. A Windsor-labelled listing advertises Toronto's HLS feed;
it is held independently of the other Windsor streams. These mappings are
based on directory evidence, not verified audio.

## Triage before enrichment

```sh
mkdir -p .cache
uv run python -m tacet_radio.triage > .cache/triage.json
```

This reads the registry in read-only mode. It does not contact any services,
change identities or approve stations. Use `--db` for a different registry.
`queues` assigns every present, eligible ID exactly once. For a first pass,
use **only** `queues.ready` plus one work item per `cohorts` entry. The
`assess_together` queue is the flat index of those same IDs, not extra work.
Keep every member and its unheld streams available for separate verdicts.

| First snapshot queue | Candidate IDs | Meaning |
| --- | ---: | --- |
| ready | 58,570 | Assess individually |
| assess_together | 3,008 | Assess in 1,417 proposed alternate-stream groups |
| identity_review | 4,698 | Resolve ambiguous stream or identity overlap first |
| sparse_metadata | 960 | Neither HTTP(S) homepage nor tags |
| very_low_rate | 797 | All options report ≤48 kbps MP3 or ≤24 kbps otherwise |
| long_list_name | 47 | Over 150 characters and at least eight commas |
| possible_demo | 10 | Demo or test stream wording |

That is 59,987 first-pass units instead of 68,090: 1,591 fewer through grouping
and 6,512 deferred, not deleted. These are not measured model-call or token
savings. All 42 CBC services are ready. Of 401 benchmark stations with upstream
UUIDs, 305 are ready, 37 grouped, 53 pending identity review and six pending
quality review. The sparse queue includes KSDS Jazz 88.3; don't auto-reject it.

`identity_evidence` lists overlapping sets, not transitive merges. Stream keys
use original and resolved URLs, retaining queries. Grouped assessments require
an isolated set of provisional IDs with matching country, normalized homepage
and name (ignoring trailing audio labels), no conflicting supplied region or
coordinates, and at least one option without quality concerns. A shared endpoint
alone only suggests review. Held sources supply no evidence.

`bulk_review` highlights 25+ distinct normalized names with a common two-word
prefix and homepage host. The 58 series (3,636 IDs) include both themed streams
and BBC regional services. This is an overlapping editorial view, never a
network assignment or a reason to suppress a broadcaster on its own.

## Reproduce the intake audit

For a comparison, pass a published v3 `data/catalog.json` as a benchmark. The first command downloads community metadata, **not**
streams, artwork, or homepages. The second replays the same inputs offline.

```sh
mkdir -p .cache
uv run python -m tacet_radio.audit --catalog data/catalog.json --fetch .cache/radio-browser.json > .cache/audit.json
uv run python -m tacet_radio.audit --catalog data/catalog.json .cache/radio-browser.json > .cache/replay.json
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
had UUID evidence. Another 40 had URL evidence only; 59 had neither. These are leads for editorial review, not required imports.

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
- [x] Build a seed-independent registry, explicit grouping, manual additions,
      individual holds and a regional CBC control set.
- [x] Generate alternate-stream suggestions, disjoint work queues and bulk review lists.
- [ ] Review unmatched benchmark stations for worthwhile manual additions.
- [ ] Define the editorial rubric and label a representative sample, including
      junk, station farms, niche music, public speech and sparse local listings.
      Measure false exclusions and saved work before adopting more filters.
- [ ] Add versioned, cached accept/review/reject decisions, factual descriptions,
      content types and pinned tacet-rec genres. Measure batch cost on the sample;
      an unchanged replay must make zero model calls.
- [ ] Restrict outbound requests including redirects and nested playlists before
      probing community URLs. Cache verification, audio scans and artwork; require
      a recently verified playable stream for publication and retry outages.
- [ ] Reassess the 42 Tacet editorial picks, explicit network mappings and nine ordered
      collections. Validate references offline; never infer featured from source,
      network or collection membership.
- [ ] Validate the new schema and release both artifacts together. Retire the
      seed-first command and switch Tacet after coverage and playback checks.
