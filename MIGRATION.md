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

## Compare first-pass policies

```sh
uv run python -m tacet_radio.experiments .cache/radio-browser.json --catalog data/catalog.json > .cache/waves.json
```

Omit `--catalog` to run without the legacy benchmark. This experiment rebuilds
triage in memory from the snapshot and editorial decisions. It never changes the
registry. All comparisons count **work units** (one single or intact cohort), not
unique broadcasters. Benchmark matches count catalog IDs with an unheld UUID in
those units. The old list is a biased positive control, not a quality label.

| Policy | Units | Benchmark IDs | Country codes | Language codes |
| --- | ---: | ---: | ---: | ---: |
| All first-pass units | 59,987 | 342 | 233 | 197 |
| No SSL flag and aligned last check/success | 57,855 | 341 | 233 | 190 |
| At least ten votes | 29,897 | 275 | 219 | 144 |
| Codec-specific audio floor | 45,952 | 286 | 228 | 184 |
| Homepage used by ≤5 eligible listings | 41,164 | 307 | 224 | 191 |
| Metadata: that page test or a homepage plus tags | 50,797 | 329 | 232 | 195 |
| Audio and metadata on the same listing | 38,604 | 275 | 228 | 182 |
| Priority: also admit specific pages with tags, language or state, and mapped IDs | 47,084 | 319 | 231 | 194 |
| Within-country sample | 30,223 | 239 | 233 | 197 |
| Within-country sample with capped vote bonus | 30,248 | 275 | 233 | 197 |

Audio floors are reported MP3 128, AAC 64, AAC+ 48 or OGG 96 kbps, or FLAC;
these are experimental comparisons, not measured quality or playback checks.
The sample ranks units by one point each for the page, metadata, audio and
combined tests, optionally adding two points for ten or more votes. Take the
highest half per country (including an unknown bucket), at least five if
available, plus the top five per supplied language and all explicitly mapped
services in the first pass. Ties use stable IDs. Unvalidated codes indicate
presence only, not representative coverage within a region or language.

**Use for ordering, not exclusion.** `waves.sample` is the boosted experiment
(including all 42 CBC services). `waves.priority` adds the other 17,380 priority
units; `waves.later` retains the remaining 12,359. The sample alone defers 67
benchmark IDs, including BBC Radio 1Xtra. Label examples across all three waves
before adopting any threshold. Do not equate fewer units with proven savings.

## Five-way editorial pilot

With a matching registry, `.cache/triage.json` and `.cache/waves.json`:

```sh
# Replay cached decisions only; refuses to spend credits by default.
uv run python -m tacet_radio.editorial > .cache/editorial-replay.json
# Opt in to sending station metadata to OpenRouter and paying for missing decisions:
uv run --env-file .env python -m tacet_radio.editorial --live > .cache/editorial.json
```

The pilot sends a station name and up to three sets of country, region, language,
tags and homepage hostname. No stream URLs, votes, bitrate or existing rankings
are requested as fields. Source text may still contain such details. The cache
in `.cache/decisions` is keyed by the request including model alias and rubric.
It stores the returned model version, timing, usage and decision. Keep it local;
changing a prompt or losing the cache can incur new charges with `--live`.
`--limit 1` runs a smoke test. No decisions are applied to the catalog.

First run: Liquid D1.3 Ultra (`liquid/d1.3-ultra-20261130`), 500 decisions,
132,626 input tokens, $0.005570292 provider-reported cost, median 0.279 s per
request. One candidate per sampled unit; no propagation to other cohort members.

| Stratum | Exceptional | High | Medium | Low | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: |
| Sample | 4 | 21 | 52 | 1 | 122 |
| Priority | 0 | 10 | 27 | 1 | 87 |
| Later | 1 | 10 | 22 | 0 | 92 |
| Review queues | 1 | 5 | 10 | 8 | 26 |
| Total | 6 | 46 | 111 | 10 | 327 |

This deliberately oversamples review cases, including five demo candidates
(all Low). It is not an estimate of catalog-wide quality or model accuracy.
The two highest probabilities were less than 0.10 apart in 158 cases, with four
exact ties. Keep all five scores, not just the winning label. Unknown is an
abstention, not a rejection. Five of six Exceptional choices were public radio;
check for familiarity bias against independent stations. One Low choice had
only a name, country and language. Test richer evidence against human labels
before using these decisions to drop or feature stations.

### Same-input comparison: revised rubric

`--rubric revised` separates a credible listener offering (Medium) from an
unclear identity or format (Unknown). High needs a specific editorial reason to
listen. Low requires positive evidence of junk. `--baseline` verifies the IDs,
strata and exact station evidence before any calls; the old labels are used only
for the `transitions` table. Default rubric remains `original` for replay.

```sh
uv run python -m tacet_radio.editorial --rubric revised --model liquid/d1.3-ultra \
  --baseline .cache/editorial-replay.json > .cache/liquid-paired.json
uv run python -m tacet_radio.editorial --rubric revised --model google/gemini-decision-1 \
  --baseline .cache/editorial-replay.json > .cache/gemini-paired.json
```

As above, uncached decisions require `uv run --env-file .env` and `--live`.
Both revised runs used the same original 500 candidates, without research notes.

| Model / rubric | Exceptional | High | Medium | Low | Unknown | Cost USD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Liquid original | 6 | 46 | 111 | 10 | 327 | 0.00557 |
| Liquid revised | 2 | 11 | 288 | 6 | 193 | 0.00780 |
| Gemini Decision 1 revised | 0 | 26 | 231 | 5 | 238 | 0.02020 |

Liquid's version was unchanged. Of 327 original abstentions, Liquid moved 140
to Medium and one to High; Gemini moved 102 to Medium and five to High. Both
abstained on 166 and both chose Medium for 83. Neither selected Low for any of
these 327. Across all 500 the models agreed on 394; 86 of the 106 disagreements
were Medium versus Unknown. The only five agreed Low results were the five
preselected demo listings, four variants of one demo. This is not evidence for
automated removal of ordinary candidates.

Gemini flagged Future Radio and Do!! You!!! Radio as High where Liquid abstained.
But both abstained on Radio Gemini despite its public schedule, and neither
rated any of the 30 desk-reviewed Unknowns above Medium. A lower abstention
rate alone is not evidence of improved accuracy. Test the effect of adding
verified show information before changing catalog policy.

## Small connectivity pilot

```sh
uv run python -m tacet_radio.pilot .cache/radio-browser.json .cache/triage.json .cache/pilot.json
```

Dry run by default. Use the same snapshot as triage; add `--live` and a **new**
output path to perform up to 240 GETs. Only provisional listings, HTTPS on 443,
one per hostname across groups, four workers, public IPv4 only, TLS verification,
4 KiB body prefix, no retries, redirects or nested playlist requests. Redirects
are recorded, not followed. This is not a production network policy. Results
are keyed by UUID, with header presence only; no stream URLs or audio saved.

| 60 distinct hosts per group | Audio / HLS / wrapper | Redirect | Inconclusive | Unknown | ICY URL present |
| --- | ---: | ---: | ---: | ---: | ---: |
| SSL flag | 17 / 2 / 0 | 2 | 39 | 0 | 11 |
| Last check differs from last success, no SSL flag | 26 / 1 / 1 | 10 | 21 | 1 | 24 |
| Sparse metadata queue | 30 / 7 / 3 | 17 | 3 | 0 | 21 |
| Ordinary first pass | 33 / 6 / 3 | 15 | 3 | 0 | 20 |

Prefer targeted verification of flagged streams and metadata recovery for sparse
ones. Inconclusive includes DNS, TLS, timeouts and non-success responses; it does
not mean dead. MIME and prefix recognition do not prove playback. This was one
point in time, host-diverse rather than traffic-weighted, not a directory-wide
failure estimate. The returned body samples totaled 443,003 bytes, not wire cost.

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

## Full music intake (internal, not a release)

After building the registry and `.cache/triage.json` from one snapshot, run in
order. Without `--live` these commands are local only. Don't run two writers
for the same stage. Leave the registry unchanged for the duration of a run.

```sh
uv run python -m tacet_radio.harvest --live --workers 48
uv run --env-file .env python -m tacet_radio.admission --live --budget 3
uv run python -m tacet_radio.verify --live --workers 24
uv run python -m tacet_radio.shortlist
```

- **Harvest:** cache one bounded HTML prefix's metadata per distinct homepage
  in `.cache/homepages-v1`, including source, timestamp, final URL, title,
  description, Open Graph fields and Twitter description where available.
  No scripts, images or page links are loaded. Failure is evidence of an
  unsuccessful attempt, not poor quality. Offline harvest summarizes cached
  pages only. All HTTP(S) hops, including redirects and playlist targets, use
  pinned public IPv4, validated TLS for HTTPS, time and byte limits, and
  per-host serialization. High ports are supported for streams only.
- **Admission:** `data/admission.json` contains candidate-level Gemini choices,
  probabilities, model version and inputs. Only name, directory metadata,
  homepage domain and up to 500 characters of description go to OpenRouter.
  Pages are untrusted; advertising or shared network copy is not proof of
  channel programming. Full URLs and images are not separate model fields.
  The reported-cost threshold applies to one invocation; allow for in-flight
  requests. Cache keys cover model, question and state. A partial run skips
  pending pages and uncached answers; rerun after harvest. Never map missing
  answers to a decision. All choices remain provisional.
- **Verification:** `data/verified.json` keeps all attempted sources per Include
  plus the preferred measured option (FLAC first, then bitrate, channels and
  sample rate). FFprobe reads local samples only. Shared alternatives require
  matching cohort hints and independent inclusion. Disputed listings are
  checked separately. Missing measurements are unknown. Success means a short
  sample yielded audio facts, not that playback or identity is guaranteed.
  `.cache/stream-checks-v1` holds both outcomes; `--live --retry-failed`
  retries inconclusive checks and `--live --refresh` repeats all checks. These
  are snapshot caches, not a freshness policy for publication. Supported HLS
  includes simple unencrypted fragmented MP4 with one initialization file.
  Encrypted, byte-range and changing-map playlists remain inconclusive.
- **Shortlist:** `data/homepages.json` indexes the harvested metadata for every
  eligible ID, including `[]` for absent pages. `data/shortlist.json` is a
  listening and review queue, not a deduplicated catalog.
  `data/intake-audit.json` breaks down coverage, reported
  languages/tags, measured audio and repeated best URLs. Shared descriptions
  are flagged by exact text reuse across eligible IDs. Counts refer to IDs,
  not unique services. Neither file replaces `data/catalog.json`.

## Listening views

Run `uv run python -m tacet_radio.listening` after `shortlist`, on the same
registry snapshot. No downloads, model calls or changes to station identities.

- `data/listening.json` is the working set. Provisional IDs can share a card
  when the transport-stripped name and country agree, the entire set shares
  a normalized homepage or exact verified endpoint, and known languages and
  regional fields are compatible. Explicitly curated IDs stay separate. Each
  card references its input IDs and keeps all independently verified URLs,
  preferring FLAC, bitrate, channels, sample rate, then HTTPS. Refer back to
  `data/verified.json` for failed or borrowed checks.
- `data/listening-review.json` keeps the other cards, including upstream
  identity flags, matching names in one country, overlapping streams, and
  cards where audio was only verified through a different group. These are
  **not** exclusions. Inspect `data/listening-audit.json` for collision sets,
  review order and browse order. Browse order takes one entry per homepage
  domain (stream host fallback) before second entries. Domains are a diversity
  heuristic, not declarations of network ownership.
- Open `data/listening.m3u8` in a playlist player to audition a cross-section.
  It takes the strongest remaining Include scores above 0.5, at most one per
  country, site and normalized name. Only this sample requires stereo and
  the earlier format-specific `promising_audio` screen using measured rates.
  These are listening suggestions, not featured picks. Stream URLs can expire;
  keep the artifacts local and regenerate after refreshing the intake.

## Large channel banks

After `listening`, sample the seven explicitly scoped channel banks in
`src/tacet_radio/onair.py`. Hosting platforms such as laut.fm are not banks.
Run `uv run python -m tacet_radio.onair first --live` and repeat with `second`
at another point in time. Each pass requests ICY metadata for the preferred
non-HLS URL (36 KiB per response, at most one playlist wrapper), caching only
observations under `.cache/onair-v1/`. Omit `--live` to require a complete
cache. Snapshot names are cache slots, not promises of elapsed time or distinct
tracks. Archive the cache before sampling afresh. A title or station ID is
self-reported evidence, not an audio fingerprint or proof of musical quality.

`uv run python -m tacet_radio.banks` works offline. `data/banks.json` indexes
only the bank subset of `data/listening.json`. Look up every channel member
there for original IDs, verified streams and alternates. This is a reversible
browse view, not a change to station identities. A common provider-specific
mount needs a matching on-air name or track, except for SomaFM's explicit
channel slugs. Ambiguous groups remain separate. Inspect `unresolved` and
`possible_fallback` before relying on directory names.

`editorial/bank-auditions.toml` proposes starting points for listening, with
reasons, not featured status. `data/banks.m3u8` rotates those suggestions
across banks, using the preferred rendition. Channels not in this playlist
remain accessible in the index, including the single-artist feeds. Neither
output is published. If a referenced member disappears or two suggestions
resolve to one channel, revisit the proposals rather than silently substituting.

## Description pilot

`editorial/description-pilot.toml` is a hand-researched sample, not production
copy. Keys are original source IDs, not URL or display-name matches. Each
entry has source links and a note on what they establish. Missing `description`
means insufficient evidence for a distinctive description, not a rejection.

Write one or two short sentences in English. Give the listener a musical
reason to choose this particular feed: repertoire, a programmer’s choices,
a local scene or a distinctive format. Keep original names and accents.
Distinguish a schedule example from a recurring promise, and a network’s
archive from the channel’s own programming. Never infer sound quality from
branding, or genre breadth from two track titles.

At the `6908694` listening snapshot, 2,973 of 9,194 cards lacked homepage
copy, 3,539 had text reused elsewhere in the shortlist inputs, and 2,682 had
unique text. Reuse can reflect alternate renditions, not just generic copy.

| Cached description | Sample | Musical premise supported by cache alone | Draft after research |
| --- | ---: | ---: | ---: |
| Unique | 6 | 2 | 6 |
| Reused | 8 | 3 | 6 |
| Absent | 2 | 0 | 2 |

These are editorial judgments on 16 deliberately varied cards from 13 reported
countries, not a blind evaluation or a catalog-wide yield estimate. `baseline`
refers to the musical premise, not every detail in the finished draft. The
pilot used 23 web fetch attempts and five searches, retaining 19 source URLs.
No paid OpenRouter inference was requested; research and writing costs were
not metered in dollars. Before scaling, measure retrieval and generation cost
per supported draft on a separate stratified sample. Prioritize station-owned
channel and schedule pages; retain the supporting excerpts alongside any
automatically drafted claims. Keep this pilot separate from release decisions.

## Paired automated description benchmark

After `listening`, run these commands without `--live` to replay local caches.
Live research makes public HTTP requests. Live enrichment sends station names,
metadata and public page excerpts (which can include contact information) to
OpenRouter and incurs charges. No catalog or playlist changes.

```sh
uv run python -m tacet_radio.research --live
uv run --env-file .env python -m tacet_radio.enrich --live --budget 0.10
```

`research` takes 30 cards per metadata stratum by deterministic hash, excluding
all cards containing an original pilot ID. This is a station-ID holdout, not a
network holdout. It keeps missing sites in the denominator. It tries one listed
homepage and at most one same-host programming/about link per card (256 KiB per
response, first 4,000 characters of extracted text per page). `data/research.json`
records provenance and failures. These are directory links, not verified owners.

`enrich` compares metadata alone with metadata plus excerpts, using the same
Gemini 2.5 Flash Lite prompt. No evidence means no request. Identical inputs
share a completion. The budget stops **new** submissions after the reported
threshold, not a hard cap; one request may overshoot. Fail closed on missing
billing or corrupt evidence. Check billing before retrying an interrupted POST;
completed calls replay from `.cache/enrich-v1/`. Preserve `.cache/research-v1/`
for the same page snapshot. `data/enrichment.json` records both arms, quote
sources, cache keys and reported costs. A `draft` only passed structural checks
and verbatim quote matching against extracted text. It is not approved copy.

### First run (listening snapshot at `6fe6b58`)

90 cards, 33 reported countries; 128 distinct page attempts, 116 HTML responses.

| Metadata | Metadata drafts | Expanded drafts | Expanded arm USD |
| --- | ---: | ---: | ---: |
| Absent | 0 | 10 | 0.001574 |
| Reused | 30 | 26 | 0.005174 |
| Unique | 29 | 25 | 0.004577 |

51 passed both arms; 10 gained a draft, 8 lost one. Expanded: 15 without
evidence, 7 unmatched quotes, 6 invalid outputs, 1 abstention. The two arms
shared one request: 134 distinct completions cost $0.0142641. Weighting the
expanded arm by the catalog strata above gives roughly $1.18 for inference
alone at these rates and input lengths, not a cost per approved description.

Spot check: all 10 expanded drafts with absent metadata plus the first five
expanded drafts in hash order from each other stratum. Below are station ID
prefixes after `rb-`, grouped by the main editorial issue. This is an exploratory
read of the drafts and evidence, not a blind accuracy estimate.

| Outcome | IDs and observations |
| --- | --- |
| Wrong or uncertain feed (6) | `d129e350` Radio BOB siblings; `f9ac3829` Vanavil network; `5d682126` pop-rock for Opera; `1ac86e8f` Latina 104 for Miss; `db5ae94d` KMOJ parent genres for HD2; `2c568bef` WCLG rock for WPDX country |
| Insufficient citations or detail (5) | `f951a3fe` location/independence not in quotes; `450aef13` subgenres outside quotes; `3373b5cd` name only; `02fac92e` cited anniversaries do not establish composers; `b482479a` network name only |
| Rewrite (3) | `60d3ae4c` venue recommendation; `96e3e43c` promotional repetition; `d4785f98` Spanish slogan instead of English description |
| Useful starting material (6) | `962b764a` Manhattan country; `0d25895a` recently played examples; `e7c1fe5e` FG Classics house and French touch; `7997cf34` US rap artists; `01666630` Barakah’s Hindi program; `19f2577d` Starpoint’s UK Soul Chart |

Do not scale this prompt as-is. First separate feed identification from writing,
reject sibling/navigation evidence and test whether each claim follows from its
citation. Compare on a fresh holdout before deciding whether to expand.

## Staged description benchmark

Use `deepseek/deepseek-v4.1-flash-1017` for new description experiments.
Keep the older Gemini benchmark fixed for comparison. After `research`, run:

```sh
uv run python -m tacet_radio.research --holdout --live
uv run --env-file .env python -m tacet_radio.staged --live --budget .12
uv run --env-file .env python -m tacet_radio.staged --holdout --live --budget .05
```

Omit `--live` for offline replay. Same public excerpt disclosure and caches as
above. `--holdout` uses the next ten per stratum, disjoint from both earlier
samples by card membership, not by network. Budget is a reported-spend stop
threshold per invocation, checked between batches of up to four calls. Stop on
billing or transport errors rather than automatically repeating a paid POST.
Completed responses survive interruptions. Check billing before resuming.

`data/staged.json` and `data/staged-holdout.json` retain source excerpts,
selected indices, facts with exact quote matches, decisions and cost by request.
The writer sees the feed name and facts only. Copy over 200 characters gets one
fresh, shorter attempt from the same facts. A separate call checks the candidate
against all original excerpts without the earlier judgments. This is the same
model, not an independent authority. Only `draft` rows expose `description`;
`candidate` can include rejected copy. Neither is release data.

| Result | Original 90 | Next 30 |
| --- | ---: | ---: |
| No evidence | 15 | 3 |
| Uncertain feed | 25 | 14 |
| Thin evidence / unmatched quote | 10 | 1 |
| Rejected by verifier | 7 | 0 |
| Draft | 33 | 12 |
| Requests | 216 | 65 |
| Reported USD | 0.020552 | 0.005970 |

An interrupted initial test with a smaller token limit had 14 cached responses
($0.002250 extra; in-flight charges unknown). The final runs requested reasoning
off and allowed 2,048 output tokens. Twelve overlong drafts went through the
shorter pass; eight passed verification. Changing both model and workflow means
this is not an isolated model comparison. The 30 were unseen during initial
prompt design, but the length retry was added after observing both runs.

All six earlier feed-attribution problems were held: four by identification,
Vanavil by extraction, Radio BOB by verification (a national now-playing item).
This does not establish a general error rate. Reviewing all 12 new drafts found
useful detail such as Pool FM's DJ-produced programs and MDR's rotating Bach
cantata. SUN's fundraising appeal and TEKNO1's dated event listing do not belong
in evergreen copy. Some details are only supported by adjacent text, not the
stored quotes alone. Holds also lose useful evidence: Maestro Iran / Iraq names
Persian, Iraqi and Kurdish-region repertoire; radiorara's verifier acknowledged
three specific programs but dismissed the summary as generic. Revisit these
tradeoffs before scaling. Do not convert a description hold into exclusion.

## Parallel Fast fallback experiment

After both staged runs, `uv run python -m tacet_radio.search` replays only the
non-draft rows using `.cache/parallel-fast-v1/` and the existing DeepSeek cache.
For live requests:

```sh
uv run --env-file .env python -m tacet_radio.search --live --limit 75 --budget 0.10
```

`PARALLEL_API_KEY` and `OPENROUTER_API_KEY` are required for live use. The
[Search API](https://docs.parallel.ai/api-reference/search/search) receives
station name, reported country and homepage domain, not stream URLs. One `fast`
request per distinct query set, up to ten results. `--limit` is a preflight
ceiling on uncached Parallel requests, **not** a DeepSeek limit. Up to four
searches can be in flight when a failure stops submission. Check billing before
resuming interrupted paid calls. `--budget` applies only to new OpenRouter calls
as in `staged`. Up to four search excerpts (1,600 characters each, listed site
first) augment, not replace, existing evidence. They go to DeepSeek under the
same staged prompts. No search result URL is fetched by the local crawler.

`data/search-enrichment.json` is separate from the baseline and catalog. Check
`search` for IDs, timings, warnings and URL provenance. `citation_origin` marks
whether extracted quotes already appeared in the original excerpts, new quotes
came only from the listed site or its subdomains, or at least one new quote
came from elsewhere. This tests text overlap, not novelty of facts, publisher
ownership or support for every claim. Treat off-site material as research leads.

On 75 holds out of 120 cards, 75 searches returned 750 results (median request
0.566 s; one long query truncated). At the [listed Fast rate](https://docs.parallel.ai/getting-started/pricing)
of $1 per 1,000 searches this is $0.075 plus $0.037114 new DeepSeek spend.
33 drafts passed the model checks; 42 remained held. Eight drafts cited new
same-site text, including SikhNet's mixed Gurbani channel and Ella Radio's
Classic Jazz page. Four cited only previously available text. The other 21
need outside-source review, including two earlier wrong-feed cases (Miss 104
and Vanavil ARR). Rainwave Game illustrates the danger: the external evidence
names Rainwave generally, not necessarily its Game stream. No automatic release.

## Positive selection experiment

Run `uv run python -m tacet_radio.selection` after both staged samples and the
search fallback. Add `--live --budget 0.15` with `OPENROUTER_API_KEY` to buy
missing DeepSeek judgments. This never searches or crawls. The USD threshold
is checked between batches of four. Incomplete runs stop without a new report;
completed requests are cached. Check billing before resuming a failed paid call.

`data/selection.json` is an experiment, not a filter or a playlist. Each model
call sees only the feed name and numbered excerpts. It does not receive prior
verdicts, copy, website status, popularity, codec or bitrate. `base` asks for
a positive programming case from original evidence. `expanded` repeats that
question with cached search evidence where available (only the 75 previous
holds). `listener` asks what someone would specifically tune in to hear using
the same evidence as `expanded`. Identical inputs reuse a completion.

`case` and `routine` require matching quotes. `routine` means the model found
no compelling distinction in an apparently identifiable offer, not that the
station is bad. Keep `unknown`, `no_evidence`, `invalid` and `unmatched`
separate. Quote matching cannot validate attribution, editorial taste or the
truth of a source. The `draft` flag records whether either previous description
run produced copy; it is not input to selection.

On the 120 cards, the programming question found 12 cases before fallback
and 16 afterward. The listener question found 64 on the same expanded evidence:
15 shared positives, 49 listener-only, one programming-only and 55 with neither
positive (including unresolved cases). KVMR and Solar Radio were shared positives
despite lacking a draft. Listener-only results recovered SikhNet All Gurbani
Styles and Radio TropiConce, but also endorsed single-artist streams such as
Exclusively Roxette. Use disagreements for review, not automatic admission or
exclusion. The second prompt was developed after inspecting the first results;
these are correlated judgments, not a validation set. 297 calls cost $0.055744.

### Calibrated selection

`uv run python -m tacet_radio.selection --calibrate` replays a separate rubric
on the same 120 cards, using the expanded evidence only. The same live flags
and billing rules apply. Inspect `data/selection-calibrated.json`. Each judgment
chooses one basis: distinctive repertoire or programming (either establishes a
case), rotation alone, or unclear. The model must supply matching quotes to
support a positive or routine verdict. It sees no previous votes or examples.

Each card is presented in forward and reversed source order. Citation indices
always refer to the original order. Identical inputs share a response and have
`order_tested: false`; don't count those as replicated judgments. `positive`
means case in both slots, `disputed` a case in only one, `routine` rotation in
both and `unresolved` everything else. Even agreement doesn't validate claims.
`external_citation` flags any off-site search citation, not whether a publisher
is official. Review the matched text before using a result. No automatic cuts.

First calibrated run: 237 distinct requests ($0.052908). Of 120 cards, 38
were positive in two different orders, three positive with identical inputs,
33 routine, 35 unresolved and 11 disputed. Of those 11, four flipped between
positive and routine, two between positive and unknown, and five had a citation
or output failure in one order. KVMR, for example, drew two programming votes
but one failed quote matching. Seven of the 41 positives cited off-site search
material. Rainwave Game still risks inheriting general Rainwave programming.

Diagnostic examples chosen from the earlier results (not blind accuracy):

| Source ID prefixes after `rb-` | Programming question | Listener question | Calibrated positive |
| --- | ---: | ---: | ---: |
| Specialist repertoire: `4f852685 d4785f98 51865760 d45e9ce7 984e3d88` | 1/5 | 5/5 | 5/5 |
| Programming: `962de667 54be2ed6 01666630 8db50028 2cfc870b 7e97b469 c4292112` | 6/7 | 7/7 | 6/7 |
| Artist/composer rotation: `fdff9f81 a63f7f42 1ff42701 57228a8f 5daf12cb 31eff943` | 0/6 | 6/6 | 0/6 |
| Broad formats: `962b764a 0d25895a d291233b b0440b72` | 0/4 | 0/4 | 0/4 |

The older questions each used one ordering. This experiment changes both the
rubric and the decision rule. No catalog-wide yield or accuracy is implied.

### Fresh selection and comparative pilot

After the calibrated run, use `uv run python -m tacet_radio.research --fresh`
then `uv run python -m tacet_radio.validation` for offline replay. For new
pages add `--live` to research. For paid calls use `uv run --env-file .env
python -m tacet_radio.validation --live --limit 20 --budget .06`. The limit
counts new Fast searches; the USD stop threshold applies only to OpenRouter.
`data/selection-fresh.json` retains the inputs and judgments. No description
is generated. The next 20 cards per metadata stratum exclude earlier pilot
and benchmark members, not entire networks. Search only when neither metadata
nor page excerpts have text; this is not the earlier description-hold fallback.
Do not interpret differences in yield as a change in accuracy.

First fresh run: nine cards needed search, 112 distinct DeepSeek calls
($0.014458 excluding search). All 14 positives had two source orders. Six
were disputed, 13 routine and 27 unresolved. Unresolved counts were 13/20
with reused metadata, 10/20 absent and 4/20 unique. Tejano Vive supplied a
login page; Radio Art – Didgeridoo supplied platform text. Both bypassed
search. Test targeted fallback on such holds before scaling, not a new rubric.

Compare by listening purpose, not genre alone. Check matched excerpts and
feed identity. Look for a specific musical loss in each direction. If neither
station has a demonstrated advantage, hold for listening rather than using
website quality as a proxy. Examples from `selection-calibrated.json`:

- Fresh `d817adf7` ETX.FM presents complete albums from one collective;
  `13a1551a` RAVE//CTRL has live DJ sets and specialist mixes. Both are
  electronic, but one offers sustained album listening and the other mixing.
- `962de667` WWFM's pre-Bach exploration and `7e97b469` WUFT's full-length works
  and studio performances give distinct reasons to keep both in consideration.
- `19f2577d` Starpoint has a UK soul chart and lovers rock; `3892cc14` Solar
  explicitly covers underplayed modern soul, reissues and unreleased material.
  Check how often those differences are audible before choosing both.
- `4f852685` Böhmisch-Mährische Blasmusik and `9eeb4249` Schwany 4 have
  substantial repertoire overlap. Only off-site citations back the former's
  case. Check identity and compare rotations by ear; no automatic winner.

## Catalog pipeline (unpublished preview)

From `listening.json`, `shortlist.json` and `homepages.json`:

```sh
uv run python -m tacet_radio.pipeline --offset 0 --count 32
# Purchase uncached requests and fetch missing pages:
uv run --env-file .env python -m tacet_radio.pipeline --live --offset 0 --count 32 --limit 32 --budget .10
```

Advance offset by count against the same listening snapshot, or use a count
covering the entire view. Order is site-diversified, not a random sample.
`data/pipeline/0-32.json` holds a per-card audit under `rows` and a `catalog`
preview with descriptions, source IDs and verified stream alternatives. End
offsets are exclusive. Earlier experimental reports are not inputs. The first
32 cards yielded 25 selection cases. Writing and verification use no searches.

The pipeline writes the display title, description, ordered `genres` and
station `content_type` together from the same cited facts. The verifier sees
the complete proposal and original excerpts. Only approved cards reach the
preview. `name` is the edited title, not the identity key. `music` includes
DJs and music interviews; `mixed` indicates substantial additional nonmusic
programming. This field is independent of each stream's MIME `content_type`.
Use up to three distinct genre names, primary first. No match is better than
a guess. Keep specific terms outside the list in descriptions.

### Radio genre vocabulary

`src/tacet_radio/radio-genres.json` pins all 200 entries in the **Genres**
section of [MusicBrainz popular tags](https://musicbrainz.org/tags?show_list=1)
in displayed order (2026-12-13). Counts are tag upvotes minus downvotes, not
listener counts. Join exact decoded names to the [official genre list](https://musicbrainz.org/genres)
for MBIDs. Ignore **Other tags**. Do not filter against a recommender bundle.
Station `genres` contains MusicBrainz names; the preview records
`genre_model: musicbrainz-top-200-2026-12-13`. Standalone description
benchmarks still use the original text-only prompts.

Use one forward judgment. Only unknown or missing evidence gets a fallback:
one Parallel Fast request (possibly multiple query strings in that request).
Reuse cached hits. No new excerpts, failed search or inconclusive result means
move on. No additional searches for writing, failed verification or weak copy.
The pipeline reserves each search fingerprint before dispatch; even an ambiguous
failure leaves an `.attempt` marker beside the search cache. Do not remove it
or switch to a benchmark command to retry. `--limit` preflights new searches;
`--budget` is a separate OpenRouter USD threshold checked between groups of
`--router-workers` requests (default 4, maximum 32), not a hard cap. Larger
groups can overshoot by more. Search and download concurrency are unchanged. A stop leaves earlier completed checkpoints intact.
OpenRouter requests are reserved before dispatch. Inspect uncertain billing
before resuming; never delete reservations as a routine retry.

### Resume production

```sh
# Example only: authorize both costs explicitly for each live invocation.
uv run --env-file .env python -m tacet_radio.pipeline --live --through 288 --batch-size 256 --limit 256 --budget .50
```

`--through` is an absolute card count, capped at the listening view size.
One writer advances the contiguous prefix, sharing both limits across the
invocation. Rerun with the same target to reuse completed checkpoints and
cached calls from an interrupted batch. `data/pipeline/usage.jsonl` records
new requests, reported USD, uncertain billing keys and completed outcomes;
it is not a provider invoice. Avoid concurrent experiments writing these caches.
Production requires **both** listening partitions. Before editorial selection it
checks coverage against the shortlist and reconstructs flagged cards from
verified registry options. `data/pipeline/review-queue.json` records each
original flagged ID as `process`, `consolidate` (with target) or `hold` (with
reason and any discarded endpoints). Shared names alone do not merge feeds.
The resolver drops disputed mounts, keeps independent options, and combines
corroborated shared endpoints and known provider renditions. It uses the
representative's homepage for evidence, not pooled network copy. These are
provisional delivery groups, not approved network assignments or picks.

The production order is the ready partition followed by resolved cards, each
in site-balanced order. Set `--through` to the **sum of the original partition
sizes** to cover the whole run; it stops at the actual resolved length. Old
checkpoints are reusable only inside the unchanged ready prefix with matching
original input and view hashes. Assembly refuses to call that prefix complete
while any resolved cards remain unprocessed. Held identities need a separate
audition or better evidence, not another search or an automatic admission.

Keep both listening files, verified, shortlist, homepages, registry, banks and genre files frozen:
resume and assembly reject changed fingerprints. Use `--offset` and `--count`
for an exact single-batch replay, not an overlapping range.

This does not change `catalog.json`. Drafts still need editorial review,
including technical claims and incidental track references. Stream verification
is from intake, not a fresh release check. No automatic features or collections.

### Preview artwork and colors

`--live` includes artwork downloads. Use `uv run python -m tacet_radio.pipeline
--fetch-artwork --limit 0` to permit only image downloads on an otherwise
cached batch. No new station searches. `data/registry.sqlite` supplies the first
usable listing favicon URL and `data/homepages.json` the first Open Graph URL
per station. The public-only downloader deduplicates URLs. Results including
failures are cached in `.cache/radio-art-v1/`. Keep `data/pipeline/artwork/`
with the preview; offline replay checks asset hashes. Add `--retry-artwork`
to `--fetch-artwork` for an exact batch replay to retry unavailable downloads.

JPEG, PNG, WebP, GIF and ICO inputs are bounded to 3 MiB and 12 MP. Skip tiny
or blank images. Store static, metadata-stripped PNGs up to 512 px, retaining
aspect ratio and transparency. Prefer larger near-square art (resolution bonus
caps at 256 px, then prefer the listing icon). The per-row audit keeps rejected
banners and source URLs for review. Shape is not proof of station identity.

`artwork` is a relative content-addressed path or null. `artwork_colors` holds
up to three `#RRGGBB` swatches by coverage, ignoring pixels below half opacity,
merging similar shades and omitting groups under 1%. No artwork means `[]`.
These are source colors, not guaranteed accessible foreground/background pairs.

## Assemble and curate offline

Run `uv run python -m tacet_radio.assemble --partial` while working through
batches. Omit `--partial` to require full coverage. By default the command
reads numbered `data/pipeline/` batches in numeric order; alternatively pass
ordered paths explicitly. Batches must cover a contiguous prefix starting at
zero, with matching listening snapshot and genre version. Replay older batches
with `pipeline` to populate provenance. The command checks draft projections,
source IDs, stream alternatives and artwork hashes. No network calls.

- `data/pipeline/catalog-preview.json` combines verified drafts, not evidence.
  `complete` means coverage of the working listening order, not release approval.
- `data/pipeline/curation.json` records coverage, holds and comparison groups
  by channel bank identity, shared stream, primary genre or overlapping genre
  pair. These groups never choose a winner or confer featured status.
- `data/pipeline/comparisons.m3u8` queues each matched station once. Keep
  listening for later; tags alone cannot establish redundant programming.
- `data/pipeline/near-misses.m3u8` starts with positive cases lost during
  drafting, then unresolved cards and up to three routine examples. See
  `curation.json` for reasons and advisory genre flags. Neither queue edits picks.

Edit `editorial/catalog.toml` for holds with reasons, ordered featured IDs and
ordered collection members. References use listening-card IDs and must resolve
in the assembled preview. Network IDs come only from explicit assignments in
`editorial/stations.toml`. None of these operations publishes a catalog.

### Inspect a complete catalog

After assembly, run these independent audits offline. They validate the frozen
batches and write only under `data/pipeline/`. None changes cards or spends money.

```sh
uv run python -m tacet_radio.identity_review
uv run python -m tacet_radio.artwork_review
uv run python -m tacet_radio.repair
```

- `identity-review.json` groups likely alternate deliveries using bank evidence
  or matching titles, descriptions and URLs. `identity-review.m3u8` plays the
  groups in report order. Country and network conflicts and possible fallback
  feeds warrant caution. These are comparisons, never transitive merges.
- `artwork-review/overview.png` samples distinct decoded images that failed
  the aspect check on cards without art. `manifest.json` maps the numbered
  tiles to stations, sources and full sheets. Includes held drafts; consult the
  latest manifest rather than globbing sheets left from previous runs.
- `repair-plan.json` checks quote bindings for positive cases rejected at
  verification and flags possible overlaps with accepted cards. Proposed titles
  can be wrong. No rewrite or approval is performed; a repair would still require
  exact feed attribution, durable facts and independent whole-card verification.

### Refine the full catalog

```sh
# Paid: one correction for each eligible rejected card, followed by blind verification.
uv run --env-file .env python -m tacet_radio.refine --live --budget 1 --router-workers 32
# Replay entirely from local evidence, completions and PNGs.
uv run python -m tacet_radio.refine
```

Refinement is separate from the first-pass preview. It requires all numbered
batches and checks for overlap against the original approved cards before
editorial holds. A positive musical decision, identified feed, quote-bound facts,
valid failed card and verifier explanation are prerequisites, not approval. The
writer sees the failure and original evidence. The same whole-card verifier sees
only the proposed replacement and original excerpts. There is no shortening,
second correction or new search. Live mode also fetches artwork for newly
approved stations. `repair-usage.jsonl` logs model work separately; the stop
threshold applies between worker groups as in production. Preserve the caches
and reservations. Offline replay fails on missing calls or artwork records.

Editorial decisions apply to the combined cards. Only missing logos are
reconsidered, using transparent, flat-color candidates with limited aspect
ratios, without cropping or stretching. Only corroborated channel-bank groups
can combine. Conflicting known regions, networks, possible fallback feeds and
multiple protected picks prevent consolidation. Alternate URLs and original
source IDs survive. Matching names or similar music alone never qualify.

Under `data/pipeline/`, `catalog-refined.json` is the revised preview,
`refinement.json` records repair outcomes, suppressed overlaps, recovered logos,
retired IDs, genre flags and remaining identity leads, and `repaired.m3u8`
queues surviving repaired cards. `refined-identity.m3u8` follows the remaining
identity groups in report order, including same-site reordered FM frequency
titles. These weaker matches are never merged automatically. Original batches
and previews stay untouched.

### Automate genre checks and collections

```sh
# First run: allow new OpenRouter evaluations with an explicit stop threshold.
uv run --env-file .env python -m tacet_radio.curate --live --budget 2 --router-workers 32
# Subsequent replay: require complete caches and perform no network requests.
uv run python -m tacet_radio.curate
```

This command replays refinement offline, then consolidates corroborated extra
feed aliases and rechecks each remaining card’s existing genres and music/mixed
classification against its original evidence. Only supported labels survive,
in their original order. Invalid assessments leave an empty genre list and the
original content type. They remain visible in the audit. No draft text changes.

Use [ordered briefs](editorial/collections.toml), not station lists, for the
[collection engine](COLLECTIONS.md). Keep `[collections]` in `editorial/catalog.toml`
empty for this edition. Patterns nominate candidates; neither a genre nor a
pattern grants membership. Re-evaluation is keyed by the exact model request,
so changing one brief does not repurchase other briefs or genre checks. New
spending stops between worker groups. Retain `collection-usage.jsonl` and the
original completion reservations. No new search, image or station fetch occurs.

### Reassess missed musical destinations

After refinement, run `uv run python -m tacet_radio.reconsider` for offline
replay. Add `--live --budget USD --router-workers 32` with an OpenRouter key
to buy missing judgments and retrieve artwork. `--selection-only` stops before
attribution. This pass never fetches pages or purchases searches: it checks
original selection fingerprints against cached excerpts and reuses only the
original successful search, if any. Missing or changed evidence stops the run.
It leaves verified drafts, completed corrections and overlap holds alone.

The second rubric asks what musical choices give listeners a reason to return,
not whether a genre is narrow. Earlier positive cases stopped at attribution
or extraction go directly to contextual drafting. Provenance helps identify
main broadcasts and schedules but cannot supply musical facts. Exact quotes
and independent whole-card verification still apply. See `reconsideration.json`
and `reconsider-usage.jsonl` under `data/pipeline/` for results and spend.

Use `curate --reconsidered` to include these cards before consolidation and
collection selection (authorize new genre and fit judgments separately as
above). Use `release --curated --reconsidered` to replay that edition. Without
`--reconsidered` both commands omit the second pass. Aliases require matching
service evidence, not just similar titles. Inspect `collection-audit.json` for
retired IDs and remaining identity leads; upstream listings and URLs survive
consolidation. No reassessment automatically features a station.

Before sequencing, `editorial/review-holds.toml` excludes unresolved station
IDs and vetoes specific fit request hashes. These are negative decisions, not
picks. The audit retains the original fit score and reason. After automatic
assessment, `editorial/corrections.toml` can replace an exact draft description
and remove unsupported tags. Check `inactive_corrections` when drafts change.

### Write short station captions

`editorial/captions.toml` is the last copy pass for curated catalogs. Each
station ID maps to `[digest(corrected_description), caption]`, using
`tacet_radio.editorial.digest` on the exact string after corrections. Work
from the verified description, not the name, tags or another feed. Keep the
longer draft for evidence checks, identity review and collection selection.
The caption replaces only the displayed `description`.

Write one plain sentence or short phrase. Aim for 60–90 characters, never
more than 90. Shorter is fine. Pick one thing a listener can expect to hear:
an instrument, a particular show, a period or a couple of artists. Keep
qualifiers like “mostly” and “on Sundays”. Skip slogans, wordplay, generic
listening advice and lists that repeat the genre tags.

Check `pending_captions` in `data/pipeline/collection-audit.json` before
staging. Missing or changed drafts keep their full description rather than
receiving stale or truncated text. To update a pending entry, read its
`description` from the curated preview, calculate its digest, and edit the
caption. Replay `uv run python -m tacet_radio.curate --reconsidered` offline.
Refresh the frozen edition to carry new captions into playback automation.

After local release review, see [AUTOMATION.md](AUTOMATION.md) to start
incremental directory sync or freeze an edition for playback-only refreshes.
Neither uploads the staged candidate.

An uncertain collection POST stops the run. Do not delete its reservation or
retry it. After inspecting `collection-usage.jsonl`, you can explicitly abstain
on that judgment by listing its full request hash in a JSON array at
`data/pipeline/collection-abstentions.json`. Keep this file with the snapshot
for offline replay. Only current, still-pending requests qualify. They are
marked `pending_billing` in the audit, receive no genre labels or zero fit as
applicable, and remain unresolved for billing purposes.

`data/pipeline/catalog-curated.json` contains the complete preview. Inspect
`collection-audit.json` for tag decisions, alias mapping, nominations, fit
judgments, duplicate exclusions, overflow and suppressed concepts. Audition
`collections.m3u8` in collection order. These are local artifacts; first-pass
and refined previews remain unchanged.

## Stage a local release candidate

```sh
# A partial build is for integration testing only. Use a new output directory.
uv run python -m tacet_radio.release --partial --live --output data/preview-v4
# Full coverage required; replay refinements offline, refresh playback only.
uv run python -m tacet_radio.release --curated --live --output data/release-candidate
# Omit --live to reuse final playback checks from the last 24 hours.
# Compare the directory and ZIP, then prepare private QA notes and listening queue.
uv run python -m tacet_radio.release_review data/release-candidate
```

Both commands reassemble numbered batches and editorial decisions locally;
optional positional batch paths work as for `assemble` except with `--refined`
(repairs and consolidation) and `--curated` (also tag checks and automated
collections), which always replay the complete default batch set. `--live` rechecks all
eligible preview streams using bounded fetches and local ffprobe, without paid calls.
`release_policy.py` quarantines known wrong deliveries, promotional wrappers,
and recognized captured listener, consent and session parameters before fetching
or distributing them. It never rewrites a URL or transfers attribution. Exact
rejected artwork hashes lose their palettes as well; a new logo remains eligible.
Final results live in `.cache/release-checks-v1`, separate from intake. Missing,
expired, future or mismatched checks block staging. Failed streams are omitted;
working alternatives are ranked using fresh audio measurements. A station with
no playable stream is reported and omitted. A broken featured or explicitly
listed pick blocks staging. Automated collections instead reselect from playable
stations using cached judgments and omit any collection below six. A successful
sample is not a guarantee of continuous or global playback.

The command stages a **new directory** and a sibling `<output>.v1.zip` with
identical contents at its root. The stored ZIP has fixed timestamps and modes;
limits are 512 MiB total, 16 MiB per JSON and 2 MiB per PNG. Generation time
comes from the latest playback check. The command never uploads, replaces
`data/catalog.json` or changes Tacet. Contents:

- `catalog.json`, schema 4: generation time, partial-preview flag, genre model,
  station count, ordered featured IDs and stations. Each station retains the
  edited name, description, genre list, content type, country, homepage, source
  IDs, explicit network ID, artwork and colors. `featured` is a boolean per
  station. `urls` mirrors `streams` order, with `checked_at` on each stream.
  Provisional `rb-` IDs become `tacet-` in stations and picks, preserving
  `source_ids`. `radiobrowser` lists non-held claims (source ID, UUID, reported
  codec, verified URLs only, country code, state, language and coordinates).
  Stream `stationuuids` require exact original or resolved URL matches. Fresh
  checks retain MIME, playlist target type and measured HLS rendition details,
  not temporary child URLs. Refresh pre-metadata checks with `--live`.
- `collections.json`, schema 1: `collections` is an ordered array of objects
  with `id`, `name`, `description` and ordered `station_ids`. The curated
  edition uses `editorial/collections.toml`; explicit lists in
  `editorial/catalog.toml` are for non-curated builds only.
  Overlap between collections is allowed. Duplicate, empty or dangling picks
  are not. Rerun offline for editorial edits while checks remain fresh.
- `LICENSE-CATALOG.md` and `THIRD_PARTY.md`: catalog reuse terms and source credits.
- `artwork/`: only the referenced, hash-checked PNGs. Keep these relative paths
  intact. The v3 consumer must be updated before adopting this bundle.

`release_review` expects the matching full `data/pipeline/catalog-curated.json`
(or pass `--preview PATH`). It checks canonical files against the staged archive
and writes sibling `.review.json` and `.m3u8` files outside the bundle. The report
separates policy holds from eligible streams that failed playback, counts primary
fallbacks and records the archive SHA-256. The queue uses final primary URLs in
featured and collection-opener order; append `--listen ID` for each additional
audition. These are private working files, not release assets. The review does
not refresh checks or verify that a listener will hear the advertised program.

## Implementation backlog

- [x] Audit a full snapshot offline against the published catalog and CBC controls.
- [x] Build a seed-independent registry, explicit grouping, manual additions,
      individual holds and a regional CBC control set.
- [x] Generate alternate-stream suggestions, disjoint work queues and bulk review lists.
- [x] Compare pre-enrichment policies and pilot bounded HTTPS responses across four strata.
- [ ] Review unmatched benchmark stations for worthwhile manual additions.
- [ ] Define the editorial rubric and label a representative sample, including
      junk, station farms, niche music, public speech and sparse local listings.
      Measure false exclusions and saved work before adopting more filters.
- [x] Cache homepage evidence and request-keyed Gemini admission decisions.
- [x] Bound intake redirects and playlist requests, cache measured audio and
      retain outage retries and alternate stream candidates.
- [x] Write and verify titles, factual descriptions, content types and pinned MusicBrainz genres together.
- [x] Cache preview artwork and extract dominant colors.
- [x] Require a recently verified playable stream for local release staging.
- [ ] Reassess the 42 Tacet editorial picks and explicit network mappings. Never
      infer featured from source, network or collection membership.
- [x] Follow the [collections brief](COLLECTIONS.md) after catalog selection:
      choose concepts from the finished catalog, then automate membership,
      ordering and refresh instead of carrying forward the nine legacy lists.
- [ ] Validate the new schema and release both artifacts together. Retire the
      seed-first command and switch Tacet after coverage and playback checks.
