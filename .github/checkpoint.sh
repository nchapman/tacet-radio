#!/usr/bin/env bash
# Encrypted, append-first checkpoints in one never-published GitHub draft.
set -euo pipefail
umask 077
: "${GITHUB_REPOSITORY:?}" "${RADIO_STATE_ID:?}" "${RUNNER_TEMP:?}"
[[ $RADIO_STATE_ID =~ ^[0-9]+$ && $GITHUB_REPOSITORY =~ ^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$ ]]
api="repos/$GITHUB_REPOSITORY/releases"
draft="$api/$RADIO_STATE_ID"
work="$RUNNER_TEMP/radio"
mkdir -p "$work"

assets() {
  gh api "$draft" | jq -e '
    if .draft == true and .tag_name == "radio-sync-state" then
      [.assets[] | select(.name | test("^sync-[0-9]+(-[0-9]+)?\\.(pending|tar\\.zst\\.age)$"))] | sort_by(.id)
    else error("Expected the private state draft") end'
}

upload() {
  local file=$1 expected
  expected="sha256:$(sha256sum "$file" | cut -d' ' -f1)"
  curl -fsS -X POST -H "Authorization: Bearer $GH_TOKEN" -H 'Content-Type: application/octet-stream' \
    --upload-file "$file" "https://uploads.github.com/$draft/assets?name=${file##*/}" |
    jq -e --arg digest "$expected" '.state == "uploaded" and .digest == $digest' >/dev/null
}

case "$1" in
  restore)
    assets > "$work/before.json"
    # A marker newer than the last durable snapshot means a previous writer
    # may have paid for a request without saving the response. Never replay it.
    jq -e 'last | .state == "uploaded" and (.name | endswith(".tar.zst.age"))' "$work/before.json" >/dev/null || {
      echo 'Missing checkpoint or interrupted intake. Check the private draft before retrying.' >&2; exit 1;
    }
    id=$(jq -r 'last.id' "$work/before.json")
    gh api -H 'Accept: application/octet-stream' "$api/assets/$id" > "$work/state.age"
    echo "$(jq -r 'last.digest | ltrimstr("sha256:")' "$work/before.json")  $work/state.age" | sha256sum -c -
    printf '%s\n' "$RADIO_STATE_KEY" > "$work/identity"
    unset RADIO_STATE_KEY
    trap 'rm -f "$work/identity"' EXIT
    age-keygen -y "$work/identity" > "$work/recipient"
    age -d -i "$work/identity" -o "$work/state.tar.zst" "$work/state.age"
    tar --zstd -xf "$work/state.tar.zst" --no-same-owner --no-same-permissions
    test -s data/sync/state.json
    test -d .cache/enrich-v1
    test -d .cache/parallel-fast-v1
    ;;
  reserve)
    marker="$work/sync-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT.pending"
    previous=$(jq -r 'last.id' "$work/before.json")
    assets | jq -e --argjson previous "$previous" 'last.id == $previous' >/dev/null
    echo 'Uncheckpointed intake. See AUTOMATION.md.' > "$marker"
    upload "$marker"
    ;;
  save|seed)
    if [[ $1 == seed ]]; then
      assets | jq -e 'length == 0' >/dev/null
      name=sync-0
    else
      name="sync-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
      assets | jq -e --arg marker "$name.pending" 'last.name == $marker' >/dev/null
    fi
    # Never include the workspace, .env, credentials, release ZIPs or raw directory.
    paths=(data/sync/state.json data/sync/artwork .cache/{enrich-v1,parallel-fast-v1,homepages-v1,research-v1,stream-checks-v1,release-checks-v1})
    if [[ -f data/sync/usage.jsonl ]]; then paths+=(data/sync/usage.jsonl); fi
    if [[ -n $(find "${paths[@]}" -type l -print -quit) ]]; then exit 1; fi
    COPYFILE_DISABLE=1 tar -cf - "${paths[@]}" | zstd -q -T2 -3 | age -R "$work/recipient" -o "$work/$name.tar.zst.age"
    upload "$work/$name.tar.zst.age"
    if [[ $1 == save ]]; then
      assets > "$work/after.json"
      jq -e --arg file "$name.tar.zst.age" 'last.name == $file and last.state == "uploaded"' "$work/after.json" >/dev/null
      # Keep the previous complete snapshot for recovery. Only remove our assets.
      jq -r '[.[] | select(.name | endswith(".tar.zst.age"))] | .[-2].id' "$work/after.json" > "$work/retain"
      while read -r id; do
        gh api -X DELETE "$api/assets/$id"
      done < <(jq -r --argjson keep "$(<"$work/retain")" '.[] | select(.id < $keep or (.name | endswith(".pending"))) | .id' "$work/after.json")
    fi
    ;;
  *) exit 2 ;;
esac
