# Weekly catalog releases

[Weekly radio release](.github/workflows/playback.yml) runs on Tuesdays at
06:23 UTC. **Actions → Weekly radio release → Run workflow** on `main` runs
the same job, including publication. Do not rerun just to see the counts.
A successful run publishes `YYYYMMDD.0` (UTC), then `.1`, `.2`, etc. on the
same date. Existing tags and unfinished drafts reserve their numbers.
The filenames and `releases/latest/download/` URLs do not change.

Each run downloads a full Radio Browser directory, removes vanished listings,
checks playback and rebuilds collections from the playable stations. An upstream
failed check isn't deletion. Remaining feeds can carry the card. Returning IDs
reuse prior work, and a stream change doesn't rewrite the description. New
stations go through research, selection, verified short copy, genres and
collection scoring. A missing or unclear case allows one cached Fast fallback.
Artwork is optional. Features and network assignments remain editorial.

The workflow processes up to **100 intake attempts**, with at most **100 new
Parallel Fast searches** and a **$0.10 OpenRouter stop threshold** per run.
The last model call can cross the threshold. Searches are billed separately.
The job summary shows counts, known OpenRouter spend and the pending queue.
To change the allowances, edit the workflow. Set both paid limits to zero for
playback and reconciliation only. Disable the workflow to pause publication.

## State and recovery

- The GitHub Actions repository secrets are `OPENROUTER_API_KEY`,
  `PARALLEL_API_KEY` and `RADIO_STATE_KEY` (an age identity). Keep a separate
  private backup of the identity. `RADIO_STATE_ID` is the numeric release ID
  of **the unpublished `radio-sync-state` draft**. Never publish this draft.
  Restrict repository write access: writers can change workflows that use secrets.
- The draft keeps the latest two encrypted checkpoints. They contain the
  reviewed cards, artwork, queue, usage ledger, playback and evidence caches,
  model results and billing reservations. No raw directory, environment file,
  API keys or public ZIP is needed in the checkpoint. The checkout is disposable.
  Never use public Actions logs, artifacts or caches for the decrypted files.
- A writer uploads a `.pending` marker before intake. Even if sync fails, the
  job tries to save reservations before it exits. If the newest asset is a
  marker or an incomplete upload, future runs stop. Investigate provider usage
  and recover the missing reservations **before** clearing a stranded marker.
  Never delete paid `.attempt` or pending completion files to force a retry.
- A suspect snapshot, widespread playback loss or failed validation blocks
  publication. Only `catalog.json`, `collections.json` and `tacet-radio.v1.zip`
  go into the public release. Their uploaded digests must match before it goes
  live. For a bad release, disable the workflow, mark the last good release as
  latest, fix the problem and run again. Don't roll back the billing caches.

## Local use

For a read-only comparison use a private working copy of the latest checkpoint,
not the old registry. Download the newest complete `.tar.zst.age` from the state
**draft**, decrypt with `age -d -i /private/identity`, decompress with `zstd -d`
and unpack the tar in a **clean** checkout. Never run two paid writers against
different copies. With `ffprobe` on PATH, from the repository root:

```sh
umask 077
uv run --locked python -m tacet_radio.sync plan --live
uv run --locked python -m tacet_radio.sync run --live
```

`plan` does not save changes, probe streams or spend. Local `run` stages a
private candidate in `data/sync/` without purchases by default. It does not
publish or update the hosted state. Replace `--live` with `--snapshot PATH` for
offline replay with fresh cached probes. Use `--force SOURCE_ID --revision LABEL`
to request a targeted regeneration. Reuse the label to resume. Station and fit
review holds apply on every run. Policy changes to briefs, assignments or copy
require a reviewed rebase before restarting the scheduled writer.

**First setup only:** `uv run --locked python -m tacet_radio.sync init` adopts
the complete reviewed edition from [MIGRATION.md](MIGRATION.md) and matching
`.cache/radio-browser.json`. Run a local sync to populate release checks. Set
up the state draft, repository variable and secrets above. With `GH_TOKEN`,
`GITHUB_REPOSITORY`, `RADIO_STATE_ID` and a private `RUNNER_TEMP` set, put the
age public recipient in `$RUNNER_TEMP/radio/recipient` and use
`bash .github/checkpoint.sh seed` once. Never reseed an existing writer.

For a separate playback-only experiment, `python -m tacet_radio.automation freeze
PATH` and `python -m tacet_radio.automation refresh PATH --sha256 DIGEST --output
NEW_DIR` still work locally. They neither publish nor advance the weekly queue.
