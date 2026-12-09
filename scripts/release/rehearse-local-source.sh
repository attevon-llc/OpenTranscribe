#!/bin/bash
# Sourced by scripts/release/65-rehearse.sh: rehearse from the LOCAL commit, nothing pushed.
#
# Scenarios A and C install through setup-opentranscribe.sh and B upgrades through
# opentranscribe.sh update-full; both DOWNLOAD every release-manifest.txt file from
# <raw base>/<branch>/. The default base is raw.githubusercontent.com, so a rehearsal needed the
# branch pushed and origin equal to HEAD, which collides with the owner rule "no pushes until the
# release works". With RELEASE_REHEARSE_SOURCE=local the files come from a short-lived HTTP server
# on a free loopback port that serves `git archive HEAD` of exactly those paths, and the scripts
# are pointed at it through OPENTRANSCRIBE_RAW_BASE (the seam both scripts read; unset for every
# real install). OPENTRANSCRIBE_RELEASE_ASSET_BASE points at the same server, where no signed
# metadata exists, so the signature check takes its unsigned path for this one ref
# (OPENTRANSCRIBE_ALLOW_UNSIGNED, set by 65-rehearse.sh) without asking GitHub.
#
# "origin matches local" becomes "served equals HEAD": every served file is compared with
# `git show HEAD:<path>` before a scenario runs. The tree must have no uncommitted tracked
# changes, because the ledger records the rehearsal against HEAD.
#
# Server: Python's http.server (https://docs.python.org/3/library/http.server.html), bound to
# 127.0.0.1 only, stopped by rls_stop from the caller's EXIT trap (a plain TERM to the one pid this
# file started; never pkill, never -9).
#
# rls_start <version> <branch>   archive, serve, export the bases, verify; 0 ok, 1 with a reason
# rls_verify <branch>            every served manifest file equals HEAD's bytes
# rls_stop                       stop the server this file started (idempotent)

RLS_PID=""
RLS_ROOT=""

# The manifest's paths at HEAD (comments and blanks skipped; first tab field), plus the manifest.
rls_manifest_paths() {
    local line path
    echo "release-manifest.txt"
    while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in '' | '#'*) continue ;; esac
        path="$(printf '%s' "$line" | cut -f1 | tr -d '[:space:]')"
        [[ -n "$path" ]] && echo "$path"
    done < <(git -C "$REPO_ROOT" show HEAD:release-manifest.txt)
}

rls_free_port() {
    python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}

rls_verify() {
    local branch="$1" path want have bad=0 count=0
    while IFS= read -r path; do
        # A path HEAD does not have is one the installer would fail on too: report, do not skip.
        want="$(git -C "$REPO_ROOT" show "HEAD:${path}" 2>/dev/null | sha256sum | cut -d' ' -f1)"
        have="$(curl -fsS --max-time 10 "${OPENTRANSCRIBE_RAW_BASE}/${branch}/${path}" 2>/dev/null | sha256sum | cut -d' ' -f1)"
        count=$((count + 1))
        if [[ "$want" != "$have" ]]; then
            echo "served ${path} differs from HEAD" >&2
            bad=1
        fi
    done < <(rls_manifest_paths)
    ((count > 0)) || {
        echo "release-manifest.txt at HEAD lists nothing" >&2
        return 1
    }
    ((bad == 0)) || return 1
    echo "served ${count} file(s), each equal to HEAD $(git -C "$REPO_ROOT" rev-parse --short HEAD)" >&2
}

rls_start() {
    local version="$1" branch="$2" port base paths=()
    if [[ -n "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=no)" ]]; then
        echo "uncommitted tracked changes: the rehearsal is recorded against HEAD, so commit first" >&2
        return 1
    fi
    RLS_ROOT="$REPO_ROOT/.release/${version}/rehearse-src"
    rm -rf "$RLS_ROOT"
    mkdir -p "$RLS_ROOT/$branch"
    mapfile -t paths < <(rls_manifest_paths)
    # Only paths HEAD has; a missing one then fails rls_verify by name.
    local present=() p
    for p in "${paths[@]}"; do
        git -C "$REPO_ROOT" cat-file -e "HEAD:$p" 2>/dev/null && present+=("$p")
    done
    git -C "$REPO_ROOT" archive --format=tar HEAD -- "${present[@]}" | tar -x -C "$RLS_ROOT/$branch" || {
        echo "git archive HEAD of the manifest files failed" >&2
        return 1
    }
    port="$(rls_free_port)" || return 1
    python3 -m http.server "$port" --bind 127.0.0.1 --directory "$RLS_ROOT" \
        >"$RLS_ROOT.log" 2>&1 &
    RLS_PID=$!
    base="http://127.0.0.1:${port}"
    # curl's own bounded retry (10 tries, 1 s apart) for the one process this function just started.
    if ! curl -fsS --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
        "${base}/${branch}/release-manifest.txt" -o /dev/null; then
        echo "the local file server on ${base} did not answer (log: $RLS_ROOT.log)" >&2
        rls_stop
        return 1
    fi
    export OPENTRANSCRIBE_RAW_BASE="$base"
    export OPENTRANSCRIBE_RELEASE_ASSET_BASE="${base}/no-release-assets/${branch}"
    rls_verify "$branch" || {
        rls_stop
        return 1
    }
}

rls_stop() {
    [[ -n "$RLS_PID" ]] || return 0
    kill "$RLS_PID" 2>/dev/null || true
    wait "$RLS_PID" 2>/dev/null || true
    RLS_PID=""
}
