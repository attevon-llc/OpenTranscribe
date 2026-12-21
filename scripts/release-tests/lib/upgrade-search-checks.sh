#!/bin/bash
# Search checks of the upgrade scenario that can fail (D-050 F8). Sourced by test-upgrade.sh.
#
#   us_assert_file_searchable LABEL FID  (phase 11) the NEW file is found by a word of its own
#       transcript. `ac_search "the"` returning >= 1 hit passed on the pre-upgrade content alone.
#   us_assert_chunk_index_migrated       (phase 11b) the legacy concrete `transcript_chunks` index
#       moved behind both aliases. `search.chunk_index_maintain` does that, and beat sends it only
#       at minute 17 of each hour, so whether a ~25-minute run saw it was luck. The phase sends the
#       task once, the way beat does, and waits for the result.
#
# Needs lib/{api-client,assertions,scenario-names}.sh (ac_get_segments, ac_search, as_record,
# sc_container) from the caller.

: "${US_SEARCH_WAIT_S:=300}"
: "${US_CHUNK_MIGRATE_WAIT_S:=300}"
: "${US_POLL_S:=3}"

# us_pick_term < SEGMENTS_JSON -> the longest word (5+ letters) of the transcript, lower case.
us_pick_term() {
    python3 -I -c '
import json, re, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
segs = d if isinstance(d, list) else (d.get("transcript_segments") or d.get("segments") or [])
words = re.findall(r"[^\W\d_]{5,}", " ".join(str(s.get("text") or "") for s in segs))
if words:
    print(max(words, key=lambda w: (len(w), w)).lower())
'
}

# us_hits_file FID < SEARCH_JSON -- 0 when a search result is the file FID.
us_hits_file() {
    python3 -I -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
rows = (d.get("results") or []) if isinstance(d, dict) else []
sys.exit(0 if any(r.get("file_uuid") == sys.argv[1] for r in rows) else 1)
' "$1"
}

us_assert_file_searchable() {
    local label="$1" fid="$2" term deadline
    term="$(ac_get_segments "$fid" 2>/dev/null | us_pick_term)" || term=""
    if [[ -z "$term" ]]; then
        as_record FAIL "$label" "file $fid has no transcript word of 5+ letters to search for"
        return 0
    fi
    deadline=$((SECONDS + US_SEARCH_WAIT_S))
    while ((SECONDS < deadline)); do
        if ac_search "$term" 2>/dev/null | us_hits_file "$fid"; then
            as_record PASS "$label" "'${term}' finds $fid"
            return 0
        fi
        sleep "$US_POLL_S"
    done
    as_record FAIL "$label" "'${term}' (a word of its transcript) did not find $fid within ${US_SEARCH_WAIT_S}s"
}

# us_chunk_aliases_migrated < _cat/aliases JSON -- 0 when the write alias (transcript_chunks) and
#   the read alias (transcript_search) both point at one versioned index and nothing else.
us_chunk_aliases_migrated() {
    python3 -I -c '
import json, re, sys
try:
    rows = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
by_alias = {}
for r in rows if isinstance(rows, list) else []:
    by_alias.setdefault(r.get("alias"), set()).add(r.get("index"))
write, read = by_alias.get("transcript_chunks", set()), by_alias.get("transcript_search", set())
ok = len(write) == 1 and write == read and re.fullmatch(r"transcript_chunks_v\d+_\d{4,}", next(iter(write)))
sys.exit(0 if ok else 1)
'
}

us_assert_chunk_index_migrated() {
    local label="the legacy chunk index is behind both aliases (transcript_chunks_v<N>_<seq>)"
    local backend opensearch deadline aliases=""
    backend="$(sc_container backend)"
    opensearch="$(sc_container opensearch)"
    if [[ -z "$backend" || -z "$opensearch" ]]; then
        as_record FAIL "$label" "no backend or opensearch container of the upgraded stack"
        return 0
    fi
    if ! docker exec -w /app "$backend" python -c \
        'from app.tasks.search.chunk_rebuild_task import maintain_chunk_index_task as t; t.delay()' >/dev/null; then
        as_record FAIL "$label" "could not send search.chunk_index_maintain from $backend"
        return 0
    fi
    deadline=$((SECONDS + US_CHUNK_MIGRATE_WAIT_S))
    while ((SECONDS < deadline)); do
        aliases="$(docker exec "$opensearch" curl -s --max-time 20 \
            'http://localhost:9200/_cat/aliases/transcript_chunks,transcript_search?format=json&h=alias,index' 2>/dev/null)" || aliases=""
        if us_chunk_aliases_migrated <<<"$aliases"; then
            as_record PASS "$label"
            return 0
        fi
        sleep "$US_POLL_S"
    done
    as_record FAIL "$label" "after ${US_CHUNK_MIGRATE_WAIT_S}s: ${aliases:-no answer}"
}
