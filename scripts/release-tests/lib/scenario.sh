#!/bin/bash
# Phase tracking and the two preconditions shared by the release-test scenarios
# (test-fresh-install.sh, test-lite-mode.sh, test-upgrade.sh). Sourced after lib/guardrails.sh, lib/test-secrets.sh and
# lib/test-runs-dir.sh; needs PHASE_DIR and DO_FORCE set by the scenario.

# scenario_usage_head SCRIPT: the usage line and the live-deployment prerequisite that every scenario's
# --help opens with.
scenario_usage_head() {
    cat <<EOF
Usage: $1 [--cleanup] [--force] [--yes]

Prerequisite: stop the live deployment first with \`./opentr.sh stop\`.
After the test, restart it with \`./opentr.sh start dev\` (or whichever
mode you were using).

EOF
}

# phase N CMD...: run a phase once, skipping it when its .done marker exists (unless --force);
# phase_done and phase_check are its two halves.
phase_done() {
    mkdir -p "$PHASE_DIR"
    touch "$PHASE_DIR/$1.done"
    echo "phase $1 done duration_s=$((SECONDS - ${PHASE_T0:-$SECONDS}))"
}
phase_check() { [[ -f "$PHASE_DIR/$1.done" && $DO_FORCE -eq 0 ]]; }
phase() {
    local n="$1"; shift
    if phase_check "$n"; then
        echo -e "\033[0;33m[skip]\033[0m phase $n already complete"
        return
    fi
    echo -e "\n\033[1;34m═══ phase $n ═══\033[0m $(date -u +%FT%TZ)"
    PHASE_T0=$SECONDS
    "$@"
    phase_done "$n"
}

# ensure_secrets_file: load the optional test secrets. A scenario whose FROM releases load the gated
# PyAnnote pipeline sets SCENARIO_REQUIRES_HF_TOKEN=1 and then refuses to run without a token.
ensure_secrets_file() {
    if [[ "${SCENARIO_REQUIRES_HF_TOKEN:-0}" == 1 ]]; then
        local f
        { f="$(ts_secrets_file)" && ts_secrets_has_hf_token "$f"; } ||
            gr_die "no HUGGINGFACE_TOKEN in $(ts_secrets_candidates | paste -sd' ' -): the FROM release's PyAnnote diarization needs it"
        ts_load_secrets && export HUGGINGFACE_TOKEN
        return
    fi
    # The release under test needs no Hugging Face token (every engine model set is ungated); the
    # file only carries the optional LLM keys. Read from this checkout or the main one, never created.
    if ! ts_load_secrets; then
        gr_warn "no scripts/release-tests/.env.test-secrets in this or the main checkout: LLM checks will skip"
    fi
}

# Names are DERIVED from docker-compose.yml's container_name: set (gr_colliding_container_names), not a
# `^opentranscribe-` prefix: the unrelated `opentranscribe-homepage` site (own project, port 8300) matched the
# prefix and refused all three v0.6.0 rehearsal scenarios, and the stopped-container sweep would have `docker rm`'d it.
ensure_live_deployment_stopped() {
    # Refuse to run if any opentranscribe-* container is still up — would
    # collide with the one-liner's default container names.
    local running
    running=$(gr_colliding_container_names "" || true)
    if [[ -n "$running" ]]; then
        gr_die "live deployment is still running:
$running

Stop it first with: ./opentr.sh stop
(this preserves all data — postgres bind mount, NAS minio, named volumes)"
    fi
    # Also refuse if there are stopped opentranscribe-* containers (would
    # collide on container_name during create).
    local stopped
    stopped=$(gr_colliding_container_names "-a" || true)
    if [[ -n "$stopped" ]]; then
        gr_warn "removing stopped (already-down) live containers to free names: $stopped"
        docker rm $stopped >/dev/null
    fi
    gr_ok "no opentranscribe-* containers exist; safe to start the test stack"
}
