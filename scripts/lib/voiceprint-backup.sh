#!/bin/bash
# Voiceprint (speaker-embedding) backup primitives (issue #658).
# Sourced by scripts/lib/common.sh, which holds the helpers these call (read_env_value and the
# rest). A shipped file: a release-manifest.txt row and an offline-package copy.

[[ -n "${_OT_VOICEPRINT_BACKUP_SH_LOADED:-}" ]] && return 0
_OT_VOICEPRINT_BACKUP_SH_LOADED=1

#######################
# VOICEPRINT (SPEAKER-EMBEDDING) BACKUP PRIMITIVES (issue #658)
#######################
#
# Speaker voiceprints exist in exactly ONE place: the OpenSearch `speakers_v*` indices.
# PostgreSQL stores no embedding vectors at all — `SpeakerProfile` carries only
# `embedding_count` + `last_embedding_update`, and `Speaker`/`SpeakerCluster` have no
# vector column (backend/app/models/speaker.py) — so a bare `pg_dump` leaves a deployment
# with NO recoverable copy of its biometric data. Voiceprints are not derived data:
# re-deriving one needs the source media (which may be gone) plus a GPU re-embed run.
#
# These are the same shape as the pg primitives above — first argument is an *exec
# prefix* — so production passes "docker compose exec -T opensearch" and the integration
# test passes "docker exec -i <throwaway-opensearch>", and the tests drive the exact code
# the CLI ships rather than a re-implementation.
#
# The work itself is done by scripts/ops/voiceprint-backup.py, piped into the OpenSearch
# container's own python3 (`python3 -c "$(cat …)"`). Running it THERE rather than on the
# host is deliberate: it needs no host tooling, so a `curl | bash` production install is
# covered identically to a git checkout, and it talks to 127.0.0.1:9200 inside the
# container, so it still works while every application container is stopped — which is
# exactly the state restore_database leaves them in between the replay and the restart
# decision.

# Sidecar artifact suffix, appended to the dump's name with any `.gpg` stripped first, so
# `opentranscribe_backup_X.sql` and `opentranscribe_backup_X.sql.gpg` both resolve to the
# same stem and a restore can find the artifact from either form.
VOICEPRINT_SUFFIX=".voiceprints.ndjson"

# Echo the sidecar artifact path for a dump path (encrypted or not).
# $1 dump_path
voiceprint_artifact_path() {
    local dump_path="${1:-}"
    echo "${dump_path%.gpg}${VOICEPRINT_SUFFIX}"
}

# Echo the path to the helper, resolved relative to THIS file so it works from a git
# checkout, a production install, and a test's temp cwd alike.
voiceprint_helper_path() {
    local here
    here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    echo "$here/../ops/voiceprint-backup.py"
}

# Shared runner for the three modes below. Fails loudly (never silently degrades) when the
# helper is missing: an absent helper and "this deployment has no voiceprints" must not
# look the same, which is the whole failure mode #658 is about.
#
# $1 exec_prefix
# $2 mode          export | import | verify
# $3 index_base    (optional; defaults to OPENSEARCH_SPEAKER_INDEX, else "speakers")
_voiceprint_run() {
    local exec_prefix="$1"
    local mode="$2"
    local index_base="${3:-${OPENSEARCH_SPEAKER_INDEX:-speakers}}"

    local helper
    helper="$(voiceprint_helper_path)"
    if [ ! -f "$helper" ]; then
        # ⚠️ stderr, NOT stdout. In `export` mode this function's stdout IS the artifact:
        # os_export_speaker_indices runs it as `_voiceprint_run ... > "$out_file"` and then
        # `rm -f "$out_file"` on failure. Echoing the reason to stdout wrote it into the
        # artifact and deleted it, so the operator saw only "Voiceprint export failed" with
        # the explanation destroyed. Observed 2026-09-07: a rehearsal upgrade hop failed here
        # and the cause (this very message) was unrecoverable from the logs.
        echo "❌ voiceprint $mode: helper not found at $helper" >&2
        echo "   Re-download it (release-manifest.txt lists scripts/ops/voiceprint-backup.py) —" >&2
        echo "   without it, speaker voiceprints are NOT covered by this backup." >&2
        return 1
    fi

    local program
    program="$(cat "$helper")"
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    $exec_prefix python3 -c "$program" "$mode" --index-base "$index_base"
}

# Export every speaker index to a single self-describing artifact (manifest line + _bulk
# pairs). Removes a partial artifact on failure so a half-written file can never be
# mistaken for a complete one.
#
# $1 exec_prefix
# $2 out_file
# $3 index_base (optional)
os_export_speaker_indices() {
    local exec_prefix="$1"
    local out_file="$2"
    local index_base="${3:-}"

    if ! _voiceprint_run "$exec_prefix" export "$index_base" >"$out_file"; then
        rm -f "$out_file"
        return 1
    fi
}

# Recreate any missing speaker index from the artifact's saved mappings, bulk-load its
# documents, and restore the read alias.
#
# $1 exec_prefix
# $2 in_file
# $3 index_base (optional)
os_import_speaker_indices() {
    local exec_prefix="$1"
    local in_file="$2"
    local index_base="${3:-}"

    _voiceprint_run "$exec_prefix" import "$index_base" <"$in_file"
}

# Prove the restore actually happened: re-read the live cluster and compare document
# counts AND a content digest of every embedding against the artifact's manifest.
# Returns 1 on any mismatch, so a silent zero-voiceprint restore fails loudly instead of
# reporting success.
#
# $1 exec_prefix
# $2 in_file
# $3 index_base (optional)
os_verify_speaker_restore() {
    local exec_prefix="$1"
    local in_file="$2"
    local index_base="${3:-}"

    _voiceprint_run "$exec_prefix" verify "$index_base" <"$in_file"
}

# Echo how many speaker-PROFILE documents OpenSearch currently holds, or "unknown" when
# the cluster/alias cannot be read. Used for the Postgres<->OpenSearch consistency report
# below — `speaker_profile.embedding_count` is a Postgres number describing data that
# lives only in OpenSearch, so a restore of one without the other leaves rows claiming
# embeddings that do not exist.
#
# $1 exec_prefix
# $2 index_base (optional)
os_speaker_profile_doc_count() {
    local exec_prefix="$1"
    local index_base="${2:-${OPENSEARCH_SPEAKER_INDEX:-speakers}}"

    local body='{"query":{"term":{"document_type":"profile"}}}'
    local raw
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    raw="$($exec_prefix curl -sf -X POST "http://127.0.0.1:9200/${index_base}/_count" \
        -H 'Content-Type: application/json' -d "$body" 2>/dev/null)" || {
            echo "unknown"
            return 0
        }
    local count
    count="$(echo "$raw" | grep -o '"count":[0-9]*' | head -1 | cut -d: -f2 || true)"
    echo "${count:-unknown}"
}

# Report whether Postgres and OpenSearch agree about voiceprints, and say plainly when
# they do not. Never fails the caller — it is a diagnostic, and the authoritative gate is
# os_verify_speaker_restore above.
#
# $1 pg_exec_prefix
# $2 db_user
# $3 db_name
# $4 os_exec_prefix
report_voiceprint_consistency() {
    local pg_exec_prefix="$1"
    local db_user="$2"
    local db_name="$3"
    local os_exec_prefix="$4"

    local claiming
    # shellcheck disable=SC2086 # the exec prefix is a pre-split command word list (`docker compose exec -T postgres`) that must split here
    claiming="$($pg_exec_prefix psql -tA -U "$db_user" "$db_name" -c \
        "SELECT count(*) FROM speaker_profile WHERE COALESCE(embedding_count, 0) > 0;" 2>/dev/null | tr -d '[:space:]')"
    claiming="${claiming:-unknown}"

    local present
    present="$(os_speaker_profile_doc_count "$os_exec_prefix")"

    echo "🗣️  Voiceprint consistency: $claiming speaker_profile row(s) claim embeddings; OpenSearch holds $present profile document(s)."
    if [ "$claiming" != "unknown" ] && [ "$present" != "unknown" ] && [ "$claiming" != "$present" ]; then
        echo "   ⚠️  These disagree. Rows claiming an embedding that OpenSearch does not hold will never"
        echo "       match a speaker — the profile looks trained in the UI and behaves as if it is not."
        echo "       Restore the matching *${VOICEPRINT_SUFFIX} artifact, or re-run speaker identification."
    fi
}
