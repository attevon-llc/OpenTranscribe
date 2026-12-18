#!/bin/bash
# Sourced by guardrails.sh: stale stock-volume detection, holder reclaim, the probe image and the
# live-data marker checks. Defines functions only; needs guardrails.sh's gr_* logging and variables.

# ─── Stale stock volumes (issue #408) ───────────────────────────────────────
#
# The fresh-install scenario runs under the installer's stock compose project, so
# its Postgres lands in `opentranscribe_postgres_data` — the same name a real
# deployment uses, and one this file refuses to delete. The volume therefore
# survives --cleanup, and the NEXT run generates fresh credentials into a new
# .env while Postgres still holds the previous run's password. The stack then
# fails five minutes later with an unhealthy backend and an opaque
# "password authentication failed", having silently inherited an old database.
#
# So: detect it up front and say so. Removal is opt-in and re-verified, never
# implicit — on a machine whose live deployment uses named volumes, that same
# name IS production.
gr_check_stale_stock_volumes() {
    local proj="${GR_STOCK_PROJECT:-opentranscribe}"
    local found=()
    local vol
    for vol in "${GR_PROTECTED_VOLUMES[@]}"; do
        if docker volume inspect "${proj}_${vol}" >/dev/null 2>&1; then
            found+=("${proj}_${vol}")
        fi
    done
    [[ ${#found[@]} -eq 0 ]] && {
        gr_ok "no stale stock volumes"; return 0
    }

    if [[ "${OT_RELEASE_TEST_RESET_VOLUMES:-}" != "1" ]]; then
        gr_warn "pre-existing stock volumes found:"
        printf '           %s
' "${found[@]}" >&2
        gr_warn "A fresh-install test against these is NOT a fresh install: the"
        gr_warn "database still holds the previous run's credentials, so the"
        gr_warn "backend will fail to authenticate in phase 04."
        gr_die "Re-run with OT_RELEASE_TEST_RESET_VOLUMES=1 to remove them (each is
           re-checked for the .opentranscribe-live-data marker first), or remove
           them by hand after confirming they are not your live deployment."
    fi

    gr_log "OT_RELEASE_TEST_RESET_VOLUMES=1 — verifying each volume is not live data"
    for vol in "${found[@]}"; do
        # Probed from inside a container: the Mountpoint is root-owned, so a
        # host-side test silently reports "no marker" for every volume.
        local marker_rc
        if gr_volume_has_live_marker "$vol"; then marker_rc=0; else marker_rc=$?; fi
        if [[ $marker_rc -ne 1 ]]; then
            gr_die "REFUSING to remove $vol — $(gr_live_marker_reason "$marker_rc").
           If the probe could not run, fix the probe rather than the volume: a
           broken probe refuses every volume and is not evidence about any of them."
        fi
    done
    for vol in "${found[@]}"; do
        # `docker ps -a`, not `docker ps`. A STOPPED container still holds its
        # volume, and this is an ORDERING bug in gr_preflight, not just a missing
        # `-a`: gr_check_container_names runs two lines earlier, finds the stopped
        # colliding containers, and deliberately only WARNS — "the test driver will
        # 'docker rm' them in phase 0". So by contract they are still present right
        # here, holding exactly the volumes this function is about to delete.
        # Observed on the v0.5.0 rehearsal (2026-09-13):
        # Scenario A died with the guessed "(still in use?)" below while the
        # scenario's OWN cleanup removed the very same volume seconds later,
        # because that path removes containers first. The holder is knowable —
        # ask, don't guess.
        local holders
        holders="$(gr_volume_holders "$vol")"
        if [[ -n "$holders" ]]; then
            gr_reclaim_aborted_run_holders "$vol" "$holders"
            holders="$(gr_volume_holders "$vol")"
        fi

        # Captured, never discarded: docker's own message names the blocker, and
        # throwing it away is what left the operator with a parenthesised guess.
        local rm_err
        if rm_err="$(docker volume rm "$vol" 2>&1)"; then
            gr_ok "removed stale volume $vol"
        else
            gr_die "could not remove $vol — docker said: ${rm_err}
           still referenced by: ${holders:-(no container reported by docker)}
           Any container above that is NOT from a previous release test is yours
           to deal with: stop it (./opentr.sh stop for the dev stack), then re-run.
           A release test never removes a container it cannot prove it owns."
        fi
    done
}

# Containers — running OR stopped — that reference VOL. One space-separated line.
gr_volume_holders() {
    local vol="$1" out
    # `|| out=""`, not bare: this file runs under `set -euo pipefail`, so an assignment
    # that discards stderr and lets the failure reach `set -e` aborts the whole phase
    # with no error line and no FAIL -- just a missing rest-of-phase (#617/#618).
    # An unanswerable docker query must read as "no holders known", which the caller
    # already handles: it falls through to `docker volume rm` and reports whatever the
    # daemon says, rather than dying here with nothing printed.
    out="$(docker ps -a --filter "volume=$vol" --format '{{.Names}}' 2>/dev/null | tr '\n' ' ')" || out=""
    printf '%s' "${out% }"
}

# Remove the holders that are provably a PREVIOUS RELEASE TEST's leftovers, and
# only those. The proof is the com.opentranscribe.release-test label, which this
# harness puts on every container it creates (lib/compose-patch.sh) and which
# nothing else on the host wears. A holder without that label is left strictly
# alone and reported by the caller — "it has a stock name" is precisely the
# reasoning that must never authorise a removal here.
#
# `docker stop` then `docker rm`, never `rm -f`: -f is SIGKILL, and a SIGKILLed
# CUDA context has wedged this host's GPU twice (root CLAUDE.md).
gr_reclaim_aborted_run_holders() {
    local vol="$1" holders="$2" c label
    for c in $holders; do
        label="$(docker inspect "$c" \
            --format '{{index .Config.Labels "com.opentranscribe.release-test"}}' \
            2>/dev/null || echo "")"
        if [[ -z "$label" || "$label" == "<no value>" ]]; then
            continue
        fi
        gr_log "reclaiming $c — a previous release test's container (label=$label) holding $vol"
        docker stop "$c" >/dev/null 2>&1 || true
        docker rm "$c" >/dev/null 2>&1 || true
    done
}

# Does this volume carry the live-data marker?
#
# It must be read from INSIDE a container. A volume's Mountpoint is under the
# Docker root (here /mnt/nas/docker/volumes/...), which is root-owned 0755, so
# an unprivileged `[[ -e "$mp/.opentranscribe-live-data" ]]` cannot stat it and
# returns false — indistinguishable from "no marker". The self-test caught this
# doing precisely the wrong thing: it deleted a volume that WAS marked live.
#
# Returns 0 = marker present, 1 = ran cleanly and there is no marker,
# 2 = COULD NOT CHECK. Both 0 and 2 must be treated as "do not delete" — the
# tri-state exists so the caller can say WHICH it was, not so it can relax.
# FAILS CLOSED: the cost of a false positive is a volume left behind; the cost
# of a false negative is data loss.
#
# ⚠️ The image is pinned AND `--platform` is passed, and both halves are
# load-bearing (2026-09-07). This host's multi-arch build work had left an
# `alpine:latest` in the local store that was linux/arm64; on this amd64 host
# `docker run alpine` selected it, `test` died with `exec format error`, and
# docker returned 255. Every volume then read as undetermined, so the rehearsal
# refused all three scenarios at phase 00 and could never proceed. `--platform`
# is what makes it immune to whatever a previous build left behind; the pin
# keeps `:latest` from reintroducing it.
GR_PROBE_IMAGE="${GR_PROBE_IMAGE:-alpine:3.20.9@sha256:a4f4213abb84c497377b8544c81b3564f313746700372ec4fe84653e4fb03805}"

gr_host_platform() {
    local p
    # Explicit `|| p=""` rather than relying on every caller invoking this in a condition
    # context (which is what currently suspends `set -e` for it). Safe-by-call-site is a
    # property the next caller can silently remove.
    p="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null)" || p=""
    [[ -n "$p" && "$p" != "/" ]] && {
        printf '%s\n' "$p"; return 0
    }
    return 1
}

# Run a throwaway command in the pinned probe image with one volume mounted.
#   gr_run_in_probe_image <volume-spec> <cmd> [args...]
# Every caller in this repo goes through here so no second site can reintroduce
# a bare, unpinned, un-platformed `docker run alpine`.
gr_run_in_probe_image() {
    local mount="$1"; shift
    local platform platform_args=()
    if platform="$(gr_host_platform)"; then
        platform_args=(--platform "$platform")
    fi
    docker run --rm "${platform_args[@]}" -v "$mount" "$GR_PROBE_IMAGE" "$@"
}

# ⚠️ `if ...; then rc=0; else rc=$?; fi`, never `cmd; rc=$?`. This file runs under
# `set -e`, where a bare failing simple command ABORTS the script before the next
# line can read `$?` — the "ABORT" half of the pipefail/SIGPIPE class fixed
# elsewhere on this branch. A condition context is what suspends `set -e`, and it
# is the only reason this function can observe a non-zero status at all.
gr_volume_has_live_marker() {
    local vol="$1" rc
    if gr_run_in_probe_image "$vol:/probe:ro" \
        test -e /probe/.opentranscribe-live-data >/dev/null 2>&1; then
        rc=0
    else
        rc=$?
    fi
    case "$rc" in
        0) return 0 ;; # marker present
        1) return 1 ;; # ran cleanly, no marker
        *)             # could not run the probe at all
            gr_warn "could not probe $vol for the live-data marker (docker rc=$rc, image $GR_PROBE_IMAGE)"
            return 2
            ;;
    esac
}

# The shared refusal message, so no call site can describe an undetermined
# probe as a positive marker find — which is exactly what the four call sites
# used to do, printing "carries the .opentranscribe-live-data marker" for a
# volume whose marker had never been read.
gr_live_marker_reason() {
    case "$1" in
        0) printf 'it carries the .opentranscribe-live-data marker' ;;
        *) printf 'its live-data marker COULD NOT BE CHECKED (failing closed)' ;;
    esac
}
