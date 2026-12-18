#!/bin/bash
#
# scripts/lib/dev-test-overlays.sh — the declarative overlay table + detection/setup/teardown
# logic scripts/test/run-dev-tests.sh drives (issue #630). Split out to keep run-dev-tests.sh under
# this repo's ~300-line convention (root CLAUDE.md) — sourced, not a standalone entry point.
#
# Expects the caller to have already set: REPO_ROOT, VENV_PY, AUTH_CONFIG_CLI, RED/GREEN/
# YELLOW/NC, EXIT_PRECONDITION, and the mode booleans (RUN_BACKEND/RUN_E2E/ALL_OVERLAYS/
# NO_OVERLAYS/WITH_GPU_SCALE).

# ── Bringing a stack up, with its diagnostics KEPT ───────────────────────────────
#
# Every caller here ran `opentr.sh start dev ... >/dev/null 2>&1` and, on failure, told
# the operator to re-run it by hand "to see why". That discarded the only evidence:
# `opentr.sh start` prints `compose ps` plus 50 lines of service logs on exactly that
# path, specifically so somebody can read them. Observed: a --full gate exited 3 after
# ~20 minutes having never reached a test, and its entire log was six lines with no
# cause in it.
#
# Re-running by hand is not a substitute, which is why this is a shared helper rather
# than three copies of a fix. The one real occurrence was a Keycloak start that wedged
# under the concurrent `--build` I/O of a 10-file overlay chain and then came up in
# 28.6s once the machine was quiet — a manual re-run would have shown a healthy stack
# and no cause at all. The advice in the old error message destroys the evidence it asks
# for.
#
# Args: $1 = human description used in the error line
#       $2 = log basename (no extension)
#       $@ = flags passed through to `opentr.sh start dev`
# The `--fresh NAME` an overlay start must carry: the resolved stack's own otfresh project, else
# the --fresh the caller asked for (a dry run prints the plan before that stack is up). Empty for
# the live stack.
overlay_fresh_args() {
    local project
    project="$(compose_project_name 2>/dev/null || true)"
    case "$project" in
        otfresh-?*)
            echo "--fresh ${project#otfresh-}"; return
            ;;
    esac
    if [[ "${TARGET_ARGS[0]:-}" == "--fresh" && -n "${TARGET_ARGS[1]:-}" ]]; then
        echo "--fresh ${TARGET_ARGS[1]}"
    fi
}

start_stack_or_die() {
    local what="$1" logname="$2"
    shift 2
    # REPORT_DIR is run-dev-tests.sh's per-run mktemp dir, so this lands beside the phase
    # logs. Falls back to $TMPDIR for any other caller of this library.
    local log="${REPORT_DIR:-${TMPDIR:-/tmp}}/${logname}.log"
    # A stack that runs under an `otfresh-<name>` project IS an isolated --fresh deployment. A bare
    # `opentr.sh start dev --with-X` would recreate its services under the STOCK names with the NAS
    # overlay auto-loaded, i.e. attached to the LIVE data directories (observed 2026-10-29: a
    # release `test` run recreated a fresh stack's services on /mnt/nvm/opentranscribe/pg). Keep
    # the overlay start inside the same fresh deployment.
    local fresh_args=()
    read -r -a fresh_args <<<"$(overlay_fresh_args)"
    # OT_GATE_START_FLAGS: how the caller started this stack's images (the release `test` stage
    # exports `--local-images <version>`). Without it this start would pass `--build` and replace
    # the built legs the gate is meant to test with freshly built dev images.
    local start_flags=()
    read -r -a start_flags <<<"${OT_GATE_START_FLAGS:-}"
    local t0=$SECONDS
    echo "==> $what: opentr.sh start dev ${start_flags[*]} started $(date -u +%FT%TZ)" >&2
    if "$REPO_ROOT/opentr.sh" start dev ${fresh_args[@]+"${fresh_args[@]}"} ${start_flags[@]+"${start_flags[@]}"} "$@" >"$log" 2>&1; then
        echo "==> $what: up, duration_s=$((SECONDS - t0))" >&2
        return 0
    fi
    echo "==> $what: FAILED after duration_s=$((SECONDS - t0))" >&2
    echo -e "${RED}error:${NC} failed to bring up ${what}" >&2
    echo "--- last 40 lines of $log ---" >&2
    tail -40 "$log" >&2
    echo "--- full output: $log ---" >&2
    # Which container is unhealthy is the first question every time, and compose's own
    # output does not always name it.
    echo "--- containers not running/healthy ---" >&2
    # Scoped by the compose project LABEL (an exact match), so another stack's containers never
    # appear here: this used to list every container on the host.
    docker ps -a --filter "label=com.docker.compose.project=${ST_PROJECT:-$project}" \
        --format '{{.Names}}\t{{.Status}}' | grep -Ev 'Up .*healthy|Up [0-9]' >&2 || true
    exit "$EXIT_PRECONDITION"
}

# ---------------------------------------------------------------- overlay table (issue #630)
#
# Model: opentr.sh's own leg-table convention (scripts/test/test-matrix.sh's LEGS array) — one
# declarative source of truth instead of a hardcoded per-overlay if-block. Every overlay this
# script manages gets: which compose SERVICE to detect it by (empty string for the one overlay
# that has no dedicated service — see watch_overlay_active below), which auto_config.py KEY (if
# any) needs DB reconciliation, which tier it belongs to, and a human description for reporting.
#
# TIER auto        -> started under plain --full (cheap, safe, absence produces confusing false
#                      failures rather than real ones — mock-llm's original justification,
#                      generalized to keycloak-test/ldap-test per the Opus plan's B1).
# TIER all-overlays -> only under --all-overlays (recreates app containers / needs a dedicated
#                      mocked-provider container; costlier, not needed for a bare --full).
declare -A OVERLAY_SERVICE=(
    ["mock-llm"]=mock-llm
    ["keycloak-test"]=keycloak
    ["ldap-test"]=lldap
    [watch]=""
    ["mock-asr"]=mock-asr
)
declare -A OVERLAY_AUTH_KEY=(
    ["ldap-test"]=ldap_enabled
)
# Keys an overlay's suite CHANGES itself, so the run only snapshots and restores them. OIDC is
# here, not above: a bare oidc_enabled=true with no client configured is a broken login page
# (`/api/auth/oidc/login` answers `client_id=&redirect_uri=`), and it failed
# test_auth_buttons.py's OIDC tests deterministically on a fresh stack (v0.8.0 T1).
# test_ldap_oidc.py provisions the Keycloak realm, client and users and configures the app
# (TestOIDCConfiguration), which is where OIDC coverage lives.
declare -A OVERLAY_RESTORE_KEY=(
    ["keycloak-test"]=oidc_enabled
)
declare -A OVERLAY_TIER=(
    ["mock-llm"]=auto
    ["keycloak-test"]=auto
    ["ldap-test"]=auto
    [watch]=all
    # `auto`, deliberately, despite being one of the two overlays that RECREATES app
    # containers (it sets GLADIA_API_BASE_URL / ASR_ALLOW_PRIVATE_ENDPOINTS on backend and
    # celery-cloud-asr-worker, so those two are recreated once at setup).
    #
    # It was `all`, which contradicted its own OVERLAY_PHASE=backend: the backend phase runs
    # tests/integration/test_lite_mode_mocked_providers.py, so a plain --full ran those 6
    # tests and every one of them SKIPPED, every time, for want of an overlay the same table
    # said the backend phase needed. The whole --lite / cloud-ASR deployment shape was
    # therefore never exercised by the default gate. Measured: with the overlay up all 6
    # pass, in 5m44s.
    #
    # The cost is real (~6 min on a ~22 min run) and was weighed against it: this is the
    # only automated coverage the lite path has, and a permanently-skipping test is the
    # false confidence scripts/guards/audit-tests.py exists to remove.
    ["mock-asr"]=auto
)
# Which RUN_* phase(s) gate each overlay — "either" (backend or e2e), "e2e", or "backend".
# resolve_needed_overlays() below drives entirely off this + OVERLAY_TIER, in a fixed order,
# rather than one hardcoded if-block per overlay.
declare -A OVERLAY_PHASE=(
    ["mock-llm"]=either
    ["keycloak-test"]=e2e
    ["ldap-test"]=e2e
    [watch]=e2e
    ["mock-asr"]=backend
)
#: Fixed iteration order for resolve_needed_overlays/print_overlay_plan — associative-array key
#: order is unspecified, and a stable order makes the printed plan/report reproducible.
OVERLAY_ORDER=(mock-llm keycloak-test ldap-test watch mock-asr)
#: Overlays a test marked `overlay_gated` can need — the only ones --overlay-only starts, each
#: with the reason. keycloak/ldap serve the auth e2e suites, which --overlay-only does not run, so
#: starting them would only cost startup time.
declare -A OVERLAY_ONLY_NEEDED=(
    ["mock-llm"]="test_lite_mode_mocked_providers.py needs the mock LLM beside the mock ASR"
    ["mock-asr"]="test_lite_mode_mocked_providers.py"
    [watch]="test_watch_sources_e2e.py"
)
declare -A OVERLAY_DESC=(
    ["mock-llm"]="mock LLM — e2e chat suites and the summarize / speaker-ID actions in test_gallery_actions.py"
    ["keycloak-test"]="Keycloak/OIDC — test_ldap_oidc.py (~60-90s to healthy)"
    ["ldap-test"]="LDAP — test_auth_buttons.py::TestLDAPLogin, test_ldap_oidc.py (fast, no healthcheck)"
    [watch]="watch-sources host-folder mount — test_watch_sources_e2e.py (recreates app containers)"
    ["mock-asr"]="mock cloud ASR — backend/tests/integration/test_lite_mode_mocked_providers.py"
)

# Overlays teardown_overlays() must NOT stop even when this run started them, each with a
# written reason. Replaces what used to be a hardcoded `watch` branch inside the loop, so a
# second exemption is a table row rather than a second special case.
declare -A OVERLAY_TEARDOWN_EXEMPT=(
    [watch]="no dedicated container to stop; recreating backend/celery to drop the mount is out of proportion to a bind mount of ./watch"
)

# --with-* flags opentr.sh dispatches that this script deliberately does NOT manage, each with a
# written reason. backend/tests/unit/tooling/test_run_dev_tests_overlay_coverage.py enumerates opentr.sh's
# actual --with-* dispatch and fails if a flag is neither a key of OVERLAY_SERVICE above nor listed
# here — the same convention backend/tests/unit/tooling/test_opentr_fresh_aux_isolation.py uses for --fresh
# isolation, adopted so a newly-added opentr.sh overlay can't silently go unhandled here the way
# --with-llm-test once went unhandled there (see that test's docstring / root CLAUDE.md).
declare -A EXEMPT_WITH_FLAGS=(
    ["authentik-test"]="verified (Opus investigation behind issue #630): no e2e test in this repo actually exercises the running Authentik container — only Authentik-shaped string fixtures against pure functions"
    [backup]="binds a live host directory, declares no container_name or port; nothing this script drives needs it"
    ["llm-test"]="reserves a real GPU for minutes at a time, so it is handled by run-dev-tests.sh's own --with-pipeline-smoke / --with-summary-eval block directly (bring-up/health-wait/teardown), not by this table's generic auto-detected tiers — opt-in only, never auto-started under --full/--all-overlays"
    ["fast-diarization"]="runs speakrs in cuda-fast mode through a one-key operator file; the model ladder's cuda-fast legs ask for it, no test selector this script drives does, and it is never an automatic gate"
    ["engine-sweep"]="mounts SWEEP-ONLY, NOT MEASURED configuration values into the engine; only the wave sweep may ask for it, never an automatic gate"
    [embeddings]="optional TEI sidecar for the remote search embedding provider; the default gate runs the remote provider on the engine's own embedder, so it is exercised only by the search-embeddings wave (parity, throughput) that starts it explicitly, never auto-started under --full/--all-overlays"
    [monitoring]="Prometheus/Grafana; no test selector this script drives needs it"
    [pki]="needs the prod+nginx overlay (PKI/mTLS), not the dev stack this script targets — test_pki.py is out of scope here"
    ["scratch-tmpfs"]="declares no services, container_name or ports at all — it only re-drivers the existing pipeline_scratch named volume to tmpfs, so there is nothing for this script to start, health-check or tear down. Deliberately opt-in per host RAM (issue #661 E5); no test selector this script drives depends on the handoff being RAM-backed rather than disk-backed"
    ["smb-test"]="no test selector this script drives needs it; test_watch_sources_e2e.py only needs the local-folder mount from --with-watch"
)

# compose_project_name / overlay_container_name moved to scripts/lib/compose-project.sh so
# scripts/test/run-auth-e2e.sh can use them too. They were the ONLY two functions here with no
# dependency on this file's caller globals (or its EXIT trap), and run-auth-e2e.sh was guessing
# both the project and container names on its own — see that lib's header for the two bugs each
# guess has already caused. Sourced, not duplicated.
# shellcheck source=compose-project.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/compose-project.sh"

# The watch overlay has no dedicated container — it mounts the host watch folder into existing
# app services (backend, celery-beat, celery-download-worker, celery-cpu-worker) and sets
# WATCH_FOLDER_PATH on them. Detected via the backend container's env instead.
watch_overlay_active() {
    local backend_c
    backend_c="$(overlay_container_name backend)"
    [[ -n "$backend_c" ]] || return 1
    docker exec "$backend_c" sh -c '[ -n "${WATCH_FOLDER_PATH:-}" ]' >/dev/null 2>&1
}

declare -a OVERLAYS_NEEDED=()
declare -a OVERLAYS_TO_START=()
declare -a OVERLAYS_STARTED_BY_US=()
declare -a OVERLAYS_ALREADY_UP=()
declare -A OVERLAY_CONTAINER=()
declare -A AUTH_PRIOR_VALUE=()
declare -A AUTH_KEYS_TOUCHED=()

resolve_needed_overlays() {
    $NO_OVERLAYS && return
    local flag phase tier phase_ok
    for flag in "${OVERLAY_ORDER[@]}"; do
        phase="${OVERLAY_PHASE[$flag]}"
        tier="${OVERLAY_TIER[$flag]}"
        phase_ok=false
        case "$phase" in
            either) { $RUN_BACKEND || $RUN_E2E; } && phase_ok=true ;;
            e2e) $RUN_E2E && phase_ok=true ;;
            backend) $RUN_BACKEND && phase_ok=true ;;
        esac
        $phase_ok || continue
        if ${OVERLAY_ONLY:-false} && [[ -z "${OVERLAY_ONLY_NEEDED[$flag]:-}" ]]; then
            continue
        fi
        # auto tier always runs when its phase is selected; all-overlays tier only under
        # --all-overlays (recreates app containers / needs a dedicated mock provider — costlier,
        # not needed for a bare --full).
        if [[ "$tier" == "all" ]] && ! $ALL_OVERLAYS; then
            continue
        fi
        OVERLAYS_NEEDED+=("$flag")
    done
}

# Read-only pass: for every needed overlay, is it already running? Populates
# OVERLAYS_ALREADY_UP / OVERLAYS_TO_START / OVERLAY_CONTAINER without starting or changing
# anything — used by both the real run and --list-overlays/--dry-run.
detect_overlay_state() {
    local flag svc container
    for flag in "${OVERLAYS_NEEDED[@]}"; do
        svc="${OVERLAY_SERVICE[$flag]}"
        if [[ -n "$svc" ]]; then
            container="$(overlay_container_name "$svc")"
        elif [[ "$flag" == "watch" ]]; then
            if watch_overlay_active; then container="(mounted on backend)"; else container=""; fi
        else
            container=""
        fi
        if [[ -n "$container" ]]; then
            OVERLAYS_ALREADY_UP+=("$flag")
            OVERLAY_CONTAINER[$flag]="$container"
        else
            OVERLAYS_TO_START+=("$flag")
        fi
    done
}

print_overlay_plan() {
    echo "=============================================================="
    echo " resolved overlay set"
    echo "=============================================================="
    if $NO_OVERLAYS; then
        echo "  --no-overlays given — assuming the stack is already configured, nothing resolved"
    elif [[ ${#OVERLAYS_NEEDED[@]} -eq 0 ]]; then
        echo "  (none needed for the phases selected)"
    else
        local flag
        for flag in "${OVERLAYS_NEEDED[@]}"; do
            local state="would start"
            for a in "${OVERLAYS_ALREADY_UP[@]}"; do [[ "$a" == "$flag" ]] && state="already up"; done
            printf "  %-16s [%-9s] %s\n" "--with-$flag" "$state" "${OVERLAY_DESC[$flag]}"
        done
    fi
    if [[ ${#OVERLAYS_TO_START[@]} -gt 0 ]]; then
        local with_flags=() f
        for f in "${OVERLAYS_TO_START[@]}"; do with_flags+=("--with-$f"); done
        echo ""
        echo "  command that would run (batched — one opentr.sh call, never one per overlay):"
        local fresh
        fresh="$(overlay_fresh_args)"
        echo "    ./opentr.sh start dev${fresh:+ $fresh} ${with_flags[*]}"
    fi
    echo "=============================================================="
    echo " opentr.sh --with-* flags this script deliberately does NOT manage"
    echo "=============================================================="
    local ex
    for ex in $(printf '%s\n' "${!EXEMPT_WITH_FLAGS[@]}" | sort); do
        printf "  --with-%-15s %s\n" "$ex" "${EXEMPT_WITH_FLAGS[$ex]}"
    done
    echo "=============================================================="
}

# ---------------------------------------------------------------- --gpu-scale count detection
#
# "Project-scoped GPU count" per the repo owner's explicit requirement: NOT nvidia-smi's raw
# device count (this host has 3 physical GPUs, and GPU 0 runs unrelated work, see root
# CLAUDE.md). It is the number of cards --gpu-scale runs one engine on: ENGINE_GPU_DEVICE_IDS,
# else ENGINE_GPU_DEVICE_ID (else GPU_DEVICE_ID, else 1) then GPU_SCALE_DEVICE_ID (else 2),
# de-duplicated, exactly as scripts/lib/engine-scale.sh's engine_scale_cards reads them. One
# card means --gpu-scale would run a single engine, so the multi-GPU legs have nothing to prove.
project_gpu_count() {
    REPO_ROOT="$REPO_ROOT" "$VENV_PY" - <<'PY'
import os
from pathlib import Path

from dotenv import dotenv_values

env = dotenv_values(Path(os.environ["REPO_ROOT"]) / ".env")


def val(key: str) -> str:
    return str(os.environ.get(key) or env.get(key) or "").strip()


listed = val("ENGINE_GPU_DEVICE_IDS")
if not listed:
    first = val("ENGINE_GPU_DEVICE_ID") or val("GPU_DEVICE_ID") or "1"
    listed = f"{first},{val('GPU_SCALE_DEVICE_ID') or '2'}"
print(len({card.strip() for card in listed.split(",") if card.strip()}))
PY
}

# ------------------------------------------------------------------ overlay setup / teardown
teardown_overlays() {
    local key flag
    # DB restore before container stop (B5) — a container gone but the DB flag still forced on
    # is the exact silent-failure-mode this run started by fixing.
    for key in "${!AUTH_KEYS_TOUCHED[@]}"; do
        echo -e "${YELLOW}==>${NC} restoring auth_config.${key} to ${AUTH_PRIOR_VALUE[$key]}"
        "$VENV_PY" "$AUTH_CONFIG_CLI" restore "$key" "${AUTH_PRIOR_VALUE[$key]}" >/dev/null 2>&1 || true
    done
    for flag in "${OVERLAYS_STARTED_BY_US[@]}"; do
        local exempt="${OVERLAY_TEARDOWN_EXEMPT[$flag]:-}"
        if [[ -n "$exempt" ]]; then
            echo -e "${YELLOW}==>${NC} leaving --with-$flag up: $exempt"
            continue
        fi
        local c="${OVERLAY_CONTAINER[$flag]:-}"
        # Not recorded yet = the batched start failed or was interrupted part-way, after some
        # of its containers came up. Resolve it now (project-label scoped) rather than leak it.
        local svc="${OVERLAY_SERVICE[$flag]:-}"
        if [[ -z "$c" && -n "$svc" ]]; then
            c="$(overlay_container_name "$svc" || true)"
        fi
        if [[ -n "$c" ]]; then
            echo -e "${YELLOW}==>${NC} stopping $flag (this run started it): $c"
            docker stop "$c" >/dev/null 2>&1 || true
        fi
    done
}
trap teardown_overlays EXIT

# LLDAP ships one bootstrap account (`admin`). The e2e suite authenticates as `ldap-admin`
# and `ldap-user`, which EXIST in the seed data but whose passwords must be set after the
# server starts — backend/tests/notes/AUTH_TEST_SETUP.md documents the two commands, and until now
# nothing ran them. So `--full` enabled LDAP, exported RUN_AUTH_E2E, ran the tests, and they
# failed on a bind the fixture had never been prepared for.
#
# That is worse than a plain failure. `LDAP password verification failed for user:
# ldap-admin` then falls through to local auth, which increments the lockout counter on the
# resolved account — observed at `attempt 3/5` after three gate runs. Two more and
# `ldap-admin` is locked for 15 minutes, poisoning every later test that authenticates as it,
# which is exactly the escalation backend/tests/CLAUDE.md warns about.
#
# Idempotent (lldap_set_password just sets), so it runs whenever the overlay is needed
# rather than only when this run started the container. Non-fatal: a failure here should
# leave the LDAP tests to report their own problem, not abort the whole gate.
#
# ⚠️ The credentials are READ from backend/tests/e2e/ldap_fixture_users.py, never spelled here.
# They used to be, and disagreed with the tests: this function set `ldap-admin:admin_password`
# while test_ldap_oidc.py's session-autouse fixture ldappasswd'd the same account to
# `LdapAdmin123` and test_auth_buttons.py logged in with `admin_password`. Whichever ran last
# won; under `--dist loadfile` that is a race between workers, and the loser's bind fails,
# falls through to local auth, and feeds ldap-admin's PROGRESSIVE lockout bucket — the exact
# escalation the comment above warns about, caused by the fix for it.
LDAP_FIXTURE_USERS_PY="${REPO_ROOT:-.}/backend/tests/e2e/ldap_fixture_users.py"
# The accounts must EXIST before lldap_set_password can set them: on a new lldap volume (every
# --fresh stack) LLDAP v0.6.3 answers the password registration of a missing user with 400
# (`auth/opaque/register/start`, wave Dec-13). This creates the missing ones over GraphQL.
LLDAP_ACCOUNTS_PY="${REPO_ROOT:-.}/backend/tests/e2e/lldap_accounts.py"

# lldap documents `lldap healthcheck` ("Test whether the LDAP and GraphQL server are responsive",
# the same command its Docker HEALTHCHECK runs). A freshly started container accepts `docker exec`
# well before its HTTP API (17170) listens, and seeding in that window failed on a stack started
# seconds earlier. Bounded: LDAP_SEED_READY_TIMEOUT seconds (default 60), polled once a second.
wait_for_lldap_ready() {
    local container="$1" deadline=$((SECONDS + ${LDAP_SEED_READY_TIMEOUT:-60}))
    until docker exec "$container" /app/lldap healthcheck \
        --config-file /data/lldap_config.toml >/dev/null 2>&1; do
        if ((SECONDS >= deadline)); then
            return 1
        fi
        sleep "${LDAP_SEED_READY_POLL:-1}"
    done
}

seed_ldap_fixture_users() {
    local container
    container="$(overlay_container_name lldap)"
    if [[ -z "$container" ]]; then
        echo -e "${YELLOW}==>${NC} lldap container not found — skipping LDAP fixture seeding" >&2
        return 0
    fi

    local records
    if ! records="$("$VENV_PY" "$LDAP_FIXTURE_USERS_PY" 2>&1)" || [[ -z "$records" ]]; then
        echo -e "${RED}error:${NC} could not read LDAP fixture credentials from" \
            "$LDAP_FIXTURE_USERS_PY — the accounts will keep whatever passwords they" \
            "already had, which is how the ldap-admin lockout cascade started." \
            "Output: ${records:-<empty>}" >&2
        return 0
    fi

    if ! wait_for_lldap_ready "$container"; then
        echo -e "${YELLOW}==>${NC} lldap in $container not ready after" \
            "${LDAP_SEED_READY_TIMEOUT:-60}s — seeding anyway so the real error is shown" >&2
    fi

    # The host side of lldap's HTTP port (a --fresh stack offsets it), for the GraphQL calls.
    local api_url="" published="" out=""
    published="$(docker port "$container" 17170/tcp 2>/dev/null | head -n 1)"
    if [[ -n "$published" ]]; then
        api_url="http://${published/0.0.0.0/127.0.0.1}"
    fi
    if [[ -z "$api_url" ]]; then
        echo -e "${YELLOW}==>${NC} lldap in $container publishes no 17170 port — cannot" \
            "create the fixture accounts; setting passwords of whatever exists" >&2
    elif ! out="$("$VENV_PY" "$LLDAP_ACCOUNTS_PY" "$api_url" 2>&1)"; then
        echo -e "${YELLOW}==>${NC} could not create the LDAP fixture accounts in $container:" \
            "${out:-<no output>}" >&2
    else
        echo -e "${YELLOW}==>${NC} LDAP fixture accounts: ${out}"
    fi

    local admin_user="" admin_pass="" kind uid pass ok=true seeded=() err=""
    while IFS=$'\t' read -r kind uid pass; do
        [[ "$kind" == "ADMIN" ]] && {
            admin_user="$uid"
            admin_pass="$pass"
        }
    done <<<"$records"
    if [[ -z "$admin_user" || -z "$admin_pass" ]]; then
        echo -e "${RED}error:${NC} $LDAP_FIXTURE_USERS_PY emitted no ADMIN record" >&2
        return 0
    fi

    while IFS=$'\t' read -r kind uid pass; do
        [[ "$kind" == "USER" ]] || continue
        if out="$(docker exec "$container" /app/lldap_set_password \
            --base-url "http://localhost:17170" \
            --admin-username "$admin_user" --admin-password "$admin_pass" \
            --username "$uid" --password "$pass" 2>&1)"; then
            seeded+=("$uid")
        else
            ok=false
            out="${out//"$admin_pass"/<redacted>}"
            [[ -n "$pass" ]] && out="${out//"$pass"/<redacted>}"
            err+="${uid}: ${out:-<no output>}"$'\n'
        fi
    done <<<"$records"

    if $ok; then
        echo -e "${YELLOW}==>${NC} seeded LDAP fixture passwords (${seeded[*]})"
    else
        echo -e "${YELLOW}==>${NC} could not seed LDAP fixture passwords in $container —" \
            "the LDAP e2e cases will fail on the bind; see" \
            "backend/tests/notes/AUTH_TEST_SETUP.md" >&2
        printf '%s' "$err" >&2
    fi
}

# DB side of the auth overlays: force LDAP on, snapshot OIDC (see OVERLAY_RESTORE_KEY), and
# record what teardown_overlays must put back.
reconcile_auth_config() {
    # DB reconciliation (B3.1) — independent of whether the container was already up or just
    # started: a container running with the DB flag off is the exact failure mode this exists
    # to fix, and it happens regardless of who started the container.
    local flag
    for flag in "${OVERLAYS_NEEDED[@]}"; do
        local restore_key="${OVERLAY_RESTORE_KEY[$flag]:-}"
        if [[ -n "$restore_key" ]]; then
            local restore_prior
            restore_prior="$("$VENV_PY" "$AUTH_CONFIG_CLI" get "$restore_key" 2>/dev/null)"
            if [[ -z "$restore_prior" ]]; then
                echo -e "${RED}error:${NC} could not read auth_config.$restore_key from the DB — is Postgres up?" >&2
                exit "$EXIT_PRECONDITION"
            fi
            AUTH_PRIOR_VALUE[$restore_key]="$restore_prior"
            AUTH_KEYS_TOUCHED[$restore_key]=1
        fi
        local key="${OVERLAY_AUTH_KEY[$flag]:-}"
        [[ -z "$key" ]] && continue
        local prior
        prior="$("$VENV_PY" "$AUTH_CONFIG_CLI" get "$key" 2>/dev/null)"
        if [[ -z "$prior" ]]; then
            echo -e "${RED}error:${NC} could not read auth_config.$key from the DB — is Postgres up?" >&2
            exit "$EXIT_PRECONDITION"
        fi
        AUTH_PRIOR_VALUE[$key]="$prior"
        if [[ "$prior" != "true" ]]; then
            echo -e "${YELLOW}==>${NC} enabling auth_config.$key (was $prior) so $flag's e2e tests don't silently skip"
            "$VENV_PY" "$AUTH_CONFIG_CLI" set "$key" true >/dev/null
            AUTH_KEYS_TOUCHED[$key]=1
        fi
    done
}

# setup_overlays [extra start flag...]
#   Extra flags (--gpu-scale, --with-llm-test) join the overlays' flags in ONE start; with them,
#   a start happens even when every overlay is already up or none is needed.
setup_overlays() {
    local extra=("$@")
    if $NO_OVERLAYS || [[ ${#OVERLAYS_NEEDED[@]} -eq 0 ]]; then
        if $NO_OVERLAYS; then
            echo -e "${YELLOW}==>${NC} --no-overlays: assuming the stack is already configured, skipping auto-detection"
        fi
        if [[ ${#extra[@]} -gt 0 ]]; then
            start_stack_or_die "stack (${extra[*]})" "stack-bringup" "${extra[@]}"
        fi
        return 0
    fi

    detect_overlay_state

    local flag
    for flag in "${OVERLAYS_ALREADY_UP[@]}"; do
        echo -e "${YELLOW}==>${NC} $flag overlay already up — leaving it (not ours to stop)"
    done

    if [[ ${#OVERLAYS_TO_START[@]} -gt 0 || ${#extra[@]} -gt 0 ]]; then
        # ⚠️ Flags for EVERY needed overlay, not just the missing ones — including those
        # already up.
        #
        # `opentr.sh start dev` recreates the app services, and an overlay's compose file is
        # only in that chain if its flag is passed. Several overlays do not merely ADD a
        # container, they PATCH existing services: mock-asr sets GLADIA_API_BASE_URL and
        # ASR_ALLOW_PRIVATE_ENDPOINTS on backend and celery-cloud-asr-worker, and watch sets
        # WATCH_FOLDER_PATH on four. Omitting an already-up overlay's flag therefore recreates
        # those services WITHOUT its env, silently un-configuring it while its container keeps
        # running and every container-based check keeps reporting it healthy.
        #
        # Measured: a run that needed mock-asr (already up) plus keycloak/ldap (not) issued
        # `start dev --with-keycloak-test --with-ldap-test`; GLADIA_API_BASE_URL came back
        # <UNSET> on both services, the app stopped routing ASR to the mock, and all 6
        # lite-mode tests failed with `status=error` — 40 minutes after the same 6 passed.
        # The mock-asr container was up and healthy throughout, which is exactly why
        # "container running => overlay effective" is the wrong test.
        #
        # OVERLAYS_STARTED_BY_US still records only the ones that were actually missing, so
        # teardown never stops a container this run did not start.
        local with_flags=() f
        for f in "${OVERLAYS_NEEDED[@]}"; do with_flags+=("--with-$f"); done
        with_flags+=(${extra[@]+"${extra[@]}"})
        echo -e "${YELLOW}==>${NC} bringing up overlays in one batched call: ${with_flags[*]}"
        # Recorded BEFORE the start, so a start that dies part-way (exit 3 below, Ctrl-C)
        # still tears down whatever it brought up; teardown resolves the containers itself.
        for f in "${OVERLAYS_TO_START[@]}"; do OVERLAYS_STARTED_BY_US+=("$f"); done
        start_stack_or_die "overlays (${with_flags[*]})" "overlay-bringup" "${with_flags[@]}"
        for f in "${OVERLAYS_TO_START[@]}"; do
            local svc="${OVERLAY_SERVICE[$f]}"
            if [[ -n "$svc" ]]; then
                OVERLAY_CONTAINER[$f]="$(overlay_container_name "$svc")"
            fi
        done
    fi

    reconcile_auth_config

    # Fixture seeding — same "needed, not merely started by us" rule as the DB reconciliation
    # above, and for the same reason: an already-running container can be missing the seeding
    # just as easily as a fresh one.
    for flag in "${OVERLAYS_NEEDED[@]}"; do
        [[ "$flag" == "ldap-test" ]] && seed_ldap_fixture_users
    done

    # RUN_AUTH_E2E gate (B3.3) — needed by test_ldap_oidc.py and the LDAP half of
    # test_auth_buttons.py whenever either overlay is in play this run.
    for flag in "${OVERLAYS_NEEDED[@]}"; do
        if [[ "$flag" == "keycloak-test" || "$flag" == "ldap-test" ]]; then
            export RUN_AUTH_E2E=1
            break
        fi
    done
}
