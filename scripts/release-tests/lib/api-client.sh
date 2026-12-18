#!/bin/bash
# Thin curl wrappers around the OpenTranscribe REST API.
#
# All functions assume:
#   API_BASE              e.g. http://localhost:6174/api
#   API_TOKEN             JWT (set after ac_login)
#   API_TIMEOUT           connect timeout, default 10 s
#
# These helpers print structured progress to stderr and parsed JSON to stdout
# so they can be composed in `var=$(ac_func ...)` style.

set -euo pipefail

: "${API_TIMEOUT:=10}"

ac_log() { echo -e "\033[0;34m[api]\033[0m $*" >&2; }
ac_warn() { echo -e "\033[1;33m[api]\033[0m $*" >&2; }
ac_die() {
    echo -e "\033[0;31m[api] FATAL:\033[0m $*" >&2; exit 1
}

ac_curl() {
    # Wrapper that always sets sensible defaults and the auth header if present.
    local args=(--silent --show-error --fail-with-body --max-time 60 --connect-timeout "$API_TIMEOUT")
    if [[ -n "${API_TOKEN:-}" ]]; then
        args+=(-H "Authorization: Bearer $API_TOKEN")
    fi
    curl "${args[@]}" "$@"
}

ac_wait_for_health() {
    # Poll the backend /health endpoint until 200 or timeout (default 15 minutes).
    # /health lives at the server root (e.g. http://localhost:5174/health),
    # not under /api/, so we strip the /api suffix from API_BASE.
    local timeout="${1:-900}"
    local deadline=$(($(date +%s) + timeout))
    local health_url="${API_BASE%/api}/health"
    ac_log "waiting up to ${timeout}s for $health_url"
    while (($(date +%s) < deadline)); do
        if curl -fsS --max-time 5 "$health_url" >/dev/null 2>&1; then
            ac_log "backend healthy"
            return 0
        fi
        sleep 5
    done
    ac_die "backend never reached healthy state within ${timeout}s"
}

ac_wait_for_frontend() {
    # Poll a frontend URL until it answers with ANY http status (not a
    # connection failure) or timeout (default 15 minutes, matching
    # ac_wait_for_health's ceiling). Nothing else in this harness waits for
    # the frontend container specifically before checking it (issue #618) —
    # unlike the backend, whose /health readiness is awaited via
    # ac_wait_for_health before any of its endpoints are probed.
    #
    # curl exits non-zero on a connection failure (e.g. exit 7, container not
    # listening yet) as opposed to just a non-2xx HTTP status, so this loop
    # treats "curl succeeded at all" as readiness and leaves judging the
    # actual status code to the caller's own assertion. Deliberately NOT
    # fatal on timeout (unlike ac_wait_for_health): the caller guards its own
    # curl/as_assert_http so an unready frontend is recorded as a FAIL, not a
    # script-ending crash.
    local url="$1"
    local timeout="${2:-900}"
    local deadline=$(($(date +%s) + timeout))
    ac_log "waiting up to ${timeout}s for $url to answer"
    while (($(date +%s) < deadline)); do
        if curl -o /dev/null -s --max-time 5 "$url" 2>/dev/null; then
            ac_log "frontend reachable"
            return 0
        fi
        sleep 5
    done
    ac_warn "frontend never answered within ${timeout}s"
    return 1
}

ac_login() {
    local email="$1"
    local password="$2"
    ac_log "logging in $email"
    local body
    body=$(curl -fsS -X POST "$API_BASE/auth/login" \
        -d "username=${email}&password=${password}")
    API_TOKEN=$(echo "$body" | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
    export API_TOKEN
    [[ -n "$API_TOKEN" ]] || ac_die "login failed: no access_token in response"
    ac_log "login OK (token len $(echo -n "$API_TOKEN" | wc -c))"
}

ac_upload_file() {
    # POST /api/files (multipart/form-data) — uploads a local media file
    # for transcription. Echoes the new media_file uuid.
    #
    # The backend validates content_type, so we set an explicit MIME type from
    # the file extension instead of relying on curl's autodetection (which often
    # uses application/octet-stream and gets rejected).
    local path="$1"
    [[ -f "$path" ]] || ac_die "file not found: $path"
    local mime
    case "${path##*.}" in
        mp3 | MP3) mime="audio/mpeg" ;;
        m4a | M4A) mime="audio/mp4" ;;
        wav | WAV) mime="audio/wav" ;;
        flac | FLAC) mime="audio/flac" ;;
        ogg | oga | OGG) mime="audio/ogg" ;;
        opus | OPUS) mime="audio/opus" ;;
        mp4 | MP4) mime="video/mp4" ;;
        m4v | M4V) mime="video/mp4" ;;
        mov | MOV) mime="video/quicktime" ;;
        webm | WEBM) mime="video/webm" ;;
        mkv | MKV) mime="video/x-matroska" ;;
        *) mime="application/octet-stream" ;;
    esac
    ac_log "uploading file: $path (type=$mime)"
    local body
    body=$(ac_curl -X POST "$API_BASE/files" \
        -F "file=@${path};type=${mime}")
    echo "$body" | python3 -c '
import sys, json
d = json.load(sys.stdin)
if isinstance(d, dict):
    for key in ("uuid", "file_uuid", "id"):
        if key in d:
            print(d[key]); sys.exit(0)
    if "file" in d and isinstance(d["file"], dict):
        for key in ("uuid", "file_uuid", "id"):
            if key in d["file"]:
                print(d["file"][key]); sys.exit(0)
sys.exit("could not extract file uuid: " + json.dumps(d)[:200])
'
}

# Dump everything needed to diagnose a failed pipeline run BEFORE the caller
# dies and the harness tears the stack down.
#
# This exists because it was missing. A rehearsal failed with nothing in the
# report but "file <uuid> ended in status=error"; the actual cause — an nltk
# pathsec violation on a hardlinked model cache — lived only in a database
# column and a worker log, both destroyed by the cleanup that followed. A
# failure you cannot diagnose after the fact costs a full re-run to learn
# anything at all, so the diagnosis is captured at the moment of failure.
ac_dump_failure_diagnostics() {
    local file_uuid="$1"

    ac_warn "──────── failure diagnostics for $file_uuid ────────"

    # 1. The API's own view of the record. Print every field whose name hints
    #    at an error rather than guessing one key: the column has been renamed
    #    before (error_message -> last_error_message).
    local body
    body=$(ac_curl "$API_BASE/files/$file_uuid" 2>/dev/null || echo "")
    if [[ -n "$body" ]]; then
        echo "$body" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception as exc:  # noqa: BLE001 - diagnostics must never mask the real failure
    print("  (could not parse file record: %s)" % exc); sys.exit(0)
if isinstance(d, dict) and "file" in d and isinstance(d["file"], dict):
    d = d["file"]
interesting = [k for k in d if any(t in k.lower() for t in ("error", "status", "message", "detail"))]
for k in sorted(interesting):
    v = d.get(k)
    if v not in (None, "", []):
        print("  %-26s %s" % (k, str(v)[:700]))
' 2>/dev/null || ac_warn "  (could not read file record)"
    else
        ac_warn "  (API did not return the file record)"
    fi

    # 2. Worker logs. The pipeline spans several queues, so tail EVERY running worker, the API
    #    and the mock providers rather than a fixed list: the lite scenario's cloud ASR step
    #    failed on 2026-12-02 and its worker was not in the old list, so the one dump that
    #    exists showed nothing about it. The name list is read whole and filtered after, never
    #    `| grep -q` (SIGPIPE under `set -euo pipefail`; scripts/CLAUDE.md's
    #    ac_dump_failure_diagnostics note).
    local c names
    names="$(docker ps --format '{{.Names}}' 2>/dev/null || true)"
    while IFS= read -r c; do
        [[ -n "$c" ]] || continue
        ac_warn "  ── last 40 log lines: $c"
        docker logs --tail 40 "$c" 2>&1 | sed 's/^/    /' || true
    done < <(grep -E '^opentranscribe-(celery-[a-z0-9-]+|backend|mock-[a-z0-9-]+)$' <<<"$names" | sort || true)
    ac_warn "──────── end diagnostics ────────"
}

# ac_diar_engine_verdict FILE_UUID [WORKER_CONTAINER] [SINCE]
#
# Answers "which engine actually diarized THIS file?" — a question
# `ac_wait_for_file_status` returning "completed" cannot answer. The
# fallback from the native sidecar to in-process PyAnnote is SILENT BY
# DESIGN (diarizer_native.py / model_manager.py log one warning line and
# carry on), so a rehearsal that only checks the upload's final status can
# pass on a stack whose diarizer is dead (issue #670).
#
# Primary source (issue #706): `media_file.diarization_provider`, wired onto
# the wire via GET /api/files/{uuid}. It is per-file and survives log
# rotation/worker restarts — the two defects the old log-grep
# implementation had no answer for. Vocabulary is `native` | `pyannote` |
# NULL (see the column's own docs: `pyannote` deliberately covers BOTH a
# directly-configured pyannote run and a native run that fell back — both
# mean "PyAnnote served this job").
#
# Falls back to the old worker-log grep ONLY when the column is
# GENUINELY ABSENT from a successfully-parsed response — i.e. an old
# FROM-release stack predating #706, whose API has neither the column nor
# the field at all. That fallback is NOT scoped to FILE_UUID and inherits
# every defect the log-grep approach always had (unrelated hits in the
# time window, no survival across log rotation/restart); it exists purely
# so a genuinely old-schema stack reads as "could not measure" rather than
# a hard failure.
#
# A FAILED REQUEST (curl error, empty body, or a body that fails to parse
# as JSON) is a DIFFERENT condition and is NEVER routed into that
# fallback (issue #707 — it used to be, via a blanket `|| echo ""`, which
# meant a single connection blip or slow backend on a CURRENT stack
# silently downgraded a per-file DB verdict to an unscoped 30-minute log
# grep). It is reported instead as `error:request`, a THIRD source
# alongside `db` and `log` that callers must treat as a hard failure, not
# a pass of any kind — the request simply proves nothing.
#
# Echoes "<verdict>:<source>" where source is "db" (the new, trustworthy
# per-file signal), "log" (the old, unscoped fallback — legitimate only
# for a genuinely old-schema stack), or "request" (the request/response
# itself was unusable — never a verdict about diarization at all):
#   native:db      diarization_provider == "native" for this file
#   engine:db      diarization_provider == "ot-engine/<runtime>": the engine diarized it
#   pyannote:db    diarization_provider == "pyannote" — PyAnnote served it,
#                  directly or via a native fallback
#   none:db        the column exists on the wire and is NULL — diarization
#                  never resolved a provider for this file
#   unknown:db     the column held a value in neither vocabulary entry
#   native:log     legacy fallback — a "native diarization done" line was
#                  seen and no fallback line, somewhere in the window
#   fallback:log   legacy fallback — at least one "falling back to
#                  PyAnnote" line was seen somewhere in the window
#   unknown:log    legacy fallback — worker container up but neither line
#                  appeared in the window
#   absent:none    the column was genuinely absent AND the named worker
#                  container isn't running either — nothing answered
#   error:request  the request failed or the response could not be parsed
#                  as JSON — NOT the same as an old stack lacking the
#                  column; a caller must not treat this as a pass
#
# ⚠️ This function does NOT guarantee a `:log` verdict is free of false
# positives or false negatives — it never did. `native:log`/`fallback:log`/
# `unknown:log` are exactly as unscoped as the log-grep approach always
# was (any job in the time window, not this file). What this function DOES
# guarantee is that a `:log` verdict is only ever produced when the column
# was genuinely absent from a parsed response, never merely because a
# request failed. Whether `*:log` is safe to treat as a pass is a decision
# for the CALLER, who knows whether the stack being measured is expected
# to carry the column — see test-fresh-install.sh/test-upgrade.sh for how
# each of the two current callers makes that call.
#
# Deliberately does NOT prove GPU residency — that is
# scripts/engine/engine-smoke.sh's job (device-memory residency via
# nvidia-smi), and it proves the opposite half of this question: the engine
# process is alive and pinned to the right GPU, not that any job was routed
# to it. Callers that want both should run both.
ac_diar_engine_verdict() {
    local file_uuid="${1:?ac_diar_engine_verdict requires a file uuid}"
    local worker_container="${2:-opentranscribe-celery-worker}"
    local since="${3:-30m}"

    local body="" curl_rc=0
    body=$(ac_curl "$API_BASE/files/$file_uuid" 2>/dev/null) && curl_rc=0 || curl_rc=$?

    if ((curl_rc != 0)) || [[ -z "$body" ]]; then
        # The request itself failed (connection blip, timeout, non-2xx with
        # an empty/suppressed body). This is NOT "the column is absent" —
        # it is "we don't know anything" — so it must never be routed into
        # the old-stack log fallback below.
        echo "error:request"
        return 0
    fi

    # Presence of the KEY, not its value, is what distinguishes an old
    # pre-#706 API (no key at all -> fall back to logs) from a current one
    # reporting a real NULL (diarization never resolved, a legitimate DB
    # verdict). A plain .get() collapses that distinction, so check
    # membership explicitly. A response that isn't valid JSON at all (or
    # isn't a dict once unwrapped) is a parse failure, not an old schema —
    # treat it the same as a failed request.
    local column_status
    column_status=$(python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    print("parse_error"); sys.exit(0)
if isinstance(d, dict) and "file" in d and isinstance(d["file"], dict):
    d = d["file"]
if not isinstance(d, dict):
    print("parse_error"); sys.exit(0)
print("has_column" if "diarization_provider" in d else "no_column")
' <<<"$body" 2>/dev/null || echo "parse_error")

    if [[ "$column_status" == "parse_error" ]]; then
        echo "error:request"
        return 0
    fi

    if [[ "$column_status" == "has_column" ]]; then
        local provider
        provider=$(python3 -c '
import sys, json
d = json.load(sys.stdin)
if isinstance(d, dict) and "file" in d and isinstance(d["file"], dict):
    d = d["file"]
v = d.get("diarization_provider")
print(v if v else "")
' <<<"$body" 2>/dev/null || echo "")
        case "$provider" in
            native) echo "native:db" ;;
            # The engine records its runtime, `ot-engine/<runtime>` (`ot-engine/speakrs`,
            # engine/crates/ot-engine-server/src/diar/health.rs). Unrecognised, it read as
            # unknown:db and failed a file the engine had diarized (rehearsal run 2).
            ot-engine/*) echo "engine:db" ;;
            pyannote) echo "pyannote:db" ;;
            "") echo "none:db" ;;
            *) echo "unknown:db" ;;
        esac
        return 0
    fi

    # column_status == "no_column": the response parsed fine, as a real
    # object, and genuinely has no diarization_provider key at all — an
    # old FROM-release schema/API predating #706. Fall back to the
    # unscoped log grep so a genuinely old-schema stack is measured as
    # best-effort rather than reported as a hard failure.
    # `grep -cx ... -eq 0`, never `! ... | grep -qx` — same SIGPIPE + pipefail inversion as
    # above. Here it costs a MEASUREMENT: a running worker read as absent returns
    # "absent:none", so the diarization-engine verdict is recorded as undeterminable for a
    # stack that could have been measured.
    if [ "$(docker ps --format '{{.Names}}' 2>/dev/null | grep -cx "$worker_container")" -eq 0 ]; then
        echo "absent:none"
        return 0
    fi

    local logs native_hits fallback_hits
    logs=$(docker logs --since "$since" "$worker_container" 2>&1 || true)
    native_hits=$(grep -c 'native diarization done in' <<<"$logs" || true)
    fallback_hits=$(grep -c 'falling back to PyAnnote' <<<"$logs" || true)

    if ((fallback_hits > 0)); then
        echo "fallback:log"
    elif ((native_hits > 0)); then
        echo "native:log"
    else
        echo "unknown:log"
    fi
}

# ac_find_test_video DIR MAX_SIZE -- the first (sorted) video in DIR under MAX_SIZE (a `find -size`
# value such as 100M); empty when there is none. The rehearsal media includes one video so the
# thumbnail path runs (provision-test-media.sh); a scenario that does not upload it cannot judge
# fc_check_thumbnail.
ac_find_test_video() {
    local found
    found="$(find "$1" -maxdepth 1 -type f \
        \( -iname "*.mp4" -o -iname "*.mov" -o -iname "*.webm" -o -iname "*.mkv" -o -iname "*.m4v" \) \
        -size "-$2" 2>/dev/null | sort)" || found=""
    echo "${found%%$'\n'*}"
}

# ac_upload_test_video TIMEOUT_S WHERE -- upload the rehearsal video and wait for it to complete,
# RECORDING the outcome (a missing video is a FAIL, never a skip: without one fc_check_thumbnail
# has nothing to judge). WHERE names the stack in the labels ("upgraded stack"). Always returns 0.
ac_upload_test_video() {
    local timeout="$1" where="$2" video fid
    video="$(ac_find_test_video "${TEST_MEDIA_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-media}" "${TEST_MEDIA_MAX_SIZE:-100M}")"
    if [[ -z "$video" ]]; then
        as_record FAIL "video upload ($where)" "no video in TEST_MEDIA_DIR (run provision-test-media.sh)"
    elif ! fid=$(ac_upload_file "$video"); then
        as_record FAIL "video upload accepted ($where)" "$(basename "$video")"
    elif ac_wait_for_file_status "$fid" "$timeout"; then
        as_record PASS "video transcription completed ($where)" "$fid"
    else
        as_record FAIL "video transcription completed ($where)" "file $fid not completed within ${timeout}s"
    fi
    return 0
}

ac_wait_for_file_status() {
    # Poll /api/files/<uuid> until status == completed (or error/timeout).
    local file_uuid="$1"
    local timeout="${2:-1800}"
    local deadline=$(($(date +%s) + timeout))
    local status=""
    while (($(date +%s) < deadline)); do
        status=$(ac_curl "$API_BASE/files/$file_uuid" 2>/dev/null |
            python3 -c 'import sys,json; print(json.load(sys.stdin).get("status",""))' 2>/dev/null || echo "")
        case "$status" in
            completed)
                ac_log "file $file_uuid reached status=completed"
                return 0
                ;;
            error | failed)
                ac_dump_failure_diagnostics "$file_uuid"
                ac_die "file $file_uuid ended in status=$status"
                ;;
        esac
        ac_log "  file $file_uuid status=${status:-<unknown>} (waiting)"
        sleep 10
    done
    ac_dump_failure_diagnostics "$file_uuid"
    ac_die "file $file_uuid never reached completed status within ${timeout}s"
}

ac_get_segments() {
    # Returns transcript segments JSON for a file (uuid).
    # IMPORTANT: /content returns the raw audio file body, NOT JSON. The
    # canonical transcript endpoint is /segments.
    ac_curl "$API_BASE/files/$1/segments"
}

# Backward-compat alias
ac_get_transcript() { ac_get_segments "$@"; }

# How many transcript segments does this file have? Echoes an integer (0 on any
# failure, so callers can compare numerically without guarding).
#
# This exists because the response shape is not obvious and each caller that
# re-derived it got it slightly wrong. The endpoint returns
# {"transcript_segments": [...]}, but a hand-written parser reaches for
# "segments" — which yields 0 for a file that has plenty, i.e. a FAILING
# assertion on a working system. That is the worst kind of test bug: it accuses
# the product. It cost a full upgrade-scenario run to diagnose.
#
# One parser, used by every scenario.
ac_segment_count() {
    ac_get_segments "$1" 2>/dev/null | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception:
    print(0); sys.exit()
if isinstance(d, list):
    print(len(d))
else:
    segs = (d.get("transcript_segments") or d.get("segments")
            or d.get("results") or [])
    print(len(segs))
' 2>/dev/null || echo 0
}

ac_list_files() {
    ac_curl "$API_BASE/files"
}

ac_search() {
    # GET /api/search?q=<term>&page=1&page_size=10
    local q="$1"
    ac_curl --get "$API_BASE/search" \
        --data-urlencode "q=$q" \
        --data-urlencode "page=1" \
        --data-urlencode "page_size=10"
}

# ac_create_asr_config PROVIDER BASE_URL API_KEY [NAME]
#
# POST /api/... registers a cloud ASR provider config, then activates it via
# POST /asr-settings/set-active (config_uuid) — mirrors the two-step sequence
# backend/tests/fixtures/mock_asr.py's register_mock_gladia_asr_config uses
# against the real API (see backend/tests/integration/
# test_lite_mode_mocked_providers.py, Phase 3). model_name is a required
# field on UserASRSettingsCreate (backend/app/schemas/asr_settings.py) —
# omitting it 422s. Echoes the new config's uuid.
ac_create_asr_config() {
    local provider="$1" base_url="$2" api_key="$3"
    local name="${4:-release-test-${provider}-$(date +%s)}"
    ac_log "creating ASR config: provider=$provider base_url=$base_url"
    # Idempotent: a same-named config from a prior (interrupted or --force'd)
    # run of this phase 409s on create otherwise, since name is unique per
    # user. Delete-if-exists first so a re-run never needs manual cleanup.
    local existing_uuid
    existing_uuid=$(ac_curl "$API_BASE/asr-settings" 2>/dev/null |
        python3 -c "
import sys, json
name = sys.argv[1]
for c in json.load(sys.stdin).get('configs', []):
    if c.get('name') == name:
        print(c['uuid']); break
" "$name" 2>/dev/null || true)
    if [[ -n "$existing_uuid" ]]; then
        ac_log "deleting pre-existing ASR config '$name' ($existing_uuid) before recreating"
        ac_curl -X DELETE "$API_BASE/asr-settings/config/$existing_uuid" >/dev/null 2>&1 || true
    fi
    local payload
    payload=$(python3 -c '
import json, sys
print(json.dumps({
    "name": sys.argv[1],
    "provider": sys.argv[2],
    "model_name": "default",
    "base_url": sys.argv[3],
    "api_key": sys.argv[4],
}))
' "$name" "$provider" "$base_url" "$api_key")
    local body config_uuid
    body=$(ac_curl -X POST "$API_BASE/asr-settings" \
        -H "Content-Type: application/json" \
        -d "$payload") || ac_die "ASR config creation failed"
    config_uuid=$(echo "$body" | python3 -c 'import sys,json; print(json.load(sys.stdin)["uuid"])')
    ac_curl -X POST "$API_BASE/asr-settings/set-active" \
        -H "Content-Type: application/json" \
        -d "{\"config_uuid\": \"$config_uuid\"}" >/dev/null || ac_die "ASR config activation failed"
    echo "$config_uuid"
}

# ac_create_llm_config PROVIDER MODEL_NAME BASE_URL API_KEY [NAME]
#
# Mirrors the POST /api/llm-settings payload validated in
# test_lite_mode_mocked_providers.py's TestMockedAsrPlusMockedLlm — provider
# "custom" pointed at the mock-llm OpenAI-compatible server. Then activates
# it via POST /llm-settings/set-active (configuration_id — this endpoint's
# field name, per schemas/llm_settings.py's SetActiveConfigRequest, differs
# from the ASR endpoint's config_uuid). Echoes the new config's uuid.
ac_create_llm_config() {
    local provider="$1" model_name="$2" base_url="$3" api_key="$4"
    local name="${5:-release-test-${provider}-$(date +%s)}"
    ac_log "creating LLM config: provider=$provider model=$model_name base_url=$base_url"
    # Idempotent, same reason as ac_create_asr_config: a same-named config
    # from a prior run 409s on create otherwise.
    local existing_uuid
    existing_uuid=$(ac_curl "$API_BASE/llm-settings" 2>/dev/null |
        python3 -c "
import sys, json
name = sys.argv[1]
for c in json.load(sys.stdin).get('configurations', []):
    if c.get('name') == name:
        print(c['uuid']); break
" "$name" 2>/dev/null || true)
    if [[ -n "$existing_uuid" ]]; then
        ac_log "deleting pre-existing LLM config '$name' ($existing_uuid) before recreating"
        ac_curl -X DELETE "$API_BASE/llm-settings/config/$existing_uuid" >/dev/null 2>&1 || true
    fi
    local payload
    payload=$(python3 -c '
import json, sys
print(json.dumps({
    "name": sys.argv[1],
    "provider": sys.argv[2],
    "model_name": sys.argv[3],
    "base_url": sys.argv[4],
    "api_key": sys.argv[5],
}))
' "$name" "$provider" "$model_name" "$base_url" "$api_key")
    local body config_uuid
    body=$(ac_curl -X POST "$API_BASE/llm-settings" \
        -H "Content-Type: application/json" \
        -d "$payload") || ac_die "LLM config creation failed"
    config_uuid=$(echo "$body" | python3 -c 'import sys,json; print(json.load(sys.stdin)["uuid"])')
    ac_curl -X POST "$API_BASE/llm-settings/set-active" \
        -H "Content-Type: application/json" \
        -d "{\"configuration_id\": \"$config_uuid\"}" >/dev/null || ac_die "LLM config activation failed"
    echo "$config_uuid"
}

# ac_chat_completion LLM_CONFIG_UUID FILE_UUID QUESTION
#
# Creates a scoped conversation pinned to llm_config_uuid, sends one message,
# and parses the SSE response stream via lib/parse-chat-sse.py. Mirrors the
# parsing done inline in test_lite_mode_mocked_providers.py's
# test_chat_summary_has_non_empty_grounded_content: `event: delta` frames
# carry {"content"|"text": ...} chunks concatenated into the answer,
# `event: sources` carries {"citations": [...]}.
#
# GH #595: an `event: error` frame (the LLM call was blocked — e.g. by the SSRF
# guard refusing a private-network endpoint — or otherwise failed) used to be
# silently dropped by this parser, so a *correctly refused* request and a
# genuinely empty answer were indistinguishable. The parser captures `error`
# frames too, so a blocked call reads as "blocked", not "empty".
#
# GH #611: this used to print three newline-separated records (answer,
# citation count, error code) and rely on the caller reading them back with
# `sed -n '1p'/'2p'/'3p'`. The answer is markdown from an LLM and routinely
# spans several lines (see mock-llm-server.py's REPLY_TEMPLATE), so a
# positional read of "line 3" landed inside the answer text itself and was
# misreported as an error frame — a newline-delimited "record" scheme cannot
# represent multi-line content. `parse-chat-sse.py` instead emits ONE line of
# JSON (`{"answer", "citations", "error"}`); json.dumps escapes embedded
# newlines, so the answer cannot forge a record boundary no matter its shape.
#
# Deletes the conversation on return (best-effort). Prints ONE line of JSON
# to stdout: `{"answer": "...", "citations": <int>, "error": "..."}`. `error`
# is the empty string when no `event: error` frame arrived. Use `ac_json_field`
# to read a key out of it.
ac_chat_completion() {
    local llm_config_uuid="$1" file_uuid="$2" question="$3"
    local csrf_token="${API_CSRF_TOKEN:-}"
    [[ -n "$csrf_token" ]] || ac_die "ac_chat_completion requires API_CSRF_TOKEN (cookie-session CSRF header) to be set"

    local conv_payload conv_body conversation_uuid
    conv_payload=$(python3 -c '
import json, sys
print(json.dumps({
    "title": "release-test chat",
    "llm_config_uuid": sys.argv[1],
    "scope": {"file_uuids": [sys.argv[2]], "collection_uuids": [], "tag_names": [], "speakers": []},
}))
' "$llm_config_uuid" "$file_uuid")
    conv_body=$(ac_curl -X POST "$API_BASE/chat/conversations" \
        -H "Content-Type: application/json" \
        -H "X-CSRF-Token: $csrf_token" \
        -d "$conv_payload") || ac_die "chat conversation creation failed"
    conversation_uuid=$(echo "$conv_body" | python3 -c 'import sys,json; print(json.load(sys.stdin)["uuid"])')

    local msg_payload
    msg_payload=$(python3 -c 'import json,sys; print(json.dumps({"content": sys.argv[1]}))' "$question")

    # requests-style SSE parsing: `event:` lines set the frame type, `data:`
    # lines carry its JSON payload, a blank line ends the frame. Relocated to
    # a standalone, unit-tested script (GH #611) — see parse-chat-sse.py's
    # module docstring for why a heredoc parser shipped this bug untested.
    curl -sS --no-buffer -X POST "$API_BASE/chat/conversations/$conversation_uuid/messages" \
        -H "Content-Type: application/json" \
        -H "X-CSRF-Token: $csrf_token" \
        -H "Accept: text/event-stream" \
        -H "Authorization: Bearer ${API_TOKEN:-}" \
        -d "$msg_payload" |
        python3 "$(dirname "${BASH_SOURCE[0]}")/parse-chat-sse.py"

    ac_curl -X DELETE "$API_BASE/chat/conversations/$conversation_uuid" \
        -H "X-CSRF-Token: $csrf_token" >/dev/null 2>&1 || true
}

# ac_json_field JSON KEY
#
# Prints the raw value of KEY from a single JSON object on stdin-less input
# (JSON passed as $1). Empty string when the key is absent, JSON is empty, or
# the input does not parse — never a python traceback into the caller's
# variable. Deliberately stdlib python3, not jq: nothing else in
# release-tests/ requires jq and the rehearsal must run on a bare host.
ac_json_field() {
    local json="$1" key="$2"
    python3 -c '
import json, sys
raw = sys.argv[1]
key = sys.argv[2]
try:
    data = json.loads(raw) if raw.strip() else {}
except json.JSONDecodeError:
    data = {}
value = data.get(key, "") if isinstance(data, dict) else ""
print(value if value is not None else "")
' "$json" "$key"
}

# ── Engine readiness (models verified and loaded) ────────────────────────────────────────
#
# The app registers no OpenSearch ML Commons model since v0.8.0: search embeddings, diarization
# and redaction all come from `ot-engine`. What must be true before a scenario uploads media is
# that the engine reports READY (`ot-engine healthcheck --ready` exits 0 = /readyz 200 = models
# verified and loaded) and that every model set it lists is `verified`.
#
# ENGINE_READY_TIMEOUT_S is the sum of two named parts, not a bare number:
#   ENGINE_SERVING_BUDGET_S  75 = the compose healthcheck's own window for "the process is
#       serving": start_period 30 s + retries 3 x interval 15 s (docker-compose.yml, ot-engine).
#       Past it compose already calls the container unhealthy.
#   ENGINE_LOAD_BUDGET_S    225 = model load after the process serves (cold CUDA kernel cache
#       build on a GPU stack). NOT yet measured on this host: it is set to 3x the serving window
#       as a ceiling and must be replaced by the first wave's measured load time + headroom.
# The poll exits on the first ready probe, so a healthy run pays none of the headroom.
ENGINE_SERVING_BUDGET_S="${ENGINE_SERVING_BUDGET_S:-75}"
ENGINE_LOAD_BUDGET_S="${ENGINE_LOAD_BUDGET_S:-225}"
ENGINE_READY_TIMEOUT_S="${ENGINE_READY_TIMEOUT_S:-$((ENGINE_SERVING_BUDGET_S + ENGINE_LOAD_BUDGET_S))}"
ENGINE_READY_POLL_S="${ENGINE_READY_POLL_S:-5}"

# ac_engine_container
# The running ot-engine container of this rehearsal's compose project ("" if none), found by
# compose labels like every other service container here (the engine has no fixed name).
#
# The project is GR_SCENARIO_PROJECT (lib/scenario-targeting.sh), the one statement of which
# compose project each scenario's stack runs under. Never TEST_PROJECT_NAME: for the fresh-install
# and upgrade scenarios that is only a cleanup LABEL namespace (`ot-reltest-fresh`), while their
# stacks run under the installer's stock `opentranscribe` project. Falling back to it reported
# "container: none" for a running `opentranscribe-ot-engine-1` (rehearsal run 2, A and B).
ac_engine_project() {
    printf '%s' "${GR_SCENARIO_PROJECT:-${COMPOSE_PROJECT_NAME:-opentranscribe}}"
}
ac_engine_container() {
    local names=""
    names=$(docker ps --format '{{.Names}}' \
        --filter "label=com.docker.compose.project=$(ac_engine_project)" \
        --filter 'label=com.docker.compose.service=ot-engine' 2>/dev/null) || names=""
    printf '%s' "${names%%$'\n'*}"
}

# ac_wait_for_engine_ready [TIMEOUT_S]
#
# Poll until the engine is ready, then require every set in `ot-engine models list` to report
# `verified` from `ot-engine models status --set <s>`. Echoes the number of verified sets (0 on
# failure) so the caller can hand it to `as_assert_ge ... 1`: this helper reports, the CALLER
# asserts, so a scenario's REPORT.md names the assertion in its own words.
#
# Returns 0 when ready and every set verified, 1 otherwise. Never fatal: an engine that does not
# come up is a finding to RECORD, not a reason to truncate the phases after it (issues
# #617/#618 — a bare non-zero under `set -e` kills every remaining phase silently).
ac_wait_for_engine_ready() {
    local timeout="${1:-$ENGINE_READY_TIMEOUT_S}"
    local deadline=$(($(date +%s) + timeout))
    local container="" ready=0

    ac_log "waiting up to ${timeout}s for ot-engine to report ready"
    while :; do
        container="$(ac_engine_container)"
        if [[ -n "$container" ]] &&
            docker exec "$container" ot-engine healthcheck --ready >/dev/null 2>&1; then
            ready=1
            break
        fi
        (($(date +%s) < deadline)) || break
        sleep "$ENGINE_READY_POLL_S"
    done

    if ((ready == 0)); then
        ac_warn "ot-engine not ready within ${timeout}s (container: ${container:-none}) — no model set can be served"
        if [[ -z "$container" ]]; then
            # Not running is not the same as absent: name a crashed or restarting engine.
            ac_warn "ot-engine containers of project $(ac_engine_project), any state: $(docker ps -a \
                --filter "label=com.docker.compose.project=$(ac_engine_project)" \
                --filter 'label=com.docker.compose.service=ot-engine' \
                --format '{{.Names}} {{.Status}}' 2>/dev/null | tr '\n' ';')"
        fi
        printf '0'
        return 1
    fi

    local sets set_name verified=0 bad=""
    sets=$(docker exec "$container" ot-engine models list 2>/dev/null) || sets=""
    for set_name in $sets; do
        if [[ "$(docker exec "$container" ot-engine models status --set "$set_name" 2>/dev/null)" == *verified* ]]; then
            verified=$((verified + 1))
        else
            bad="$bad $set_name"
        fi
    done
    if [[ -n "$bad" || "$verified" -eq 0 ]]; then
        ac_warn "ot-engine is ready but model sets are not verified:${bad:- (none listed)}"
        printf '0'
        return 1
    fi

    ac_log "ot-engine ready; ${verified} model set(s) verified"
    printf '%s' "$verified"
}
