# Catalog automation

## Incremental sync on a persistent machine

Use this for a changing directory. It builds a private candidate, not a GitHub
release. The separate hosted workflow below only checks a fixed edition.

Start once in the private workspace containing the full reviewed edition from
[MIGRATION.md](MIGRATION.md), its matching registry and original unfiltered
`.cache/radio-browser.json`. Don't overwrite that snapshot with a new download.
Use `uv`, Python 3.11+ and `ffprobe` on `PATH`. From the repository root:

```sh
umask 077
uv run --locked python -m tacet_radio.sync init
uv run --locked python -m tacet_radio.sync plan --live
uv run --locked python -m tacet_radio.sync run --live
```

`init` adopts the reviewed cards, collection scores and existing intake decisions;
it refuses to overwrite `data/sync/`. `plan` downloads and compares the directory
without saving changes, probing streams or buying anything. `run` also refreshes
playback, updates the queue, rebuilds the lists and stages the result. For offline
replay replace `--live` with `--snapshot PATH`; a run needs fresh cached checks.

**Scheduling is opt-in.** For example, a daily crontab entry on a private host
with the required tools on its cron PATH (replace the absolute path):

```cron
23 6 * * * umask 077; cd /absolute/path/to/tacet-radio && uv run --locked python -m tacet_radio.sync run --live >>data/sync/run.log 2>&1
```

By default this queues new work without buying it, even if keys are present.
To process arrivals automatically, supply `OPENROUTER_API_KEY` and optionally
`PARALLEL_API_KEY` through the runner's secret environment and append the approved
`--budget USD --searches COUNT --limit COUNT` to the scheduled command. These
are **per run**. `--budget` is a stop threshold on reported OpenRouter cost,
not a hard cap; the last call can cross it. Searches are billed separately.
`--limit` defaults to 100 intake attempts. A single writer lock rejects overlap.
Monitor nonzero exits and the final JSON counts, especially `pending` and
`deferred`. Keep logs private and rotate them.

- Absent UUIDs lose their claims. A surviving feed can carry the card. A failed
  upstream check isn't deletion: local playback decides availability. Working
  alternatives stay, unavailable features drop out, and lists reselect from
  supported fits on playable stations. Thin lists disappear rather than pad.
- Returning IDs reuse their cards. A changed stream doesn't rewrite a description.
  Rejected groups reenter only when their intake information changes. New groups
  go through playback, research, selection, verified short copy, genres and
  collection judgments. Only unclear or missing evidence permits one cached Fast
  fallback. Artwork is optional. No automatic features or network assignments.
- To regenerate one primary card, append `--force SOURCE_ID --revision LABEL` to
  `plan` or `run`. Use its private ID (e.g. `rb-` plus the UUID), not `tacet-`.
  Reuse the label to resume. A failed replacement leaves the good card in place.
  Station and fit review holds apply on every run. For changes to briefs, source
  assignments, the catalog policy or reviewed copy, replay the reviewed edition
  and initialize a separate `--root PATH` before switching the scheduled job.
- A suspect snapshot, widespread playback loss or failed validation stops the
  update. The current and previous ZIPs are named by `candidate` and `rollback`
  in `data/sync/state.json` plus `.v1.zip`. Back up `data/sync/` **and** `.cache/`
  privately, including paid responses and reservations. Never delete `.attempt`
  markers or pending completions to force retries. `usage.jsonl` records reported
  usage, not a billing guarantee. Nothing here pushes or publishes.

## Playback refresh and private staging

`.github/workflows/playback.yml` runs **Tuesdays at 06:23 UTC** and on manual
**Run workflow** on the default branch. Both runs build and check a new candidate
on a disposable hosted runner. Scheduled runs keep only aggregate counts in the
Actions summary. A successful manual run retains an **age-encrypted** archive for
14 days. Neither path deploys, creates a release, changes the repository, updates
S3, or authorizes search or model calls. This workflow needs configuration;
missing inputs are an error, not permission to bootstrap from scratch.

## Freeze a reviewed edition offline

Use a trusted local workspace with the matching full `data/pipeline/catalog-curated.json`,
`collection-audit.json`, `artwork/` and `data/registry.sqlite` from the approved
curation (see `MIGRATION.md`). Stop concurrent writers. Review the edition and
ensure those inputs belong together; replaying the ordered collections checks
consistency but cannot prove that the registry and every judgment came from the
same run. From the repository root with dependencies installed:

```sh
umask 077
mkdir -p "$HOME/private-radio"
uv run --offline --locked python -m tacet_radio.automation freeze "$HOME/private-radio/curation-v1.zip"
```

Use a new filename for each freeze. Record the printed SHA-256 independently
with the edition, source commit, approval date and storage version ID. The ZIP
contains a reduced `curation-v1.json` (cards, eligible URLs, attribution, briefs,
positive fit scores and facets, families) and referenced hash-checked artwork.
No `.env`, database, evidence cache, old stream checks, raw audit, or playback
playlist belongs in storage. Known held URLs are removed before freezing. Treat
the entire file as private even after filtering. Never commit it or place it in
an Actions cache or artifact.

## One-time operator configuration

* The runner installs Ubuntu packages and hash-checked Python wheels before
  retrieving state. Regenerate `.github/playback-requirements.txt` with its
  header command whenever production dependencies change. OIDC is job-wide:
  trust the runner, pinned actions, packages and repository code as a unit.
* Separately provision a private versioned S3 bucket with public access blocked,
  encryption at rest, TLS required and noncurrent version retention covering the
  rollback window. An authorized operator, **not this workflow**, must provision
  the approved object at key `curation-v1.zip`. Keep a backup independently.
* Trust GitHub OIDC (`token.actions.githubusercontent.com`, audience
  `sts.amazonaws.com`) for exactly `repo:OWNER/REPO:ref:refs/heads/DEFAULT_BRANCH`
  using your actual names. Protect that branch, workflow edits and repository
  variable administration; a branch-based trust policy trusts other workflows
  on the same branch too. Give the role **only `s3:GetObjectVersion`** on that
  one object ARN (plus narrowly scoped `kms:Decrypt` if using customer-managed
  KMS). No listing, latest-object fallback, writes or deletes. No static AWS,
  model or search credentials are needed. The AWS CLI uses a step-local web
  identity file and temporary home. Playback runs with an empty environment
  except `PATH` and `PYTHONPATH`.
* Generate an age identity **offline** (`age-keygen -o /private/path/radio.key`)
  and back it up securely. Only the public recipient goes to GitHub. Even on a
  public repository, readers of the artifact should see only ciphertext. Do
  not enable runner debug logging or attach plaintext to issues or PRs.
* Set these Actions **repository variables** (not workflow dispatch inputs):

  | Variable | Value |
  | --- | --- |
  | `RADIO_STATE_ROLE` | Read-only role ARN |
  | `RADIO_STATE_REGION` | AWS region |
  | `RADIO_STATE_BUCKET` | Bucket name, not a URL |
  | `RADIO_STATE_VERSION` | Exact non-null S3 VersionId |
  | `RADIO_STATE_SHA256` | Independent lowercase 64-hex digest from freeze |
  | `RADIO_STAGE_RECIPIENT` | Native `age1…` public key; required for manual runs |

The pinned version and digest are both required. The download is capped at the
512 MiB limit plus one byte. Before any playback traffic, the code verifies the
digest, checks stored ZIP member types, sizes, uniqueness and exact membership,
replays collection selection, and writes only referenced, digest-matching PNGs
in a new temporary directory. No general-purpose archive extraction is used.

## Review and rollback

The only incremental work is **playback**: each run probes every distinct
still-eligible frozen URL afresh with `verify`, bounded `harvest.fetch` and
local FFprobe. Current release holds still apply. `release.build` ranks streams,
drops unavailable stations and reselects collections over survivors, including
previously unselected positive fits. `release.stage` and `release_review` validate
the full schema, references, attribution, artwork and directory/ZIP agreement.

The baseline is the **frozen edition**, not yesterday's probe or a moving latest
release. Counts exclude cards with zero eligible URLs at freeze and include any
new holds as losses. Missing featured stations, no playback, fewer than **95%**
of baseline stations, fewer than **90%** of baseline station/URL pairs, or any
suppressed baseline collection block staging. These are conservative operator
review thresholds, not guarantees of continuous playback. Inspect aggregate
counts on failure; rerun privately to investigate outages or policy changes.
The private review lists lost stations, fallbacks, changed lineups and bundle
SHA-256. Its held-stream reasons cover newly applied holds, not the already
removed URLs. Routine availability can differ by runner geography.

For local reproduction **only when live stream traffic is authorized**, use
`uv run --locked python -m tacet_radio.automation refresh ARCHIVE --sha256 DIGEST --output NEW_DIRECTORY`
with FFprobe on `PATH`. This does not need S3. For a successful manual Actions
run, record the run ID, attempt and commit. Download `playback-RUN_ID-ATTEMPT`
privately, then inside a new private directory inspect the outer artifact's
`candidate.tar.age`:

```sh
umask 077
age -d -i /private/path/radio.key -o candidate.tar candidate.tar.age
tar -xOf candidate.tar report.json > report.json
tar -xOf candidate.tar candidate.v1.zip > candidate.v1.zip
shasum -a 256 candidate.v1.zip  # compare to report.json sha256 and check state_sha256
```

Do not treat an Actions artifact as durable state. Archive approved encrypted
candidates separately if exact historical bytes are needed. To roll back the
**inputs**, restore a known-good `RADIO_STATE_VERSION` and `RADIO_STATE_SHA256`
pair and manually stage again. Mismatched pairs fail closed. Use a compatible
reviewed code revision on the protected default branch if the format or
sequencing changed. Rechecking playback can yield a different bundle; never
silently promote old checks. There is no deployed pointer to roll back here.

**Not automated:** upstream Radio Browser/seed refresh, new stations or URLs,
registry changes, copy, identity, artwork, genre, fit judgments, editorial
holds outside `release_policy`, or changed briefs. Rebuild and review upstream
inputs separately, then freeze and approve a new version/digest pair. Playback
does not confirm that the program heard matches its description. Runner time,
storage, bandwidth and AWS access can cost money even without paid editorial work.
