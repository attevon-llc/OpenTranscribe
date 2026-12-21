#!/bin/bash
# One measured record per deployment footprint (plan 05 "FP-5"), written by Scenario A and read
# by the rehearsal stage. Sourced, never run on its own.
#
# A record is one tab-separated line under a header:
#   footprint  containers  idle_mem_mb  clip_seconds  commit
# `containers` and `idle_mem_mb` are read from docker after the test clip has been transcribed;
# `clip_seconds` is the time from the first upload to the last completed transcript.
#
#   fpr_clip_start <root>                  mark the moment the clip is uploaded
#   fpr_clip_stop <root>                   store the elapsed seconds under <root>
#   fpr_write_record <file> <footprint> <commit> <root> [project]
#                                          append this run's record to <file>; project defaults
#                                          to GR_SCENARIO_PROJECT (a namespaced scenario runs under
#                                          its own compose project), else the stock `opentranscribe`
#   fpr_outcome <file> <footprint> <commit>
#                                          print `pass<TAB>detail` or `fail<TAB>reason`; a footprint
#                                          with no record for the commit is a fail, never a pass
#   fpr_publish <file> <dest>              install a round's records where the docs generator reads them
#                                          (the `_generated` folder of the operations docs)
#   fpr_publish_round <file> <repo root>   publish and regenerate the page; in a pipeline run, print
#                                          the command instead (fpr_publish_command <file>)
#   fpr_assert_docs <footprint> <image> <docs port>
#                                          assert the docs service as the footprint lays it out
#                                          (needs scripts/lib/footprint.sh, assertions.sh and
#                                          sc_container sourced by the caller)
#
# Bash 3.2 compatible on purpose: nothing here needs a newer shell.

FPR_HEADER=$'footprint\tcontainers\tidle_mem_mb\tclip_seconds\tcommit'

fpr_clip_start() { date +%s >"$1/.footprint-clip-start"; }

fpr_clip_stop() {
    local root="$1" t0
    t0="$(cat "$root/.footprint-clip-start" 2>/dev/null)" || return 0
    echo $(($(date +%s) - t0)) >"$root/footprint-clip-seconds"
}

# Sum of `docker stats` MemUsage lines on stdin, in MiB (KiB/MiB/GiB suffixes).
fpr_sum_mb() {
    awk '
    { v = $1; u = v; sub(/^[0-9.]+/, "", u); sub(/[A-Za-z]+$/, "", v)
      if (u == "GiB") v *= 1024; else if (u == "KiB") v /= 1024; else if (u == "B") v /= 1048576
      s += v }
    END { printf "%d\n", s }'
}

fpr_write_record() {
    local file="$1" name="$2" commit="$3" root="$4" project="${5:-${GR_SCENARIO_PROJECT:-opentranscribe}}" ids count mem clip
    ids="$(docker ps -q --filter "label=com.docker.compose.project=${project}")"
    count="$(printf '%s\n' "$ids" | grep -c . || true)"
    mem="$(printf '%s\n' "$ids" | xargs -r docker stats --no-stream --format '{{.MemUsage}}' 2>/dev/null | fpr_sum_mb)" || mem=unmeasured
    clip="$(cat "$root/footprint-clip-seconds" 2>/dev/null || echo unmeasured)"
    [ -s "$file" ] || printf '%s\n' "$FPR_HEADER" >"$file"
    printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$count" "$mem" "$clip" "$commit" >>"$file"
}

fpr_publish() {
    local file="$1" dest="$2"
    [ -s "$file" ] || {
        echo "fpr_publish: no footprint records at $file" >&2; return 1
    }
    mkdir -p "$(dirname "$dest")" && cp "$file" "$dest"
}

# The command that lands a round's records on the docs page: install them where the generator
# reads them, then regenerate the page. Run from the repository root.
fpr_publish_command() {
    printf 'mkdir -p %q && cp %q %q && backend/venv/bin/python scripts/build/generate-footprints-page.py\n' \
        docs-site/docs/operations/_generated "$1" docs-site/docs/operations/_generated/footprints.tsv
}

# Inside a pipeline run (OT_PIPELINE_RUN_ID set) the scheduler fails any leg after which the checkout
# changed, so the records stay in the git-ignored release state and only the command is printed, to
# run as a bookkeeping commit after the round. The verdict's gates never depend on this step.
fpr_publish_round() {
    local file="$1" root="$2"
    if [ -n "${OT_PIPELINE_RUN_ID:-}" ]; then
        echo "rehearse: pipeline run ${OT_PIPELINE_RUN_ID}: the footprint records stay at $file; after the round, publish them from the repository root with:"
        echo "  $(fpr_publish_command "$file")"
        return 0
    fi
    fpr_publish "$file" "$root/docs-site/docs/operations/_generated/footprints.tsv" &&
        "$root/backend/venv/bin/python" "$root/scripts/build/generate-footprints-page.py" ||
        echo "rehearse: could not publish the footprint records to the docs page" >&2
}

# The `docs` column of deploy/footprints.tsv is the docs replica count (tiny runs none). With one or
# more, the docs container runs <image> and /docs/ answers 200 on <docs port>; with none, no docs
# container may run. A footprint the data file cannot answer for is a FAIL, never a skip.
fpr_assert_docs() {
    local name="${1:-standard}" image="$2" port="$3" replicas running code
    if ! replicas="$(footprint_value "$name" docs)" || ! [ "$replicas" -ge 0 ] 2>/dev/null; then
        as_record FAIL "docs service matches footprint $name" "no docs replica count for it in deploy/footprints.tsv"
        return 0
    fi
    # A failed inspect still writes an empty line to stdout, so the fallback replaces the output.
    running="$(docker inspect "$(sc_container docs)" --format '{{.Config.Image}}' 2>/dev/null)" || running="<not running>"
    if [ "$replicas" -eq 0 ]; then
        as_assert_eq "no docs container runs (footprint $name sets docs=0)" "<not running>" "$running"
        return 0
    fi
    as_assert_eq "docs container runs the version under test" "$image" "$running"
    if code=$(curl -o /dev/null -s -w '%{http_code}' --max-time 15 "http://localhost:${port}/docs/"); then
        as_assert_http "docs site serves /docs/" 200 "$code"
    else
        as_record FAIL "docs site serves /docs/" "curl failed against http://localhost:${port}/docs/"
    fi
}

fpr_outcome() {
    local file="$1" name="$2" commit="$3" line
    [ -s "$file" ] || {
        printf 'fail\tno footprint records at %s\n' "$file"; return
    }
    line="$(awk -F '\t' -v n="$name" -v c="$commit" \
        'NR > 1 && $1 == n && $5 == c { l = $0 } END { print l }' "$file")"
    if [ -z "$line" ]; then
        printf 'fail\tno record for footprint %s at commit %s\n' "$name" "$commit"
        return
    fi
    printf '%s\n' "$line" | awk -F '\t' '{
        if ($2 + 0 < 1) { printf "fail\t%s: no container was running\n", $1; exit }
        printf "pass\t%s: %s containers, %s MB idle, clip %s s\n", $1, $2, $3, $4 }'
}
