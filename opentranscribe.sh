#!/bin/bash
set -e

# ===== constants and common.sh bootstrap =====

YELLOW='\033[1;33m'
GREEN='\033[0;32m'
RED='\033[0;31m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Container user ownership. appuser is `useradd -u 1000` but `groupadd -r appuser` (system
# group, no GID pin) — gid 999, so chown 1000:1000 sets a group absent from the image (#580).
# Kept in sync with CONTAINER_UID_GID in scripts/lib/common.sh; this script ships standalone.
CONTAINER_UID_GID="${CONTAINER_UID_GID:-1000:999}"
# The image ownership repairs run in: the stack's own Redis image, already on every install. The
# same line as scripts/lib/common.sh's, for a run without it (test_helper_image_pin.py).
OT_HELPER_IMAGE="redis:8.2.11-alpine3.22@sha256:da23c2478319ceb4903857d77a2fd7aa5137d9e9d4c8165dafbacedac6403e95"

# scripts/lib/common.sh ships with every install (the `scripts/lib/common.sh` row of release-manifest.txt) and holds the ONE
# implementation of the database backup/restore path (#599/#600/#610). Sourced here rather
# than reimplemented so a production install cannot drift from the dev one — issue #613.
#
# Conditional on purpose: an install predating the manifest entry may lack it; every OTHER
# command must keep working. The backup/restore arms check (require_db_helpers) and fail.
#
# Position matters. common.sh also defines fix_model_cache_permissions(); sourcing BEFORE
# this script's own definition means the local one still wins (bash: last definition wins),
# preserving today's behaviour exactly. Pinned by a test — do not move this below the
# fix_model_cache_permissions definition.
#
# ⚠️ Because the local one always wins, it must stay behaviourally IDENTICAL to common.sh's
# (subdirectory list, and the ownership check looped over every subdirectory, not just the
# parent) — it cannot fall back to a newer common.sh. A real install ran with these
# diverged (missing diar-native, parent-only check); both are pinned by
# backend/tests/unit/tooling/test_shipped_scripts_p0_regressions.py.
if [ -f ./scripts/lib/common.sh ]; then
    # shellcheck source=scripts/lib/common.sh
    . ./scripts/lib/common.sh
fi

# ===== common.sh companions and standalone fallbacks =====

# Production credential preflight (FLOWER_PASSWORD, MinIO encryption); optional like common.sh.
# shellcheck source=scripts/lib/service-credentials.sh
[ -f ./scripts/lib/service-credentials.sh ] && . ./scripts/lib/service-credentials.sh
# Stale .env VALUE warnings for the upgrade preflight and update-full (#709); optional like
# common.sh: without it the upgrade runs, unwarned.
# shellcheck source=scripts/lib/stale-env-values.sh
[ -f ./scripts/lib/stale-env-values.sh ] && . ./scripts/lib/stale-env-values.sh
# Deployment footprints (plan 05): the reader of deploy/footprints.tsv. Optional like common.sh:
# without it an install runs the standard layout, and an OT_FOOTPRINT in .env is refused.
# shellcheck source=scripts/lib/footprint.sh
[ -f ./scripts/lib/footprint.sh ] && . ./scripts/lib/footprint.sh
# `doctor` and `footprint`: the checks and commands both CLIs share. Optional like common.sh.
# shellcheck source=scripts/lib/doctor.sh
[ -f ./scripts/lib/doctor.sh ] && . ./scripts/lib/doctor.sh

# Grace period (seconds) for CUDA-holding services on stop/down/restart (issue #782).
# `:=` is safe to run whether or not common.sh (above) already assigned it -- unlike a
# function, a variable needs no `declare -F` guard to avoid clobbering the value common.sh
# set. Kept in sync with docker-compose.yml's `${OT_STOP_GRACE_GPU:-30}s` default by
# backend/tests/unit/tooling/test_stop_grace_period_wiring.py.
: "${OT_STOP_GRACE_GPU:=30}"

# Seconds `start`, `restart` and `update` wait for the stack to become healthy: the backend's 600s
# healthcheck start_period plus margin. One budget for both waits (perform_phased_restart's
# /health/ready poll and `up --wait`), so they cannot drift apart.
STACK_HEALTH_TIMEOUT=900

# Fallback definition: common.sh is sourced conditionally above (an install predating
# `scripts/lib/common.sh` row of release-manifest.txt may not have it), and every command that tears the stack down
# must keep working without it. Identical body to common.sh's ot_drain_gpu_workers();
# common.sh's wins when present. Same standalone-shipping rationale as
# CONTAINER_UID_GID/read_env_value above.
if ! declare -F ot_drain_gpu_workers >/dev/null 2>&1; then
    ot_drain_gpu_workers() {
        local -a chain
        read -r -a chain <<<"$1"
        COMPOSE_PROFILES="*" docker compose "${chain[@]}" stop -t "$OT_STOP_GRACE_GPU" \
            celery-worker \
            celery-worker-gpu-scaled celery-redaction celery-cpu-worker \
            2>/dev/null || true
    }
fi

# Fallback definition: common.sh is sourced conditionally above (an install predating the
# `scripts/lib/common.sh` row of release-manifest.txt may not have it), and every non-DB command must
# keep working without it. Identical body to common.sh's read_env_value (its comment holds the
# grammar); common.sh's wins when present. Pinned by test_env_value_reader.py.
if ! declare -F read_env_value >/dev/null 2>&1; then
    read_env_value() {
        local key="$1" env_file="${2:-.env}"
        [ -f "$env_file" ] || {
            echo ""; return 0
        }
        awk -v key="$key" '
        function value_of(v,    q, i, c, n, out) {
          sub(/^[ \t]+/, "", v)
          q = substr(v, 1, 1)
          if (q == "\047") {
            out = ""
            for (i = 2; i <= length(v); i++) {
              c = substr(v, i, 1)
              if (c == "\\" && substr(v, i + 1, 1) == "\047") { out = out "\047"; i++ }
              else if (c == "\047") break
              else out = out c
            }
            return out
          }
          if (q == "\"") {
            out = ""
            for (i = 2; i <= length(v); i++) {
              c = substr(v, i, 1)
              if (c == "\\") {
                n = substr(v, i + 1, 1)
                if (n == "n") { out = out "\n"; i++ }
                else if (n == "r") { out = out "\r"; i++ }
                else if (n == "t") { out = out "\t"; i++ }
                else if (n == "\\" || n == "\"") { out = out n; i++ }
                else out = out c
              }
              else if (c == "\"") break
              else out = out c
            }
            return out
          }
          if (match(v, / #/)) v = substr(v, 1, RSTART - 1)
          sub(/[ \t]+$/, "", v)
          return v
        }
        {
          line = $0
          sub(/\r$/, "", line)
          sub(/^[ \t]+/, "", line)
          if (line ~ /^#/) next
          sub(/^export[ \t]+/, "", line)
          eq = index(line, "=")
          if (eq == 0) next
          name = substr(line, 1, eq - 1)
          sub(/[ \t]+$/, "", name)
          if (name != key) next
          found = 1
          val = value_of(substr(line, eq + 1))
        }
        END { if (found) print val }
      ' "$env_file" 2>/dev/null || true
    }
fi

# Fallback definitions: this script is standalone and scripts/lib/common.sh may be absent or
# older. Identical bodies to common.sh's ot_is_valid_hostname() / ot_detect_lan_ip();
# common.sh's win when present. Pinned by backend/tests/unit/tooling/test_lan_install_scripts.py.
if ! declare -F ot_is_valid_hostname >/dev/null 2>&1; then
    ot_is_valid_hostname() {
        local name="${1:-}"
        [[ ${#name} -le 253 && "$name" =~ ^[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?$ ]]
    }
fi

if ! declare -F ot_detect_lan_ip >/dev/null 2>&1; then
    ot_detect_lan_ip() {
        local ip="" iface=""
        if command -v ip >/dev/null 2>&1; then
            ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)
        fi
        if [ -z "$ip" ] && command -v route >/dev/null 2>&1; then
            iface=$(route -n get default 2>/dev/null | awk '/interface:/ {print $2; exit}')
            if [ -n "$iface" ]; then
                ip=$(ipconfig getifaddr "$iface" 2>/dev/null || ifconfig "$iface" 2>/dev/null | awk '/inet / {print $2; exit}')
            fi
        fi
        if [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
            echo "$ip"
        fi
        return 0
    }
fi

# ===== ref and URL resolution =====

# The repo's default branch, asked for at runtime rather than written down.
#
# Every hardcoded "master" in a download URL is a rename waiting to break an install.
# Echoes empty on any failure (offline, rate-limited, malformed); callers MUST treat
# empty as "no fallback available" and fail closed rather than guessing a branch name.
# Defined here rather than only in common.sh for the same reason as read_env_value
# above: this script ships standalone, and update-full needs this BEFORE it has
# downloaded a newer common.sh.
if ! declare -F resolve_default_branch >/dev/null 2>&1; then
    resolve_default_branch() {
        curl -fsSL --connect-timeout 10 --max-time 20 \
            "https://api.github.com/repos/attevon-llc/OpenTranscribe" 2>/dev/null |
            grep '"default_branch"' |
            sed -E '1!d; s/.*"default_branch"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/' ||
            true
    }
fi

# The newest PUBLISHED release tag (vX.Y.Z), or empty on any failure (offline, rate-limited,
# malformed). The GitHub *Release*, never the newest git tag, for the reason
# setup-opentranscribe.sh's resolve_install_ref reads the same endpoint: the release is published
# as the last release step, after its images are promoted and its file list is signed, so it is
# the newest ref that update-full can verify. OPENTRANSCRIBE_API_BASE: unset for real installs;
# the release rehearsal points it at its loopback server (scripts/release/rehearse-local-source.sh).
resolve_latest_release() {
    local tag
    tag=$(curl -fsSL --connect-timeout 10 --max-time 20 \
        "${OPENTRANSCRIBE_API_BASE:-https://api.github.com/repos/attevon-llc/OpenTranscribe}/releases/latest" 2>/dev/null |
        grep '"tag_name"' |
        sed -E '1!d; s/.*"tag_name"[[:space:]]*:[[:space:]]*"([^"]+)".*/\1/' ||
        true)
    [[ $tag =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 0
    printf 'v%s\n' "${tag#v}"
}

# Which ref does `update-full` take CONFIG files from? Echoes it; messages go to stderr.
#
# This was `${OPENTRANSCRIBE_BRANCH:-master}`, so an install pinned to vX.Y.Z re-downloaded
# tip-of-development compose files on top of vX.Y.Z images. It did not 404 — it silently
# produced exactly the config/image mismatch OT_IMAGE_TAG exists to prevent, which is worse
# than failing (issue #683). Service definitions live in docker-compose.yml, so a newer base
# file can reference services, images and env keys the pinned containers know nothing about.
#
# So: follow the pin. An install predating pinning (OT_IMAGE_TAG unset or 'latest') takes the
# latest published release, and says so out loud. Not the default branch: it publishes no signed
# file list, so update-full refused the very upgrade the docs tell such a user to run. Nothing
# resolvable means return 1, never a guess. OPENTRANSCRIBE_BRANCH still overrides, for testing.
# A function, not inline in the update-full arm, so the invariant is testable —
# scripts/guards/verify-install-paths.sh and the unit tests both run this directly.
deployment_ref() {
    local pinned latest
    pinned=$(read_env_value OT_IMAGE_TAG)
    case "$pinned" in
        '' | latest)
            latest=$(resolve_latest_release)
            [ -n "$latest" ] || return 1
            printf '%s\tlatest\n' "$latest"
            ;;
        *) printf '%s\tpinned\n' "$pinned" ;;
    esac
}

# A raw.githubusercontent URL for <path>, at THIS deployment's ref.
#
# Every URL printed or fetched by this script used to say /master/ literally, which hands
# a v0.4.1 user a v0.5.0-development file — the same config/image mismatch as #683, just
# arriving through a copy-pasted remedy instead of update-full. Falls back to a visible
# placeholder rather than guessing a branch name, so an unresolvable ref reads as unknown
# instead of silently wrong.
raw_url_for() {
    local out ref=""
    out=$(deployment_ref) && ref=${out%%$'\t'*}
    printf '%s/%s/%s\n' "${OPENTRANSCRIBE_RAW_BASE:-https://raw.githubusercontent.com/attevon-llc/OpenTranscribe}" \
        "${ref:-<your-release-tag>}" "$1"
}

resolve_config_ref() {
    # Read the override into a defaulted local ONCE rather than expanding the env var at
    # each use site: `set -u` aborts on a bare $OPENTRANSCRIBE_BRANCH even when an earlier
    # `[ -n "${VAR:-}" ]` guard proves it is set, and test_shell_expansion_guards.py
    # enforces that repo-wide (it caught exactly this).
    local override="${OPENTRANSCRIBE_BRANCH:-}"
    if [ -n "$override" ]; then
        echo -e "${BLUE}ℹ️  Using branch override: ${override}${NC}" >&2
        printf '%s\n' "$override"
        return 0
    fi

    local out ref how
    if ! out=$(deployment_ref); then
        echo -e "${RED}❌ This install is not pinned to a release (OT_IMAGE_TAG is unset${NC}" >&2
        echo -e "${RED}   or 'latest') and the latest published release could not be resolved${NC}" >&2
        echo -e "${RED}   (GitHub API unavailable or rate-limited). Nothing was changed.${NC}" >&2
        echo -e "${YELLOW}   Pin it first:  ./opentranscribe.sh update --version vX.Y.Z${NC}" >&2
        echo -e "${YELLOW}   Or update images only:  ./opentranscribe.sh update${NC}" >&2
        return 1
    fi
    ref=${out%%$'\t'*}
    how=${out##*$'\t'}

    if [ "$how" = pinned ]; then
        echo -e "${BLUE}ℹ️  Updating config files at the pinned release: ${ref}${NC}" >&2
    else
        echo -e "${YELLOW}⚠️  This install is not pinned to a release; taking config from the latest${NC}" >&2
        echo -e "${YELLOW}   published release, ${ref}. Your running images may be older.${NC}" >&2
        echo -e "${YELLOW}   Pin it with:  ./opentranscribe.sh update --version vX.Y.Z${NC}" >&2
    fi
    printf '%s\n' "$ref"
}

# ===== environment checks =====

check_environment() {
    if [ ! -f .env ]; then
        echo -e "${RED}❌ .env file not found${NC}"
        echo "Please run the setup script first."
        exit 1
    fi

    if [ ! -f docker-compose.yml ]; then
        echo -e "${RED}❌ docker-compose.yml not found${NC}"
        echo "Please run the setup script first."
        exit 1
    fi
}

# The two DB commands are the only ones that need scripts/lib/common.sh. Everything else still
# works standalone, so the source above is unconditional but this check is not — an install
# whose common.sh predates issue #613 (or is somehow missing) gets a remedy instead of an
# "unknown function" crash mid-backup/restore.
require_db_helpers() {
    if ! declare -F backup_database >/dev/null || ! declare -F restore_database >/dev/null; then
        echo -e "${RED}❌ scripts/lib/common.sh is missing or too old — it provides the database${NC}"
        echo -e "${RED}   backup/restore implementation.${NC}"
        echo -e "${YELLOW}   Fix with:  ./opentranscribe.sh update-full${NC}"
        echo -e "${YELLOW}   Or fetch it directly:${NC}"
        echo -e "     mkdir -p scripts/lib && curl -fsSL $(raw_url_for scripts/lib/common.sh) -o scripts/lib/common.sh && chmod +x scripts/lib/common.sh"
        exit 1
    fi
}

fix_model_cache_permissions() {
    # Read MODEL_CACHE_DIR from .env if it exists
    local MODEL_CACHE_DIR=""
    if [ -f .env ]; then
        MODEL_CACHE_DIR=$(read_env_value MODEL_CACHE_DIR)
    fi

    # Use default if not set
    MODEL_CACHE_DIR="${MODEL_CACHE_DIR:-./models}"

    if [ ! -d "$MODEL_CACHE_DIR" ]; then
        echo -e "${BLUE}📁 Creating model cache directory: $MODEL_CACHE_DIR${NC}"
    fi

    # Kept in lockstep with scripts/lib/common.sh's subdirectory list — pinned by
    # backend/tests/unit/tooling/test_shipped_scripts_p0_regressions.py, do not let these two
    # lists diverge again. Unconditional (not gated behind "parent dir didn't exist"):
    # an install whose MODEL_CACHE_DIR already existed before a directory was added to
    # this list never re-entered the old `if [ ! -d ... ]` branch, so it was never
    # created here, and dockerd then created it root-owned on `compose up` (the
    # NOT_WRITABLE failure this function exists to prevent). `2>/dev/null` matches
    # common.sh's version — the ownership loop below only repairs directories that
    # exist, so creating them is what lets the repair reach them.
    mkdir -p "$MODEL_CACHE_DIR/huggingface" "$MODEL_CACHE_DIR/nltk_data" \
        "$MODEL_CACHE_DIR/opensearch-synonyms" "$MODEL_CACHE_DIR/password-blocklist" \
        "$MODEL_CACHE_DIR/engine" "$MODEL_CACHE_DIR/engine/licences" 2>/dev/null

    # Check ownership of parent AND all subdirectories — a subdirectory can be
    # root-owned even when the parent is correctly owned by UID 1000 (e.g. dockerd
    # creating a bind-mount source that predates this fix).
    local needs_fix=false current_owner
    for dir in "$MODEL_CACHE_DIR" "$MODEL_CACHE_DIR"/*/; do
        [ -d "$dir" ] || continue
        current_owner=$(stat -c '%u' "$dir" 2>/dev/null || stat -f '%u' "$dir" 2>/dev/null || echo "unknown")
        if [ "$current_owner" != "1000" ]; then
            needs_fix=true
            break
        fi
    done

    if [ "$needs_fix" = true ]; then
        echo -e "${YELLOW}🔧 Fixing model cache permissions for non-root container (UID 1000)...${NC}"

        # Try using Docker to fix permissions (works without sudo)
        if command -v docker &>/dev/null; then
            if docker run --rm --entrypoint sh --user 0:0 -v "$MODEL_CACHE_DIR:/models" "$OT_HELPER_IMAGE" -c "chown -R $CONTAINER_UID_GID /models && chmod -R 755 /models" >/dev/null 2>&1; then
                echo -e "${GREEN}✅ Model cache permissions fixed using Docker${NC}"
                return 0
            fi
        fi

        # Fallback: try direct chown if user has permissions
        if chown -R "$CONTAINER_UID_GID" "$MODEL_CACHE_DIR" >/dev/null 2>&1 && chmod -R 755 "$MODEL_CACHE_DIR" >/dev/null 2>&1; then
            echo -e "${GREEN}✅ Model cache permissions fixed${NC}"
            return 0
        fi

        # If both methods fail, show warning
        echo -e "${YELLOW}⚠️  Warning: Could not automatically fix model cache permissions${NC}"
        echo "   If you encounter permission errors, run: ./scripts/ops/fix-model-permissions.sh"
        return 1
    fi

    return 0
}

# ===== hardware detection =====

detect_nvidia_runtime() {
    # `grep -c`, never `| grep -q`: grep -q exits at its first match while `docker info` is
    # still writing, `docker info` takes SIGPIPE, and under `pipefail` a MATCH reads as a
    # NON-MATCH, intermittently (about 1 in 250 here). This file sets no pipefail, but the
    # same probe inverted in opentr.sh and setup-opentranscribe.sh, which do; grep -c reads to
    # EOF and is right either way. See backend/tests/unit/tooling/test_opentr_docker_probe_sigpipe.py.
    #
    # Check if NVIDIA Container Runtime is available
    if [ "$(docker info 2>/dev/null | grep -c "Runtimes.*nvidia")" -gt 0 ]; then
        echo "nvidia"
    else
        echo "default"
    fi
}

# Fallback definitions: the canonical host_architecture()/effective_deployment_mode() live in
# scripts/lib/common.sh; this script is sometimes run
# without common.sh (see the sourcing note at the top), so keep identical bodies here.
# Parity is pinned by backend/tests/unit/tooling/test_opentranscribe_fallbacks_match_common.py.
if ! declare -F host_architecture >/dev/null 2>&1; then
    host_architecture() {
        local machine
        machine=$(uname -m 2>/dev/null || echo unknown)
        case "$machine" in
            x86_64 | amd64) echo "amd64" ;;
            aarch64 | arm64) echo "arm64" ;;
            *) echo "$machine" ;;
        esac
    }
fi

if ! declare -F effective_deployment_mode >/dev/null 2>&1; then
    effective_deployment_mode() {
        local mode="${DEPLOYMENT_MODE:-}"
        if [ -z "$mode" ]; then
            mode=$(read_env_value DEPLOYMENT_MODE)
        fi
        echo "$mode" | tr '[:upper:]' '[:lower:]'
    }
fi

# arm64 hosts: the FULL (CUDA) image has no working arm64 CAPABILITY, so default
# to lite (#680). Three independent reasons, each one sufficient on its own:
#
#   1. No CUDA/torch parity. The cu128 index has no aarch64 torch wheel for the
#      pinned version, and the 14 nvidia-*-cu12 dependencies are gated
#      `platform_machine == "x86_64"` — an arm64 "full" build silently resolves
#      to a CPU-only dependency set. That is exactly the artifact issue #680
#      found published under the GPU image's tag.
#   2. onnxruntime-gpu has ZERO aarch64 wheels at the pinned version, so the
#      GPU execution provider cannot be installed on arm64 at all.
#   3. the engine publishes no CUDA arm64 build, so the engine image the stack
#      runs beside it cannot use the GPU on this architecture.
#
# ⚠️ "No arm64 manifest at all, so the pull fails loudly" is NOT the current
# state and must not be assumed to be — `docker manifest inspect
# davidamacey/opentranscribe-backend:latest` (checked 2026-09-09) still lists
# BOTH linux/amd64 AND linux/arm64 platforms. That arm64 leg is exactly the
# pre-#680 DEGRADED build described above: it pulls fine, starts, and only then
# fails (or silently runs CPU-only) at model-load time inside a worker — not the
# clean "no matching manifest for linux/arm64" refusal this comment used to
# promise. `scripts/CLAUDE.md`'s `cuda-arm64` capability is "RESERVED and NOT
# BUILT" going forward, but nothing here retracts what an OLDER tag already
# published, and there is no cleanup step that removes it. This is why routing
# arm64 (and lite generally) to the LITE image matters MORE, not less: an arm64
# host that pulled the full/CUDA tag would not fail loudly, it would silently
# get the degraded build back.
#
# So on arm64 this switches the run to DEPLOYMENT_MODE=lite (the CPU-only image,
# which publishes a REAL, capability-matched arm64 leg) and says why. Override
# with OPENTRANSCRIBE_FORCE_FULL_ON_ARM64=true if you have built a full arm64
# image yourself — nothing here can produce one for you, and nothing here
# protects you from the degraded published leg above if you go looking for one.
#
# MUST be called as a plain statement, never through `$(...)` — same subshell
# hazard that applies to every pin function: the `export` below
# has to survive into the later `compose_files=$(get_compose_files)` call.
arm64_deployment_preflight() {
    [ "$(host_architecture)" = "arm64" ] || return 0

    local mode
    mode=$(effective_deployment_mode)
    if [ "$mode" = "lite" ]; then
        echo -e "${BLUE}🖥️  arm64 host, DEPLOYMENT_MODE=lite — using the CPU-only image (the only one published for arm64)${NC}" >&2
        return 0
    fi

    if [ "${OPENTRANSCRIBE_FORCE_FULL_ON_ARM64:-}" = "true" ]; then
        echo -e "${YELLOW}⚠️  arm64 host with OPENTRANSCRIBE_FORCE_FULL_ON_ARM64=true — NOT switching to lite${NC}" >&2
        echo -e "${YELLOW}   Warning: some published full/CUDA tags (including :latest) still carry an${NC}" >&2
        echo -e "${YELLOW}   arm64 manifest left over from before issue #680 — it is a DEGRADED CPU-only${NC}" >&2
        echo -e "${YELLOW}   build, not a working GPU image. The pull may SUCCEED and the stack may${NC}" >&2
        echo -e "${YELLOW}   START, then fail (or silently run CPU-only) at model-load time. Unless you${NC}" >&2
        echo -e "${YELLOW}   built a real full arm64 image yourself, use lite instead.${NC}" >&2
        return 0
    fi

    echo -e "${YELLOW}🖥️  arm64 host detected — defaulting to the lite (CPU-only) image${NC}" >&2
    echo -e "${YELLOW}   The full/CUDA image has no WORKING arm64 build. On arm64:${NC}" >&2
    echo -e "${YELLOW}     • no aarch64 CUDA torch wheel exists at the pinned version, and the${NC}" >&2
    echo -e "${YELLOW}       nvidia-*-cu12 dependencies are gated platform_machine == \"x86_64\"${NC}" >&2
    echo -e "${YELLOW}     • onnxruntime-gpu publishes no aarch64 wheels at all${NC}" >&2
    echo -e "${YELLOW}     • the engine publishes no CUDA arm64 build${NC}" >&2
    echo -e "${YELLOW}   Cloud ASR providers still work; local GPU transcription does not.${NC}" >&2
    echo -e "${YELLOW}   To override (only useful if you built a full arm64 image yourself):${NC}" >&2
    echo -e "${YELLOW}     OPENTRANSCRIBE_FORCE_FULL_ON_ARM64=true ./opentranscribe.sh start${NC}" >&2
    export DEPLOYMENT_MODE=lite
}

# Is a working NVIDIA GPU path actually on offer for this deployment? The runtime
# being present is only one of FOUR reasons the answer can be no, and every caller
# that re-derives a subset of them drifts the moment a fifth is added — which is
# exactly how a GPU gate once reproduced two of three conditions and missed lite (#680). One function, one answer:
#
#   1. no nvidia container runtime at all;
#   2. the operator opted out at install time (FORCE_CPU_MODE);
#   3. DEPLOYMENT_MODE=lite — the lite image carries no CUDA runtime, so any GPU
#      reservation made for it reserves a device nothing in the container can use;
#   4. an arm64 host, where the full/CUDA image publishes no manifest at all (see
#      arm64_deployment_preflight) — a Jetson/GB10 can advertise the nvidia runtime
#      and still have nothing CUDA-capable to run.
nvidia_gpu_offer_available() {
    [ "$(detect_nvidia_runtime)" = "nvidia" ] || return 1
    force_cpu_mode_requested && return 1
    [ "$(effective_deployment_mode)" != "lite" ] || return 1
    if [ "$(host_architecture)" = "arm64" ] && [ "${OPENTRANSCRIBE_FORCE_FULL_ON_ARM64:-}" != "true" ]; then
        return 1
    fi
    return 0
}

# force_cpu_mode_requested: succeed when this run must stay off the GPU.
#
# The NVIDIA runtime being registered with Docker does not mean a container can use the
# GPU (WSL2 without a WSL-capable driver lists the runtime, then every GPU container fails
# at start), so the user's explicit choice decides, not runtime detection. The choice is
# FORCE_CPU_MODE in .env, written by the installer's --cpu; a non-empty
# OPENTRANSCRIBE_FORCE_CPU in the calling shell forces CPU for this one invocation.
force_cpu_mode_requested() {
    local persisted
    [ -z "${OPENTRANSCRIBE_FORCE_CPU:-}" ] || return 0
    persisted=$(read_env_value FORCE_CPU_MODE | tr -d '[:space:]' | tr '[:upper:]' '[:lower:]')
    [ "$persisted" = "true" ]
}

# ===== engine secret =====

# The live-session token key pair (issue #69): a private PEM for the API container and the public half
# for the engine, created once and never printed. Same algorithm as scripts/lib/live_keys.sh, which this
# standalone script cannot source (backend/tests/unit/tooling/test_live_keys_script.py runs all copies). Missing
# openssl only leaves live transcription unavailable; every other service starts.
ensure_live_keys() {
    local key="${OT_LIVE_KEY_FILE:-./secrets/ot_live_token_key}" dir kid
    dir="$(dirname "$key")"
    export OT_LIVE_KEY_FILE="$key" OT_LIVE_PUBLIC_KEYS_DIR="$dir/live-keys"
    command -v openssl >/dev/null 2>&1 || {
        echo "openssl not found: live transcription stays unavailable (no live token key)"
        return 0
    }
    mkdir -p "$dir/live-keys"
    if [ ! -s "$key" ]; then
        (
            umask 077
            openssl genpkey -algorithm ed25519 -out "$key"
        ) || return 0
        chmod 600 "$key"
    fi
    kid="$(openssl pkey -in "$key" -pubout -outform DER | openssl dgst -sha256 -r)"
    kid="${kid:0:16}"
    [ -s "$dir/live-keys/$kid.pub.pem" ] || openssl pkey -in "$key" -pubout -out "$dir/live-keys/$kid.pub.pem"
    chmod 644 "$dir/live-keys/$kid.pub.pem"
}

# The engine's internal secret is a FILE (the compose secret ot_engine_internal_secret):
# 32 random bytes as hex, mode 0600, created only when missing, never printed, never an env
# value. `docker compose up` fails when the file is absent, so every function below that runs
# `up` calls this first. Same body as scripts/lib/engine-overlay.sh's engine_ensure_secret,
# which a standalone install does not have.
ensure_engine_secret() {
    local file="${OT_ENGINE_SECRET_FILE:-./secrets/ot_engine_internal_secret}"
    ensure_live_keys
    [ -s "$file" ] && return 0
    mkdir -p "$(dirname "$file")"
    (
        umask 077
        head -c 32 /dev/urandom | od -An -v -tx1 | tr -d ' \n' >"$file"
    )
    chmod 600 "$file"
}

# The engine's Whisper slot serves the model WHISPER_MODEL names when the engine ships a class for
# it (engine/config/classes/light-*.toml) and its set is verified (engine-provision.json, in the
# models directory or, for a --fresh stack, the shared cache it links), so the chosen model is the
# one that stays loaded, and the only one a CPU engine runs. An operator's own gpu.classes win; a
# class list that leaves the chosen model out is named. Any other model, and a model chosen in the
# settings, runs on demand: the engine holds one Whisper model at a time and gives the slot's back
# while another is in use, so this mapping only decides the model the engine starts with (which a
# 4 GB card and a CPU engine need). A model that is not downloaded is named with its remedy. Identical
# in scripts/lib/engine-overlay.sh and opentranscribe.sh (test_engine_whisper_slot_class.py).
# Usage: engine_whisper_slot_class <host engine models dir> [<host shared models dir>]
engine_whisper_slot_class() {
    local dir="$1" shared="${2:-}" model class="" own marker found=""
    model="${WHISPER_MODEL:-$(read_env_value WHISPER_MODEL)}"
    [ "$model" != large ] || model=large-v3 # the app's alias; no set is called large
    case "$model" in
        "" | large-v3-turbo | turbo) return 0 ;;
        tiny | tiny.en | base | base.en | small | small.en | distil-large-v3) class="light-${model//./-}" ;;
    esac
    for marker in "$dir" ${shared:+"$shared"}; do
        marker="$marker/engine-provision.json"
        if [ -f "$marker" ] && grep -q "\"whisper-$model-native\"" "$marker"; then
            found=1
        fi
    done
    if [ -z "$found" ]; then
        echo "⚠️  WHISPER_MODEL=$model is not downloaded, so every file fails until it is: install it in Settings > Transcription > Model library, or run the model download (./opentranscribe.sh download-models, or scripts/ops/download-models.sh), which fetches whisper-$model-native" >&2
        return 0
    fi
    own="${OT_ENGINE__GPU__CLASSES:-$(read_env_value OT_ENGINE__GPU__CLASSES)}"
    if [ -n "$own" ]; then
        if [ -n "$class" ] && [[ "$own" != *"\"$class\""* ]]; then
            echo "⚠️  OT_ENGINE__GPU__CLASSES=$own leaves WHISPER_MODEL=$model out of the Whisper slot, so it runs beside it: add \"$class\" to the list" >&2
        fi
        return 0
    fi
    [ -n "$class" ] || return 0
    export OT_ENGINE__GPU__CLASSES="[\"$class\"]"
    echo "⚙️  engine Whisper slot: $model (class $class, from WHISPER_MODEL)"
}

# The engine never becomes ready without verified models (`ot-engine models verify` writes
# engine-provision.json), and there is no fallback, so say so before `up` rather than after.
# The host directory of the engine's models (MODEL_CACHE_DIR/engine).
engine_models_dir() {
    local cache_dir
    cache_dir=$(read_env_value MODEL_CACHE_DIR)
    echo "${cache_dir:-./models}/engine"
}

warn_engine_models_missing() {
    local models
    models="$(engine_models_dir)"
    if [ ! -s "$models/engine-provision.json" ]; then
        echo -e "${YELLOW}⚠️  Engine models are not provisioned ($models/engine-provision.json missing).${NC}"
        echo -e "${YELLOW}   The engine stays not-ready until you run: ./opentranscribe.sh download-models${NC}"
    fi
}

# ===== install layout =====

# --- BEGIN layout-migration ---
# Moves an install to this release's layout once, with a backup first (docs/design/repo-hardening,
# README "What the 0.7.0 manager does"). The offline package ships no opentranscribe.sh, so
# scripts/build/build-offline-package.sh writes this block into it as layout-migration.sh, which
# its installer sources: this is the only copy (test_manager_layout_migration.py).

# Every root overlay a 0.5.x or 0.6.x release shipped: release-manifest.txt at v0.5.0, v0.5.1,
# v0.6.0 and v0.6.1, and the offline installer of those tags. Fixed here rather than read from the
# installed manifest, which a 0.6.x update-full may already have replaced with the new one.
OT_LAYOUT_LEGACY_OVERLAYS=(
    docker-compose.backup.yml docker-compose.blackwell.yml docker-compose.db-roles.yml             # move-map: keep
    docker-compose.diar-native-gpu.yml docker-compose.diar-native.yml docker-compose.gpu-scale.yml # move-map: keep
    docker-compose.gpu-split.yml docker-compose.gpu.yml docker-compose.lite.yml                    # move-map: keep
    docker-compose.nginx.yml docker-compose.offline.yml docker-compose.prod.yml                    # move-map: keep
    docker-compose.scratch-tmpfs.yml                                                               # move-map: keep
    deploy/compose/docker-compose.gpu.yml                                                          # retired in 0.7.0
)

# The base file uses `env_file` with `required`, which Compose reads from 2.24.0 on (contract C17).
OT_COMPOSE_MIN_VERSION="2.24.0"

# Return 1, with the remedy, when Docker Compose is missing or older than the floor. Runs before
# anything is stopped, moved or downloaded.
ot_compose_version_ok() {
    local have
    have=$(docker compose version --short 2>/dev/null || true)
    have="${have#v}"
    have="${have%%[-+]*}"
    case "$have" in [0-9]*.[0-9]*) ;; *) have="" ;; esac
    if [ -n "$have" ] && [ "$(printf '%s\n%s\n' "$OT_COMPOSE_MIN_VERSION" "$have" | sort -V | sed -n 1p)" = "$OT_COMPOSE_MIN_VERSION" ]; then
        return 0
    fi
    echo -e "${RED}❌ Docker Compose ${have:-(not found)} is older than ${OT_COMPOSE_MIN_VERSION}, which this release needs.${NC}" >&2
    echo -e "${YELLOW}   Nothing was changed. Update Docker Compose, then run this command again.${NC}" >&2
    return 1
}

# Print the paths manifest $1 lists, one per line; with $2 = skip-preserve, without its `preserve`
# entries (user-owned files). A missing manifest lists nothing.
ot_manifest_paths() {
    local line path flags
    [ -f "$1" ] || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in '' | '#'*) continue ;; esac
        path=$(printf '%s' "$line" | cut -f1 | tr -d '[:space:]')
        flags=$(printf '%s' "$line" | cut -s -f2)
        [ -n "$path" ] || continue
        if [ "${2:-}" = skip-preserve ]; then
            case ",$flags," in *,preserve,*) continue ;; esac
        fi
        printf '%s\n' "$path"
    done <"$1"
}

# Whether $1 may be archived: a regular file inside the install, and none of the paths every
# release keeps (C1, C4) or the user owns (.env, certificates, secrets, models, backups; C9, C10).
ot_layout_path_movable() {
    case "$1" in
        '' | /* | .. | ../* | */.. | */../*) return 1 ;;
        .env | .env.* | docker-compose.yml | opentranscribe.sh | release-manifest.txt | setup-opentranscribe.sh) return 1 ;;
        backups/* | secrets/* | models/* | nginx/ssl/* | logs/*) return 1 ;;
    esac
    [ -f "$1" ]
}

# Print the paths to archive: a fixed legacy overlay, or a non-`preserve` entry of the previous
# manifest $2, that the list $1 of what this release ships does not name. Without $1 nothing is
# stale: an install that cannot say what it ships keeps every file.
ot_layout_stale_paths() {
    local current="$1" previous="${2:-}" listed path
    [ -f "$current" ] || return 0
    listed=$(ot_manifest_paths "$current")
    {
        printf '%s\n' "${OT_LAYOUT_LEGACY_OVERLAYS[@]}"
        if [ -n "$previous" ]; then ot_manifest_paths "$previous" skip-preserve; fi
    } | sort -u | while IFS= read -r path; do
        if grep -Fqx -- "$path" <<<"$listed"; then continue; fi
        if ot_layout_path_movable "$path"; then printf '%s\n' "$path"; fi
    done
}

# Archive what this release no longer ships: copy it and .env to backups/layout-<UTC time>/, stop
# the stack with the function named by $3, then move it there. $1 lists what this release ships
# (manifest format); $2 is the manifest the update replaced, or empty, and is consumed. `.env` is
# copied, never edited. A second run finds nothing stale and changes nothing.
migrate_install_layout() {
    local current="$1" previous="${2:-}" stop_stack="$3" stale backup path
    # A git checkout (a dev repo or its worktree) tracks the overlays this would archive and owns
    # its own stack: never stop it or move tracked files out of it.
    if [ -e .git ]; then return 0; fi
    ot_compose_version_ok || return 1
    stale=$(ot_layout_stale_paths "$current" "$previous")
    if [ -z "$stale" ]; then
        if [ -n "$previous" ]; then rm -f "$previous"; fi
        return 0
    fi
    backup="backups/layout-$(date -u +%Y%m%dT%H%M%SZ)"
    echo -e "${YELLOW}📦 Moving files this release no longer ships to ${backup}/:${NC}"
    # backups/ keeps the normal umask (deploy/compose/docker-compose.backup.yml bind-mounts it for another uid);
    # only this run's folder, which holds a copy of .env, is private.
    mkdir -p backups || return 1
    (umask 077 && mkdir -p "$backup") || return 1
    if [ -f .env ]; then cp -p .env "$backup/.env" || return 1; fi
    while IFS= read -r path; do
        echo "  • $path"
        mkdir -p "$backup/$(dirname "$path")" || return 1
        cp -p "$path" "$backup/$path" || return 1
    done <<<"$stale"
    if ! "$stop_stack"; then
        echo -e "${RED}❌ Could not stop the stack; nothing was moved (copies are in ${backup}/).${NC}"
        return 1
    fi
    while IFS= read -r path; do
        mv -f "$path" "$backup/$path" || return 1
    done <<<"$stale"
    if [ -n "$previous" ] && [ -f "$previous" ]; then mv -f "$previous" "$backup/release-manifest.txt"; fi
    echo -e "${GREEN}✓ Install layout updated; volumes and .env untouched${NC}"
}

# Seconds postgres gets to finish its shutdown checkpoint: its stop_grace_period in docker-compose.yml.
OT_STOP_GRACE_DB=120

# ot_stop_database CHAIN -- before a `down`: stop every application container (with the GPU grace,
# for a retired CUDA service the drain does not name; none declares more), then postgres with its
# grace, so no task in flight loses the database. `compose
# stop postgres` stops no dependents (github.com/docker/compose/blob/main/pkg/compose/stop.go). The
# grace is for a container created before the base file declared it: it keeps Docker's 10 s, which
# `down` and a recreate use too, and a SIGKILL mid-checkpoint costs the next start a crash recovery.
ot_stop_database() {
    local -a chain apps=()
    local id
    read -r -a chain <<<"$1"
    # `ps` also lists the services a release dropped (--orphans defaults to true). The other data
    # stores stay up until `down`: the applications still use them while they stop.
    while read -r id; do
        apps+=("$id")
    done < <(docker compose "${chain[@]}" ps --format '{{.Service}} {{.ID}}' 2>/dev/null |
        awk '$1 !~ /^(postgres|redis|minio|opensearch)$/ {print $2}')
    if [ "${#apps[@]}" -gt 0 ]; then
        docker stop -t "$OT_STOP_GRACE_GPU" "${apps[@]}" >/dev/null || true
    fi
    docker compose "${chain[@]}" stop -t "$OT_STOP_GRACE_DB" postgres 2>/dev/null || true
}
# --- END layout-migration ---

# The manifest an update-full replaced, left for the downloaded manager (`update-full --continue`)
# to archive what the new release dropped. A fixed name: it is read by the NEXT release's manager.
LAYOUT_PREVIOUS_MANIFEST="release-manifest.txt.previous"

# migrate_install_layout's stop step: `down --remove-orphans` through this release's chain (same
# project name, from the base file), so containers of services the release dropped go too. Never
# `-v`: named volumes are the user's data (https://docs.docker.com/reference/cli/docker/compose/down/).
layout_stop_stack() {
    local compose_files
    local -a compose_chain
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    ensure_engine_secret
    ot_drain_gpu_workers "$compose_files"
    ot_stop_database "$compose_files"
    docker compose "${compose_chain[@]}" down --remove-orphans
}

# ===== deployment pins =====

# Whether get_compose_files() loads the HTTPS overlay: server name in .env, overlay and both
# certificates present. Shared with show_access_info() and pin_frontend_bind_host().
nginx_overlay_ready() {
    [ -n "$(read_env_value NGINX_SERVER_NAME)" ] && [ -f deploy/compose/docker-compose.nginx.yml ] &&
        [ -f "${NGINX_CERT_FILE:-./nginx/ssl/server.crt}" ] && [ -f "${NGINX_CERT_KEY:-./nginx/ssl/server.key}" ]
}

# Behind the HTTPS overlay the frontend's plain-HTTP port is not the front door, so it binds
# to loopback (#1332). Compose cannot narrow another file's binding (ports append, #343), so
# the default is chosen here; FRONTEND_BIND_HOST in .env or the shell wins. Plain statement.
pin_frontend_bind_host() {
    if [ -z "${FRONTEND_BIND_HOST:-}" ] && [ -z "$(read_env_value FRONTEND_BIND_HOST)" ] && nginx_overlay_ready; then
        export FRONTEND_BIND_HOST="127.0.0.1"
    fi
}

# Single entry point for the calls every case arm below needs before it resolves
# the compose chain and calls `docker compose` — the arm64 preflight, then the
# frontend-bind export. `get_compose_files()` is always invoked as
# `compose_files=$(get_compose_files)`, a command substitution, so the preflight's
# `export DEPLOYMENT_MODE=lite` made inside it dies with that subshell before the
# `docker compose` invocation that needs it (issue #896). arm64_deployment_preflight
# MUST run first: it is the one call that can change DEPLOYMENT_MODE.
#
# MUST be called as a plain statement, never through `$(...)` — an export made inside a
# command-substitution subshell dies with that subshell before the `docker compose`
# invocation in the SAME calling shell ever runs.
apply_deployment_pins() {
    arm64_deployment_preflight
    pin_frontend_bind_host
    apply_footprint_env
}

# OT_FOOTPRINT from the shell, else .env. Empty means the standard layout (C11).
active_footprint() {
    local name="${OT_FOOTPRINT:-}"
    [ -n "$name" ] || name=$(read_env_value OT_FOOTPRINT)
    echo "$name"
}

# Export the footprint's row (scripts/lib/footprint.sh never overrides a value the user set).
# An unknown name, or a footprint with no reader installed, stops here with exit 2.
apply_footprint_env() {
    local name
    name=$(active_footprint)
    [ -n "$name" ] || return 0
    if ! declare -F footprint_export >/dev/null; then
        echo -e "${RED}❌ OT_FOOTPRINT=$name but scripts/lib/footprint.sh is missing: run './opentranscribe.sh update-full'${NC}" >&2
        exit 2
    fi
    footprint_export "$name" .env || exit 2
}

# Lite (CPU-only) overlay. Before issue #680 this branch did not exist at all:
# DEPLOYMENT_MODE=lite was read by four other places in this script but could
# never actually select deploy/compose/docker-compose.lite.yml, so a production install had no
# shipped way to run the lite images — scripts/release-tests/test-lite-mode.sh
# says so in its own header and hand-assembles the chain instead. That gap is
# what made "default arm64 to lite" impossible to honour, since there was
# nowhere for the default to point.
compose_overlay_lite() {
    set -e # runs in $(...): errexit is not inherited (bash 3.2 has no inherit_errexit)
    local deployment_mode="$1"
    if [ "$deployment_mode" = "lite" ]; then
        if [ -f deploy/compose/docker-compose.lite.yml ]; then
            printf ' -f %s' deploy/compose/docker-compose.lite.yml
            echo -e "${BLUE}☁️  Lite overlay enabled (DEPLOYMENT_MODE=lite) — CPU-only image, cloud ASR${NC}" >&2
        else
            echo -e "${YELLOW}⚠️  DEPLOYMENT_MODE=lite but deploy/compose/docker-compose.lite.yml is missing${NC}" >&2
            echo -e "${YELLOW}   This install predates the lite overlay being shipped (release-manifest.txt).${NC}" >&2
            echo -e "${YELLOW}   Run './opentranscribe.sh update-full' to fetch it, or the full image will be used.${NC}" >&2
        fi
    fi
    return 0
}

# Add the engine's GPU reservation (deploy/compose/docker-compose.engine-gpu.yml) when the NVIDIA
# Container Toolkit runtime is present, unless the user explicitly chose CPU-only mode at install
# time, or this is a lite deployment (the lite image carries no CUDA runtime at all, so a GPU
# reservation on it reserves a device nothing in the container can use). It loads here and nowhere
# else, so the engine can never claim a device the rest of the stack decided not to use (#660);
# lite and --cpu installs run the engine CPU-only.
compose_overlay_gpu() {
    set -e # runs in $(...): errexit is not inherited (bash 3.2 has no inherit_errexit)
    local deployment_mode="$1"
    local docker_runtime
    docker_runtime=$(detect_nvidia_runtime)
    # Without the NVIDIA runtime there is no GPU overlay to add and nothing to explain.
    [ "$docker_runtime" = "nvidia" ] || return 0

    if [ "$deployment_mode" = "lite" ]; then
        echo -e "${BLUE}🧮 Lite deployment — skipping GPU overlay despite nvidia runtime being available${NC}" >&2
        return 0
    fi
    if force_cpu_mode_requested; then
        echo -e "${BLUE}🧮 CPU-only mode requested — skipping the GPU overlay although the NVIDIA runtime is present${NC}" >&2
        return 0
    fi

    if [ -f deploy/compose/docker-compose.engine-gpu.yml ]; then
        printf ' -f %s' deploy/compose/docker-compose.engine-gpu.yml
        echo -e "${BLUE}Engine GPU reservation enabled (card ENGINE_GPU_DEVICE_ID, default GPU_DEVICE_ID from .env, else 0)${NC}" >&2
    fi
    return 0
}

# Print the `-f FILE` arguments $1 holds, minus an overlay this release retired (a v0.6.x install may
# still name one in OPENTRANSCRIBE_EXTRA_COMPOSE_FILES), with one notice line on stderr.
drop_retired_overlays() {
    local tok kept="" retired r
    local -a toks
    read -r -a toks <<<"$1"
    for tok in ${toks[@]+"${toks[@]}"}; do
        retired=""
        for r in "${OT_LAYOUT_LEGACY_OVERLAYS[@]}"; do
            case "$r" in deploy/*) [ "${tok#./}" = "$r" ] && retired="$r" ;; esac
        done
        if [ -n "$retired" ]; then
            echo -e "${YELLOW}Ignoring ${tok}: this overlay was retired; the engine's GPU reservation does its job${NC}" >&2
            [ "${kept##* }" = "-f" ] && kept="${kept% -f}"
            continue
        fi
        kept="$kept $tok"
    done
    printf '%s' "$kept"
}

# Optional database role split: auto-load when POSTGRES_APP_USER is set in .env or the
# shell, so workers run without the owner password (docs: Audit record integrity).
compose_overlay_db_roles() {
    set -e # runs in $(...): errexit is not inherited (bash 3.2 has no inherit_errexit)
    local db_app_user="${POSTGRES_APP_USER:-}"
    [ -n "$db_app_user" ] || db_app_user=$(read_env_value POSTGRES_APP_USER)
    if [ -n "$db_app_user" ] && [ -f deploy/compose/docker-compose.db-roles.yml ]; then
        printf ' -f %s' deploy/compose/docker-compose.db-roles.yml
        echo -e "${BLUE}🔒 DB role split overlay AUTO-LOADED (POSTGRES_APP_USER is set)${NC}" >&2
    fi
    return 0
}

# Add NGINX overlay if NGINX_SERVER_NAME is configured
compose_overlay_nginx() {
    set -e # runs in $(...): errexit is not inherited (bash 3.2 has no inherit_errexit)
    local nginx_server_name=""
    nginx_server_name=$(read_env_value NGINX_SERVER_NAME)

    if nginx_overlay_ready; then
        printf ' -f %s' deploy/compose/docker-compose.nginx.yml
        echo -e "${BLUE}🔒 HTTPS enabled (NGINX reverse proxy with SSL)${NC}" >&2
        echo -e "${BLUE}   Server name: $nginx_server_name${NC}" >&2
    elif [ -n "$nginx_server_name" ] && [ -f deploy/compose/docker-compose.nginx.yml ]; then
        echo -e "${YELLOW}⚠️  NGINX_SERVER_NAME is set but SSL certificates not found${NC}" >&2
        echo -e "${YELLOW}   Expected: ${NGINX_CERT_FILE:-./nginx/ssl/server.crt} and ${NGINX_CERT_KEY:-./nginx/ssl/server.key}${NC}" >&2
        echo -e "${YELLOW}   Generate with: ./opentranscribe.sh setup-ssl${NC}" >&2
        echo -e "${YELLOW}   Continuing without HTTPS...${NC}" >&2
    fi
    return 0
}

# Add the scheduled-backup overlay when explicitly opted into. Deliberately keyed on a
# DEDICATED toggle, not on BACKUP_HOST_PATH being non-empty: .env.example ships
# BACKUP_HOST_PATH=./backups SET, so a non-empty test would enable this for every
# install by default — and this overlay also sets `path.repo` on the opensearch
# service, so that would force-recreate OpenSearch on every existing deployment's
# next `update`. Same trap .env.example already documents for MEDIA_NAS_PATH (#597).
# BACKUP_HOST_PATH stays what it has always been: WHERE the mount points, not WHETHER.
compose_overlay_backup() {
    set -e # runs in $(...): errexit is not inherited (bash 3.2 has no inherit_errexit)
    local backup_overlay_enabled=""
    backup_overlay_enabled=$(read_env_value BACKUP_OVERLAY_ENABLED)
    if [ "$backup_overlay_enabled" = "true" ] && [ -f deploy/compose/docker-compose.backup.yml ]; then
        printf ' -f %s' deploy/compose/docker-compose.backup.yml
        echo -e "${BLUE}💾 Scheduled-backup overlay enabled (BACKUP_OVERLAY_ENABLED=true)${NC}" >&2
        echo -e "${BLUE}   Destination: ${BACKUP_HOST_PATH:-./backups} → /backups${NC}" >&2
        echo -e "${YELLOW}   Note: this also sets path.repo on OpenSearch — the opensearch container will be recreated.${NC}" >&2
    fi
    return 0
}

compose_overlay_demo() {
    set -e # runs in $(...): errexit is not inherited (bash 3.2 has no inherit_errexit)
    local compose_files="$1"
    # #628, last so its refusals win over every overlay above
    [ "$(read_env_value DEMO_MODE)" = "true" ] || return 0
    if [ -f deploy/compose/docker-compose.demo.yml ]; then
        printf ' -f %s' deploy/compose/docker-compose.demo.yml
    else
        echo -e "${RED}❌ DEMO_MODE=true but deploy/compose/docker-compose.demo.yml is missing: run './opentranscribe.sh update-full'${NC}" >&2
    fi
    if [[ " $compose_files " == *" -f deploy/compose/docker-compose.nginx.yml "* && -f deploy/compose/docker-compose.demo-cloudflare.yml && -f nginx/cloudflare-real-ip.conf ]]; then
        printf ' -f %s' deploy/compose/docker-compose.demo-cloudflare.yml
    fi
    return 0
}

# The footprint's overlay, after every other overlay (plan 05, FP-4). A combination the home
# layout cannot run with exits 2 here, before anything starts.
compose_overlay_footprint() {
    local compose_files="$1" name args word
    local files=()
    name=$(active_footprint)
    [ -n "$name" ] || return 0
    declare -F footprint_overlay_args >/dev/null || {
        echo -e "${RED}❌ OT_FOOTPRINT=$name but scripts/lib/footprint.sh is missing: run './opentranscribe.sh update-full'${NC}" >&2
        return 2
    }
    for word in $compose_files; do
        [ "$word" = "-f" ] || files+=("$word")
    done
    footprint_refuse "$name" "${files[@]}" || return 2
    args=$(footprint_overlay_args "$name") || return 2
    [ -n "$args" ] || return 0
    printf ' %s' "$args"
    echo -e "${BLUE}🏠 Footprint $name: home layout (${FOOTPRINT_HOME_OVERLAY:?set by scripts/lib/footprint.sh})${NC}" >&2
}

get_compose_files() {
    local compose_files="-f docker-compose.yml" footprint_files

    # Architecture preflight FIRST, because it can change DEPLOYMENT_MODE and every
    # decision below reads it. Called here rather than only at the `start` case arm
    # so that stop/restart/status/compose-files resolve the SAME chain start did —
    # a teardown that resolves a different overlay set than the bring-up addresses
    # a different set of services. Its banners go to stderr like every other banner
    # in this function, so `compose-files` still prints only the chain on stdout.
    #
    # Belt-and-braces, not the primary fix: every case arm below now calls
    # apply_deployment_pins() (which runs this same preflight) as a plain statement
    # BEFORE resolving `compose_files=$(get_compose_files)`, so DEPLOYMENT_MODE=lite
    # is already exported in the calling shell by the time this function's own call
    # runs. This call keeps get_compose_files() correct on its own even if some
    # future caller forgets apply_deployment_pins — it just can no longer be the
    # ONLY thing propagating the export, since a call from inside this subshell can
    # never escape it (issue #896's remaining gap).
    arm64_deployment_preflight

    # Production deployment always uses prod overrides
    if [ -f deploy/compose/docker-compose.prod.yml ]; then
        compose_files="$compose_files -f deploy/compose/docker-compose.prod.yml"
    fi

    local deployment_mode
    deployment_mode=$(effective_deployment_mode)
    compose_files="$compose_files$(compose_overlay_lite "$deployment_mode")"

    compose_files="$compose_files$(compose_overlay_gpu "$deployment_mode")"

    compose_files="$compose_files$(compose_overlay_db_roles)"
    compose_files="$compose_files$(compose_overlay_nginx)"
    compose_files="$compose_files$(compose_overlay_backup)"
    # #628: last, so its refusals win over every overlay above
    compose_files="$compose_files$(compose_overlay_demo "$compose_files")"
    footprint_files=$(compose_overlay_footprint "$compose_files") || exit 2
    compose_files="$compose_files$footprint_files"
    # Test seam, after everything: extra `-f FILE` arguments, e.g. the container-name renames that
    # address a --fresh stack (scripts/ops/demo/demo-target.sh). Unset on a real install.
    compose_files="$compose_files$(drop_retired_overlays "${OPENTRANSCRIBE_EXTRA_COMPOSE_FILES:-}")"

    echo "$compose_files"
}

# ===== upgrade (backup advice, pull/down, phased restart) =====

# Refuse an upgrade that the new backend will reject, BEFORE tearing anything down.
#
# v0.5.0 flipped security enforcement from fail-open to fail-closed (#284 A0.3):
# ENVIRONMENT now defaults to production, so a v0.4.x deployment that never set it
# skipped every production secret check and now gets all of them. The first
# symptom was the backend exiting with "REDIS_PASSWORD is required in production
# environment" AFTER `down` had already run -- stack stopped, new one refusing to
# boot, user holding a stack-trace (#410).
#
# Checking first turns that into a refusal with a remedy, while the old stack is
# still running.
preflight_check_secrets() {
    # REDIS_PASSWORD / JWT_SECRET_KEY / ENCRYPTION_KEY deliberately keep the raw
    # `cut -d= -f2-` form rather than read_env_value: a secret may legitimately
    # contain a `#` (even ` #`), and read_env_value's inline-comment stripping
    # would silently truncate it.
    local redis_pw
    redis_pw=$(grep -E '^REDIS_PASSWORD=' .env 2>/dev/null | cut -d= -f2- | tr -d ' "' | head -1 || true)
    PREFLIGHT_REDIS_MISSING=false
    if [ -z "$redis_pw" ]; then
        PREFLIGHT_PROBLEMS+=("REDIS_PASSWORD is empty or missing")
        PREFLIGHT_REDIS_MISSING=true
    fi

    local jwt
    jwt=$(grep -E '^JWT_SECRET_KEY=' .env 2>/dev/null | cut -d= -f2- | tr -d ' "' | head -1 || true)
    case "$jwt" in
        "" | *change_me* | *CHANGE_ME*) PREFLIGHT_PROBLEMS+=("JWT_SECRET_KEY is unset or still a placeholder") ;;
    esac

    local enc
    enc=$(grep -E '^ENCRYPTION_KEY=' .env 2>/dev/null | cut -d= -f2- | tr -d ' "' | head -1 || true)
    case "$enc" in
        "" | *change_me* | *CHANGE_ME*) PREFLIGHT_PROBLEMS+=("ENCRYPTION_KEY is unset or still a placeholder") ;;
    esac
}

preflight_fix_scratch_permissions() {
    # Issue #661 E2: production installs have NEVER had a pipeline_scratch chown.
    # `fix_pipeline_scratch_permissions` (scripts/lib/common.sh) is opentr.sh-only; this curl-style
    # installer sources scripts/lib/common.sh only conditionally (see the `if [ -f
    # ./scripts/lib/common.sh ]` guard near the top of this file), and a fresh curl install has no
    # such file at all yet, so fall back to an inline chown using the same CONTAINER_UID_GID
    # this script already uses for MODEL_CACHE_DIR above. Best-effort and non-blocking (never
    # added to `problems`): a stale volume here degrades to the MinIO fallback, it doesn't
    # break the upgrade.
    if command -v fix_pipeline_scratch_permissions >/dev/null 2>&1; then
        fix_pipeline_scratch_permissions
    elif command -v docker >/dev/null 2>&1; then
        # Same compose-label scoping as common.sh's fix_pipeline_scratch_permissions (a
        # test pins both): this project's volume only, never the first match of any project.
        # Normalised like compose-go: lowercase, [a-z0-9_-] only, no leading separators.
        local scratch_project scratch_vol
        scratch_project=$(printf '%s' "${COMPOSE_PROJECT_NAME:-${PWD##*/}}" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-' | sed 's/^[-_]*//')
        [ -n "$scratch_project" ] || return 0
        scratch_vol=$(docker volume ls -q \
            --filter "label=com.docker.compose.project=${scratch_project}" \
            --filter "label=com.docker.compose.volume=pipeline_scratch" 2>/dev/null | head -1)
        if [ -n "$scratch_vol" ]; then
            docker run --rm --entrypoint sh --user 0:0 -v "$scratch_vol:/scratch" "$OT_HELPER_IMAGE" \
                -c "mkdir -p /scratch/engine && chown -R $CONTAINER_UID_GID /scratch && chmod 775 /scratch/engine" \
                >/dev/null 2>&1 &&
                echo -e "${BLUE}🔧 pipeline_scratch permissions checked/fixed${NC}" ||
                echo -e "${YELLOW}⚠️  Could not fix pipeline_scratch permissions — scratch handoff may fall back to MinIO${NC}"
        fi
    fi
}

preflight_fix_state_volume_permissions() {
    # The durable-state volumes app_data and audit_fallback_logs: a named volume takes its owner
    # from the image only when it is created, so one made by an image that did not reserve the
    # mount point (the lite image before it did) stays root-owned across an upgrade and the
    # non-root backend gets EACCES. Standalone twin of scripts/lib/common.sh's
    # fix_state_volume_permissions, with the same compose-label scoping; best-effort, never
    # added to `problems`.
    if command -v fix_state_volume_permissions >/dev/null 2>&1; then
        fix_state_volume_permissions
    elif command -v docker >/dev/null 2>&1; then
        local state_project state_name state_vol state_owner
        state_project=$(printf '%s' "${COMPOSE_PROJECT_NAME:-${PWD##*/}}" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-' | sed 's/^[-_]*//')
        [ -n "$state_project" ] || return 0
        for state_name in app_data audit_fallback_logs; do
            state_vol=$(docker volume ls -q \
                --filter "label=com.docker.compose.project=${state_project}" \
                --filter "label=com.docker.compose.volume=${state_name}" 2>/dev/null | head -1)
            [ -n "$state_vol" ] || continue
            state_owner=$(docker run --rm --entrypoint sh --user 0:0 -v "$state_vol:/state" "$OT_HELPER_IMAGE" -c "stat -c %u /state" 2>/dev/null || echo unknown)
            [ "$state_owner" = "1000" ] && continue
            docker run --rm --entrypoint sh --user 0:0 -v "$state_vol:/state" "$OT_HELPER_IMAGE" -c "chown -R $CONTAINER_UID_GID /state" \
                >/dev/null 2>&1 &&
                echo -e "${BLUE}🔧 ${state_name} permissions fixed${NC}" ||
                echo -e "${YELLOW}⚠️  Could not fix ${state_name} permissions; the backend may fail to write it${NC}"
        done
    fi
}

preflight_print_notices() {
    # issue #709: stale .env VALUES (key present, value rotted) — warn only, never blocking
    # and never rewritten. Printed here, before teardown, alongside the other preflight
    # findings above.
    local stale_findings
    declare -F check_stale_env_values >/dev/null && stale_findings=$(check_stale_env_values .env)
    if [ -n "$stale_findings" ]; then
        echo -e "${YELLOW}⚠️  .env has settings that look present but whose VALUE has gone stale:${NC}"
        echo "$stale_findings"
        echo -e "${YELLOW}   Your .env was NOT modified — update these manually before/after upgrading.${NC}"
        echo ""
    fi
}

preflight_print_refusal() {
    echo -e "${RED}❌ This release enforces production secrets that your .env does not satisfy.${NC}"
    echo -e "${RED}   Refusing to upgrade — your current stack is untouched and still running.${NC}"
    echo ""
    for p in "${PREFLIGHT_PROBLEMS[@]}"; do echo "   • $p"; done
    echo ""
    echo -e "${YELLOW}Why now:${NC} security enforcement moved from fail-open to fail-closed."
    echo "  Previously ENVIRONMENT defaulted to \"development\", so these checks were skipped"
    echo "  on any deployment that never set it. They now apply by default."
    echo ""
    echo -e "${YELLOW}To fix:${NC}"
    if [ "$PREFLIGHT_REDIS_MISSING" = true ]; then echo "  echo \"REDIS_PASSWORD=\$(openssl rand -hex 16)\" >> .env"; fi
    echo "  # then re-run: ./opentranscribe.sh update"
    echo ""
    echo "  A single-user install on a trusted network can instead set ENVIRONMENT=development,"
    echo "  but that disables every hardening control."
}

preflight_upgrade_env() {
    PREFLIGHT_PROBLEMS=()

    # Relaxed environments opt out of all of this, exactly as the backend does.
    local env_name
    env_name=$(read_env_value ENVIRONMENT | tr '[:upper:]' '[:lower:]')
    case "$env_name" in
        development | dev | testing | test | local) return 0 ;;
    esac
    preflight_check_secrets

    declare -F ot_require_service_credentials >/dev/null && { ot_require_service_credentials .env || return 1; }

    preflight_fix_scratch_permissions
    preflight_fix_state_volume_permissions

    preflight_print_notices

    [ ${#PREFLIGHT_PROBLEMS[@]} -eq 0 ] && return 0

    preflight_print_refusal
    return 1
}

# Recommend a database backup before the stack is torn down for an upgrade.
#
# The backend applies the new release's migrations on its first boot, and the chain is
# one-way: `update --rollback` refuses (or, forced, cannot read) a newer schema, and its
# remedy is "restore a backup taken before the upgrade". Nothing said to take one. A
# recommendation, not a prompt: `update` runs unattended (cron, the release rehearsal's
# phase 08), where a read would block or fail.
recommend_pre_upgrade_backup() {
    local newest="" f
    for f in ./backups/opentranscribe_backup_*.sql ./backups/opentranscribe_backup_*.sql.gpg; do
        [ -f "$f" ] || continue
        if [ -z "$newest" ] || [ "$f" -nt "$newest" ]; then newest="$f"; fi
    done
    echo -e "${YELLOW}💾 This upgrade migrates the database on first start, and migrations are one-way.${NC}"
    echo -e "${YELLOW}   Take a backup first if you have not: ./opentranscribe.sh backup${NC}"
    if [ -n "$newest" ]; then
        echo -e "${YELLOW}   Newest backup found: $newest${NC}"
    else
        echo -e "${YELLOW}   No backup found in ./backups.${NC}"
    fi
}

# Pull the images an upgrade needs, tolerating a pull failure ONLY when every one of
# them is already present locally.
#
# `docker compose pull` always contacts the registry — `pull_policy: never` does not
# apply to an explicit pull — so an upgrade to a tag that is not on Docker Hub aborts
# even when the images are sitting on the host. Two real cases:
#
#   1. The RELEASE REHEARSAL. It exists to prove an upgrade works BEFORE the images are
#      published; the tag it upgrades to is unpublished by definition. Without this, the
#      only way to make the upgrade scenario pass is to publish first — i.e. to publish
#      images before anything has shown they work, which is the exact thing the gate is
#      for. (Measured 2026-09-07: phase 08 died on `manifest for
#      davidamacey/opentranscribe-backend:v0.5.0 not found`.)
#   2. An operator upgrading offline or on a flaky link, having already `docker load`ed
#      or pre-pulled the images.
#
# ⚠️ It is NOT a silent fallback. Continuing is only allowed when every image the compose
# chain names is present locally — a missing one is still fatal — and it says loudly which
# images it is proceeding with, so "the pull failed" can never be mistaken for "the pull
# was not needed". A stale local image is the hazard here, and naming them is what lets an
# operator notice one.
compose_pull_for_upgrade() {
    local compose_files="$1"
    local -a compose_chain
    read -r -a compose_chain <<<"$compose_files"

    # A successful pull does not prove every image is here: compose reports "Skipped" and exits 0
    # for a service with a `build:` section whose image the registry lacks. That is how
    # `update --rollback` to v0.6.1 (which has no engine image) tore the stack down and then failed
    # to bring it up (2026-12-10). So the local-presence check below runs either way, BEFORE the
    # stack is stopped.
    local pulled=true
    docker compose "${compose_chain[@]}" pull || pulled=false

    local images missing=() img
    # Captured, never piped into a short-circuiting reader (SIGPIPE/pipefail rule).
    if ! images="$(docker compose "${compose_chain[@]}" config --images 2>/dev/null)"; then
        echo -e "${RED}❌ Image pull failed and the compose chain's image list could not be${NC}"
        echo -e "${RED}   read, so it cannot be shown that the images are present locally.${NC}"
        return 1
    fi

    while IFS= read -r img; do
        [ -n "$img" ] || continue
        docker image inspect "$img" >/dev/null 2>&1 || missing+=("$img")
    done <<<"$images"

    if [ ${#missing[@]} -gt 0 ]; then
        echo -e "${RED}❌ These images could not be pulled and are not available locally:${NC}"
        printf '   %s\n' "${missing[@]}" >&2
        echo -e "${RED}   Refusing to continue — the upgrade would start with missing images.${NC}"
        echo -e "${YELLOW}   Nothing was stopped. If the target release predates one of these services${NC}"
        echo -e "${YELLOW}   (this compose file is newer than it), changing the image tag alone cannot reach it.${NC}"
        return 1
    fi
    [ "$pulled" = true ] && return 0

    echo -e "${YELLOW}⚠️  Image pull failed, but every image this upgrade needs is already${NC}"
    echo -e "${YELLOW}   present locally. Continuing with the LOCAL images:${NC}"
    while IFS= read -r img; do
        [ -n "$img" ] || continue
        echo -e "${YELLOW}     $img${NC}"
    done <<<"$images"
    echo -e "${YELLOW}   If you expected a newer build, check your network and re-run.${NC}"
    return 0
}

# Refuse a version change that would start a data service on an OLDER version than the one that
# opened its volume. OpenSearch nodes cannot be downgraded at all, and Postgres cannot open a data
# directory of a newer major version: the stack would stop and then never come back. Compared before
# anything is stopped: the image each service's existing container runs (what opened the data) against
# the image the compose chain would start. A data-loss guard, not a version-order check, so
# --force-downgrade does not bypass it. A version that cannot be read (a digest-only or `latest` tag)
# is reported, not guessed. $1 is the compose file list.
refuse_data_service_downgrade() {
    local -a compose_chain
    read -r -a compose_chain <<<"$1"
    local svc cid running target have want refused=0
    for svc in opensearch postgres; do
        cid=$(docker compose "${compose_chain[@]}" ps -a -q "$svc" 2>/dev/null) || cid=""
        cid="${cid%%$'\n'*}"
        [ -n "$cid" ] || continue
        running=$(docker inspect --format '{{.Config.Image}}' "$cid" 2>/dev/null) || running=""
        target=$(docker compose "${compose_chain[@]}" config --images "$svc" 2>/dev/null) || target=""
        target="${target%%$'\n'*}"
        have=$(image_release_number "$running")
        want=$(image_release_number "$target")
        if [ -z "$have" ] || [ -z "$want" ]; then
            echo -e "${YELLOW}⚠️  Cannot compare the ${svc} versions (${running:-none} → ${target:-none}); not checked.${NC}"
            continue
        fi
        if [ "$svc" = postgres ]; then
            have="${have%%.*}"
            want="${want%%.*}"
        fi
        [ "$have" != "$want" ] || continue
        [ "$(printf '%s\n%s\n' "$have" "$want" | sort -V | head -n 1)" = "$want" ] || continue
        echo -e "${RED}❌ Refusing to move ${svc} from ${running} to ${target}.${NC}"
        echo -e "${RED}   ${svc} ${want} cannot open data written by ${svc} ${have}.${NC}"
        refused=1
    done
    if [ "$refused" -eq 1 ]; then
        echo -e "${YELLOW}   Nothing was stopped. The way back to the older release is a fresh install of it${NC}"
        echo -e "${YELLOW}   with BOTH backups restored (the database and the OpenSearch snapshot):${NC}"
        echo -e "${YELLOW}   https://docs.opentranscribe.app/docs/operations/upgrading-to-0-7-0#rolling-back-to-06x${NC}"
        echo -e "${YELLOW}   --force-downgrade does not bypass this: it would lose the data.${NC}"
        return 1
    fi
}

# The release number of an image reference (`opensearchproject/opensearch:3.10.1` -> 3.10.1,
# `postgres:17.12-alpine@sha256:...` -> 17.12), or nothing when its tag carries none.
image_release_number() {
    local ref="${1%%@*}" tag
    case "${ref##*/}" in *:*) tag="${ref##*:}" ;; *) return 0 ;; esac
    [[ $tag =~ ^v?([0-9]+(\.[0-9]+)*) ]] && printf '%s\n' "${BASH_REMATCH[1]}"
    return 0
}

# Bring the stack down for an upgrade, tolerating the stale-network race.
#
# `docker compose down` removes the containers and then the network. The daemon
# occasionally keeps a stale endpoint record for an already-removed container, so
# the network removal fails with "has active endpoints" even though every
# container is gone. compose reports that as an overall failure and, with the
# upgrade wired to abort on it, a routine `update` dies half-way -- containers
# down, nothing brought back up.
#
# A user cannot restart the Docker daemon to get out of that, so treat it for
# what it is: the teardown succeeded, only the cleanup of an empty network
# raced. Verify no containers remain, clear the network if it is genuinely
# empty, and continue. Any other failure is still fatal.
compose_down_for_upgrade() {
    local compose_files="$1"
    local -a compose_chain
    read -r -a compose_chain <<<"$compose_files"

    # Both upgrade arms reach this only after preflight_upgrade_env passed and before
    # anything is torn down: the last point where the advice can still be acted on.
    recommend_pre_upgrade_backup

    # Drain CUDA-holding workers before `down` reaches them (issue #782) -- the upgrade
    # path this function exists for is exactly the case named in that issue.
    ot_drain_gpu_workers "$compose_files"
    ot_stop_database "$compose_files"

    if docker compose "${compose_chain[@]}" down; then
        return 0
    fi

    # Count what THIS compose project still owns, via the same -f chain `down` just used. Two
    # earlier ways to find "the project" were both wrong: a `name=^opentranscribe-` filter misses
    # a service with no container_name, and reading the project label off the
    # first `opentranscribe-*` container picked up an unrelated `opentranscribe-homepage` site (its
    # own project) and reported "Teardown failed and 1 container(s) remain" on every upgrade, which
    # failed all three v0.6.0 upgrade rehearsal hops. `compose ps -a` is scoped to the project and
    # still sees every service after a partial teardown.
    local remaining
    remaining=$(docker compose "${compose_chain[@]}" ps -aq 2>/dev/null | wc -l)
    if [ "$remaining" -ne 0 ]; then
        echo -e "${RED}❌ Teardown failed and $remaining container(s) remain${NC}"
        return 1
    fi

    local net=opentranscribe_default
    if docker network inspect "$net" >/dev/null 2>&1; then
        local attached
        attached=$(docker network inspect "$net" --format '{{len .Containers}}' 2>/dev/null || echo 0)
        if [ "$attached" = "0" ]; then
            echo -e "${YELLOW}⚠️  Clearing stale empty network '$net' (daemon endpoint race)${NC}"
            docker network rm "$net" >/dev/null 2>&1 || true
        fi
    fi

    echo -e "${GREEN}✓ All containers removed; continuing upgrade${NC}"
    return 0
}

# Bring the stack up in phases, polling the backend's own /health rather than
# letting compose's dependency resolver decide when the backend is ready.
#
# Compose gives up on a `service_healthy` wait long before the backend's 600s
# start_period elapses on a populated database. Running the Alembic chain plus
# the model warm-preload on first boot after an upgrade routinely takes 60-120
# seconds; compose reports "dependency failed to start: container
# opentranscribe-backend is unhealthy" around the ~45s mark and SIGTERMs the
# backend MID-MIGRATION.
#
# Shared by `update` and `update-full`. It used to live inline in `update` only,
# so `update-full` — the command people run when crossing releases, and therefore
# the one MOST likely to run a long migration chain — did a bare `up -d` and was
# exposed to exactly this failure.
#
# Usage: perform_phased_restart "$compose_files"   (returns non-zero on failure)
perform_phased_restart() {
    local compose_files="$1"
    local -a compose_chain
    read -r -a compose_chain <<<"$compose_files"
    local backend_port waited max_wait state failure body checks

    ensure_engine_secret
    engine_whisper_slot_class "$(engine_models_dir)"
    backend_port=$(read_env_value BACKEND_PORT)
    backend_port="${backend_port:-5174}"

    # Phase 1: infrastructure + backend only, no dependents.
    echo -e "${BLUE}▶ Starting infrastructure + backend (phase 1/2)...${NC}"
    # `up backend` runs the one-shot `migrate` first; if it fails, backend is never created.
    if ! docker compose "${compose_chain[@]}" up -d postgres redis minio opensearch backend; then
        echo -e "${RED}❌ Could not start the backend. Migrate step log (exit 1 = migration failed, 3 = lock wait timed out, 4 = database unreachable):${NC}"
        docker compose "${compose_chain[@]}" logs --tail 40 migrate 2>&1 || true
        return 1
    fi

    # Phase 2: poll /health/ready, not /health: liveness answers before the schema is at head,
    # readiness only once PostgreSQL, Redis and the schema are (backend/app/api/health.py).
    # 15 minutes covers any realistic cold-boot migration path.
    echo -e "${BLUE}⏳ Waiting for backend to become healthy (up to 15 minutes)...${NC}"
    waited=0
    polls=0
    started=$SECONDS
    max_wait=$STACK_HEALTH_TIMEOUT
    failure="failed to become healthy within ${max_wait}s"
    while [ $waited -lt $max_wait ]; do
        if curl -sf --connect-timeout 2 --max-time 4 \
            "http://localhost:${backend_port}/health/ready" >/dev/null 2>&1; then
            echo -e "${GREEN}✓ Backend healthy after ${waited}s${NC}"
            failure=""
            break
        fi
        # Hard-fail detection: don't burn the full 15 minutes on a dead container. Asked through the
        # chain (this project's backend), never by container name: a --fresh overlay renames it.
        # Every fifth poll: `docker compose ps` costs more than the 1 s poll it rides on.
        if [ $((polls % 5)) -eq 0 ]; then
            state=$(docker compose "${compose_chain[@]}" ps -a --format '{{.State}}:{{.ExitCode}}' backend 2>/dev/null || true)
            case "$state" in
                exited:0 | restarting:*)
                    # Clean exit or restart-policy cycling; keep polling.
                    ;;
                exited:*)
                    failure="exited with non-zero code: $state"
                    break
                    ;;
            esac
        fi
        # 1 s, not 5 s: a backend that turned healthy just after a poll cost up to 5 s per upgrade.
        # The deadline is still max_wait seconds: the counter is raised to the real elapsed time
        # when the probes above made a poll slower than its sleep.
        sleep 1
        polls=$((polls + 1))
        waited=$((waited + 1))
        [ $((SECONDS - started)) -gt $waited ] && waited=$((SECONDS - started))
    done

    if [ -n "$failure" ]; then
        echo -e "${RED}❌ Backend ${failure}${NC}"
        # Name the failing dependency from one unfiltered read of the readiness body
        # ({"status":"not_ready","checks":{"postgres":"ok","schema":"..."}}); no jq on an install.
        body=$(curl -s --connect-timeout 2 --max-time 4 "http://localhost:${backend_port}/health/ready" 2>/dev/null || true)
        checks=$(printf '%s' "$body" | sed -n 's/.*"checks"[[:space:]]*:[[:space:]]*{\([^}]*\)}.*/\1/p' | tr ',' '\n' |
            sed -E 's/^[[:space:]]*"([^"]+)"[[:space:]]*:[[:space:]]*"?([^"]*)"?[[:space:]]*$/\1: \2/' | grep -v ': ok$' || true)
        if [ -n "$checks" ]; then
            echo -e "${YELLOW}Not ready (/health/ready):${NC}"
            printf '  • %s\n' "$checks"
        elif [ -z "$body" ]; then
            echo -e "${YELLOW}The backend never answered /health/ready.${NC}"
        fi
        echo -e "${YELLOW}Last 40 lines of backend logs:${NC}"
        docker compose "${compose_chain[@]}" logs --tail 40 backend 2>&1 || true
        return 1
    fi

    # Phase 3: backend is healthy — safe to start everything else. Checked: this function runs as
    # an `if` condition, where `set -e` does not apply, so an unchecked failure here reported
    # "containers updated" with the frontend never created (rollback to v0.6.1, 2026-12-10).
    # `--wait` makes "healthy" mean the whole stack, which is what the one-shot cleanup below needs.
    echo -e "${BLUE}▶ Starting remaining services (phase 2/2)...${NC}"
    if ! docker compose "${compose_chain[@]}" up -d --wait --wait-timeout "$STACK_HEALTH_TIMEOUT"; then
        echo -e "${RED}❌ Could not start the remaining services, or they did not become healthy within ${STACK_HEALTH_TIMEOUT}s; see the compose error above.${NC}"
        return 1
    fi
    remove_finished_oneshots "$compose_files"

    # Report what actually came up, so an upgrade that silently ran the wrong
    # image is visible at the point of upgrade rather than weeks later.
    local running_version
    running_version=$(curl -fsS --connect-timeout 3 \
        "http://localhost:${backend_port}/api/version" 2>/dev/null |
        grep -o '"version"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | cut -d'"' -f4 || echo "")
    if [ -n "$running_version" ]; then
        echo -e "${GREEN}✓ Running version: ${running_version}${NC}"
    fi

    return 0
}

# Start the whole chain and block until every service is running or healthy, then remove the
# finished one-shots. `up --wait` also waits for a one-shot that another service depends on with
# `service_completed_successfully` (both `migrate` and `minio-init` have one), so on success they have
# exited. Shared by `start` and `restart`; `update` reaches the same state through
# perform_phased_restart.
up_wait_and_tidy() {
    local compose_files="$1"
    local -a compose_chain
    read -r -a compose_chain <<<"$compose_files"
    ensure_engine_secret
    engine_whisper_slot_class "$(engine_models_dir)"
    if ! docker compose "${compose_chain[@]}" up -d --wait --wait-timeout "$STACK_HEALTH_TIMEOUT"; then
        echo -e "${RED}❌ The stack did not become healthy within ${STACK_HEALTH_TIMEOUT}s.${NC}"
        docker compose "${compose_chain[@]}" ps -a 2>&1 || true
        echo -e "${YELLOW}   Setup jobs (migrate, minio-init) were kept for diagnosis: ./opentranscribe.sh logs <service>${NC}"
        return 1
    fi
    remove_finished_oneshots "$compose_files"
}

# Once the stack is healthy, save each finished one-shot's log to logs/<service>.log and remove its
# container (common.sh's ot_remove_finished_oneshots). An install whose common.sh predates it keeps
# the containers, exactly as before.
remove_finished_oneshots() {
    if declare -F ot_remove_finished_oneshots >/dev/null; then
        ot_remove_finished_oneshots "$1" logs
    fi
    return 0
}

# ===== access info =====

show_access_info() {
    # Source .env to get port values
    # shellcheck source=/dev/null
    source .env 2>/dev/null || true

    # Check if NGINX/HTTPS is configured
    local nginx_server_name=""
    nginx_server_name=$(read_env_value NGINX_SERVER_NAME)

    local https_enabled=false
    if nginx_overlay_ready; then
        https_enabled=true
    fi

    echo -e "${GREEN}🌐 Access Information:${NC}"

    if [ "$https_enabled" = true ]; then
        echo "  🔒 HTTPS Mode (via NGINX reverse proxy)"
        echo "  • Web Interface:     https://$nginx_server_name"
        echo "  • Documentation:     https://$nginx_server_name/docs/"
        echo "  • API:               https://$nginx_server_name/api"
        echo "  • API Documentation: https://$nginx_server_name/api/docs"
        echo "  • Flower Dashboard:  https://$nginx_server_name/flower/"
        echo "  • MinIO Console:     https://$nginx_server_name/minio/"
        echo ""
        echo -e "${YELLOW}📝 Note: Add '$nginx_server_name' to your DNS or /etc/hosts${NC}"
        echo -e "${YELLOW}   Install nginx/ssl/ca.crt on client devices once to avoid browser warnings${NC}"
    else
        echo "  • Web Interface:     http://localhost:${FRONTEND_PORT:-5173}"
        echo "  • Documentation:     http://localhost:${FRONTEND_PORT:-5173}/docs/"
        echo "  • API Documentation: http://localhost:${BACKEND_PORT:-5174}/docs"
        echo "  • API Endpoint:      http://localhost:${BACKEND_PORT:-5174}/api"
        echo "  • Flower Dashboard:  http://localhost:${FLOWER_PORT:-5175}/flower"
        echo "  • MinIO Console:     http://localhost:${MINIO_CONSOLE_PORT:-5179}"
        if [ -z "$nginx_server_name" ]; then
            echo ""
            echo -e "${YELLOW}💡 For HTTPS (required for mic recording from other devices):${NC}"
            echo -e "${YELLOW}   Run: ./opentranscribe.sh setup-ssl${NC}"
        fi
    fi
    echo ""
    echo -e "${YELLOW}⏳ Please wait a moment for all services to initialize...${NC}"
}

# ===== command dispatch =====

function show_help {
    echo -e "${BLUE}OpenTranscribe Management Script${NC}"
    echo ""
    echo "Usage: ./opentranscribe.sh [command]"
    echo ""
    echo "Commands:"
    echo "  start         Start all services"
    echo "  stop          Stop all services"
    echo "  restart       Restart all services"
    echo "  status        Show container status"
    echo "  compose-files Print the resolved 'docker compose -f ...' chain"
    echo "  download-models [group]"
    echo "                Fetch model assets not bundled in the images (engine models included)."
    echo "                'password-blocklist' installs the"
    echo "                breached-password list (a few hours, needs internet); omit for the models."
    echo "  logs [svc]    View logs (all or specific service)"
    echo "  update        Pull latest Docker images and restart (run 'backup' first)"
    echo "  update-full   Update images AND configuration files (--allow-unsigned, --allow-downgrade)"
    echo "  clean         Remove all volumes and data (CAUTION)"
    echo "  backup        Backup the database (optional --encrypt)"
    echo "  restore       Restore the database from a backup file (see --help below)"
    echo "  shell [svc]   Open shell in container (default: backend)"
    echo "  config        Show current configuration"
    echo "  health        Check service health"
    echo "  setup-ssl     Set up HTTPS (local CA + server certificate)"
    echo "  version       Show version and check for updates"
    echo "  footprint [set <name>]"
    echo "                Show the deployment footprint (tiny, small, standard), or switch to"
    echo "                another one: refused while a job is queued or running; backs up .env"
    echo "  doctor        Check Docker, GPU, disk, ports, models, health, footprint and files"
    echo "  help          Show this help message"
    echo ""
    echo "Examples:"
    echo "  ./opentranscribe.sh start"
    echo "  ./opentranscribe.sh logs backend"
    echo "  ./opentranscribe.sh compose-files    # which overlays did it pick?"
    echo "  ./opentranscribe.sh download-models password-blocklist  # breached-password list"
    echo "  ./opentranscribe.sh update           # Update containers only"
    echo "  ./opentranscribe.sh update-full      # Update everything"
    echo "  ./opentranscribe.sh backup           # Dump the database to ./backups"
    echo "  ./opentranscribe.sh restore --yes ./backups/opentranscribe_backup_....sql"
    echo "  ./opentranscribe.sh setup-ssl"
    echo "  ./opentranscribe.sh footprint set small  # home layout: fewer, merged workers"
    echo "  ./opentranscribe.sh doctor"
    echo ""
}

cmd_start() {
    check_environment
    # First, before any fix below touches the install: the Compose floor, then the layout move.
    migrate_install_layout release-manifest.txt "" layout_stop_stack || exit 1
    declare -F ot_require_service_credentials >/dev/null && { ot_require_service_credentials .env || exit 1; }
    # `|| true`: same set -e / exit-7-remedy hazard: a failing
    # fix call — a failed fix here must not abort this command before the actual
    # `docker compose` step runs and reports its own, more specific error.
    fix_model_cache_permissions || true
    # Same first-run fix as opentr.sh's start_app()/reset_and_init() (issue #614):
    # a genuinely fresh `cp .env.example .env` ships MINIO_KMS_SECRET_KEY as an
    # unusable placeholder, which crash-loops MinIO on its very first boot. #613
    # promoted this script to the real production entry point, so it needs the
    # same first-run protection -- guarded (not require_db_helpers' hard failure)
    # because an install whose scripts/lib/common.sh predates this fix should still be
    # able to `start`; it just doesn't get the auto-fix and hits the pre-existing
    # MinIO KMS error, exactly as it did before common.sh was ever sourced here.
    if declare -F ensure_minio_kms_secret >/dev/null; then
        ensure_minio_kms_secret ".env" || exit 1
    fi
    # Unconditional owner-only lock (issue #857) -- not reachable via
    # ensure_minio_kms_secret alone once a real key is already in place.
    # Same guard rationale as above: an install whose scripts/lib/common.sh
    # predates this fix should still be able to `start`, just without it.
    if declare -F ensure_env_permissions >/dev/null; then
        ensure_env_permissions ".env"
    fi
    echo -e "${YELLOW}🚀 Starting OpenTranscribe...${NC}"
    # Plain statement, not `$(...)`: get_compose_files() calls arm64_deployment_preflight
    # too, but from inside a command substitution, where the DEPLOYMENT_MODE export dies
    # with the subshell. `docker compose up` below interpolates ${BACKEND_LITE_IMAGE}/
    # ${DEPLOYMENT_MODE} itself, so the export has to exist in THIS shell as well.
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    warn_engine_models_missing
    up_wait_and_tidy "$compose_files" || exit 1
    echo -e "${GREEN}✅ OpenTranscribe started!${NC}"
    show_access_info
}

cmd_stop() {
    check_environment
    echo -e "${YELLOW}🛑 Stopping OpenTranscribe...${NC}"
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    ot_drain_gpu_workers "$compose_files"
    ot_stop_database "$compose_files"
    docker compose "${compose_chain[@]}" down
    echo -e "${GREEN}✅ OpenTranscribe stopped${NC}"
}

cmd_restart() {
    check_environment
    migrate_install_layout release-manifest.txt "" layout_stop_stack || exit 1
    # `|| true`: same set -e / exit-7-remedy hazard: a failing
    # fix call — a failed fix here must not abort this command before the actual
    # `docker compose` step runs and reports its own, more specific error.
    fix_model_cache_permissions || true
    echo -e "${YELLOW}🔄 Restarting OpenTranscribe...${NC}"
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    ot_drain_gpu_workers "$compose_files"
    ot_stop_database "$compose_files"
    docker compose "${compose_chain[@]}" down
    up_wait_and_tidy "$compose_files" || exit 1
    echo -e "${GREEN}✅ OpenTranscribe restarted!${NC}"
    show_access_info
}

cmd_status() {
    check_environment
    echo -e "${BLUE}📊 Container Status:${NC}"
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    docker compose "${compose_chain[@]}" ps
}

cmd_compose_files() {
    # Print the resolved `-f` chain on stdout, and nothing else.
    #
    # get_compose_files() is the SINGLE owner of overlay selection — GPU vs
    # CPU-only, nginx, scheduled backup — but every other arm
    # consumed it internally, so there was no way to ASK what it chose. Two
    # consequences this arm exists to remove:
    #
    #   * A support request ("why is my GPU not being used?") had to be
    #     answered by inference. Now: `./opentranscribe.sh compose-files`.
    #   * The release rehearsal hand-built its own parallel `-f` list rather
    #     than driving this one, so the whole selection layer was never
    #     exercised by a release gate and had already drifted. See
    #     scripts/release-tests/REHEARSAL_ALIGNMENT_PLAN.md.
    #
    # The selection banners get_compose_files() prints go to stderr, so stdout
    # is exactly the chain and stays composable:
    #   docker compose $(./opentranscribe.sh compose-files 2>/dev/null) ps
    check_environment
    apply_deployment_pins
    get_compose_files
}

# footprint [set <name>]: shared with opentr.sh (scripts/lib/doctor.sh); restarts through cmd_restart.
cmd_footprint() {
    check_environment
    require_footprint_helpers
    shift
    footprint_command "./opentranscribe.sh" cmd_restart "$@"
}

# doctor: read-only checks, one fix printed per failed check (scripts/lib/doctor.sh).
cmd_doctor() {
    check_environment
    require_footprint_helpers
    doctor_run "./opentranscribe.sh"
}

require_footprint_helpers() {
    if ! declare -F footprint_command >/dev/null || ! declare -F footprint_value >/dev/null; then
        echo -e "${RED}❌ scripts/lib/doctor.sh or scripts/lib/footprint.sh is missing: run './opentranscribe.sh update-full'${NC}" >&2
        exit 1
    fi
}

cmd_download_models() {
    check_environment
    model_group="${2:-}"
    case "$model_group" in
        "" | all)
            if [ ! -f scripts/ops/download-models.sh ]; then
                echo -e "${RED}❌ scripts/ops/download-models.sh not found.${NC}"
                echo -e "${YELLOW}   Fix with: ./opentranscribe.sh update-full${NC}"
                exit 1
            fi
            dl_cache_dir=$(read_env_value MODEL_CACHE_DIR)
            bash scripts/ops/download-models.sh "${dl_cache_dir:-./models}"
            ;;
        password-blocklist)
            if [ ! -f scripts/ops/download-password-blocklist.sh ]; then
                echo -e "${RED}❌ scripts/ops/download-password-blocklist.sh not found.${NC}"
                echo -e "${YELLOW}   Fix with: ./opentranscribe.sh update-full${NC}"
                exit 1
            fi
            dl_cache_dir=$(read_env_value MODEL_CACHE_DIR)
            bash scripts/ops/download-password-blocklist.sh "${dl_cache_dir:-./models}"
            ;;
        *)
            echo -e "${RED}❌ Unknown model group: '${model_group}'${NC}"
            echo "   Known groups: password-blocklist"
            echo "   Omit the group to download the full model set."
            exit 1
            ;;
    esac
}

cmd_logs() {
    check_environment
    service=${2:-}
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"

    if declare -F footprint_logs_hint >/dev/null && footprint_logs_hint ./opentranscribe.sh "$service" "${compose_chain[1]}"; then
        return 0
    fi
    if [ -z "$service" ]; then
        echo -e "${BLUE}📋 Showing all logs (Ctrl+C to exit):${NC}"
        docker compose "${compose_chain[@]}" logs -f
    else
        echo -e "${BLUE}📋 Showing logs for $service (Ctrl+C to exit):${NC}"
        docker compose "${compose_chain[@]}" logs -f "$service"
    fi
}

update_parse_args() {
    UPDATE_TARGET_VERSION=""
    UPDATE_ROLLBACK=false
    UPDATE_FORCE_DOWNGRADE=false
    while [ $# -gt 0 ]; do
        case "$1" in
            --version)
                # `shift 2` with no value left fails under set -e and killed the script silently.
                if [ $# -lt 2 ] || [ -z "$2" ]; then
                    echo -e "${RED}❌ --version needs a value, e.g. --version v0.7.0${NC}"
                    exit 2
                fi
                UPDATE_TARGET_VERSION="$2"
                shift 2
                ;;
            --rollback)
                UPDATE_ROLLBACK=true; shift
                ;;
            --force-downgrade)
                UPDATE_FORCE_DOWNGRADE=true; shift
                ;;
            *)
                echo -e "${YELLOW}⚠️  Unknown argument: $1 (ignored)${NC}"; shift
                ;;
        esac
    done
}

update_resolve_rollback_target() {
    # Deliberately NOT read_env_value: that helper anchors on `^KEY=`, and this
    # key is written commented-out (`^# *OT_PREVIOUS_IMAGE_TAG=`) by design (it's a
    # rollback marker, not an active setting) -- not worth a second helper parameter
    # for this one caller.
    UPDATE_TARGET_VERSION=$(grep -E '^# *OT_PREVIOUS_IMAGE_TAG=' .env 2>/dev/null | cut -d= -f2 | tr -d ' "' | head -1 || true)
    if [ -z "$UPDATE_TARGET_VERSION" ]; then
        echo -e "${RED}❌ No previous version recorded — nothing to roll back to.${NC}"
        echo -e "${YELLOW}   A rollback target is only recorded by a prior 'update --version'.${NC}"
        echo -e "${YELLOW}   Use: ./opentranscribe.sh update --version vX.Y.Z${NC}"
        exit 1
    fi
    echo -e "${YELLOW}⏪ Rolling back: $UPDATE_CURRENT_TAG → $UPDATE_TARGET_VERSION${NC}"
    echo -e "${YELLOW}⚠️  The migration chain is ONE-WAY. Rolling the images back does NOT${NC}"
    echo -e "${YELLOW}   revert the database. Restore a backup taken before the upgrade if${NC}"
    echo -e "${YELLOW}   the newer schema is not readable by $UPDATE_TARGET_VERSION.${NC}"
}

# Refuse a downgrade unless asked twice. Newer releases add columns and tables the older image
# does not know about; the chain does not go backwards. Only two release versions have an order:
# `latest`, a local `otfresh-<name>` build or a `dev-<sha>` tag has none (sort -V ranked them below
# every vX.Y.Z and refused the move), so for those the check says it does not apply.
update_refuse_unforced_downgrade() {
    [ "$UPDATE_ROLLBACK" = false ] && [ "$UPDATE_FORCE_DOWNGRADE" = false ] || return 0
    local release='^v?[0-9]+\.[0-9]+\.[0-9]+' older
    if ! [[ $UPDATE_CURRENT_TAG =~ $release && $UPDATE_TARGET_VERSION =~ $release ]]; then
        echo -e "${YELLOW}ℹ️  $UPDATE_CURRENT_TAG → $UPDATE_TARGET_VERSION: not two release versions, so no downgrade check${NC}"
        return 0
    fi
    older=$(printf '%s\n%s\n' "${UPDATE_CURRENT_TAG#v}" "${UPDATE_TARGET_VERSION#v}" | sort -V | head -1)
    if [ "$older" = "${UPDATE_TARGET_VERSION#v}" ] && [ "$UPDATE_TARGET_VERSION" != "$UPDATE_CURRENT_TAG" ]; then
        echo -e "${RED}❌ Refusing to downgrade $UPDATE_CURRENT_TAG → $UPDATE_TARGET_VERSION${NC}"
        echo -e "${YELLOW}   The migration chain is one-way. Use --rollback (which warns${NC}"
        echo -e "${YELLOW}   about the database) or --force-downgrade if you are certain.${NC}"
        exit 1
    fi
}

# In-place sed on .env that works on GNU and BSD (macOS) sed: only a suffix glued to -i is
# portable. The suffix is unique to this process so cleaning it up can never delete a
# .env.bak the operator keeps on purpose.
sed_env_inplace() {
    local suffix=".ot-sed.$$"
    sed -i"$suffix" "$1" .env && rm -f ".env$suffix"
}

# Append a line to .env, first terminating a last line that has no newline; otherwise the
# new key is glued onto the previous value and both are lost.
append_env_line() {
    if [ -s .env ] && [ -n "$(tail -c1 .env)" ]; then
        printf '\n' >>.env
    fi
    printf '%s\n' "$1" >>.env
}

# Record where we came from so --rollback has a target, then pin the new tag.
update_pin_image_tag() {
    if grep -q '^# *OT_PREVIOUS_IMAGE_TAG=' .env; then
        sed_env_inplace "s|^# *OT_PREVIOUS_IMAGE_TAG=.*|# OT_PREVIOUS_IMAGE_TAG=${UPDATE_CURRENT_TAG}|"
    else
        append_env_line "# OT_PREVIOUS_IMAGE_TAG=${UPDATE_CURRENT_TAG}"
    fi
    if grep -q '^OT_IMAGE_TAG=' .env; then
        sed_env_inplace "s|^OT_IMAGE_TAG=.*|OT_IMAGE_TAG=${UPDATE_TARGET_VERSION}|"
    else
        append_env_line "OT_IMAGE_TAG=${UPDATE_TARGET_VERSION}"
    fi
    echo -e "${GREEN}✓ Pinned OT_IMAGE_TAG=${UPDATE_TARGET_VERSION} (was ${UPDATE_CURRENT_TAG})${NC}"
    echo -e "${YELLOW}📥 Updating to ${UPDATE_TARGET_VERSION}...${NC}"
}

# --rollback preflight (issue #610's companion, the mirror-image gap): an
# OLDER image booting against a NEWER schema it cannot read fails with a
# cryptic "Can't locate revision identified by '<head>'" -> SystemExit(1).
# Alembic's migration chain has no forward-compat story, so check BEFORE
# tearing anything down, not after. Read the live head now, while postgres
# is still up — compose_down_for_upgrade takes the WHOLE stack
# down, postgres included, so this is the last point a plain
# `docker compose exec postgres` can reach it.
update_check_rollback_compat() {
    local rollback_live_head
    local -a rollback_chain
    read -r -a rollback_chain <<<"$1"
    rollback_live_head=$(docker compose "${rollback_chain[@]}" exec -T postgres psql -tA \
        -U "${POSTGRES_USER:-postgres}" "${POSTGRES_DB:-opentranscribe}" \
        -c 'SELECT version_num FROM alembic_version;' 2>/dev/null | tr -d '[:space:]')

    if [ -z "$rollback_live_head" ]; then
        echo -e "${YELLOW}⚠️  Could not read the live database's alembic head — skipping the${NC}"
        echo -e "${YELLOW}   rollback-compatibility check (postgres may not be running).${NC}"
    # Ask the TARGET image whether it knows that revision (every backend image ships /app/alembic/versions).
    # `compose run migrate` resolves the image this chain will start (OT_IMAGE_TAG is the target by now):
    # the lite image on a lite install and any BACKEND_*_IMAGE override, never a hard-coded full/CUDA image.
    elif ! docker compose "${rollback_chain[@]}" run --rm --no-deps -T --entrypoint sh migrate -c \
        "grep -lq 'revision = \"${rollback_live_head}\"' /app/alembic/versions/*.py" \
        >/dev/null 2>&1; then
        echo -e "${RED}❌ Refusing to roll back to ${UPDATE_TARGET_VERSION}: the database is at${NC}"
        echo -e "${RED}   ${rollback_live_head}, which ${UPDATE_TARGET_VERSION} does not know.${NC}"
        echo -e "${YELLOW}   Restore a pre-upgrade backup first — it leaves services stopped for${NC}"
        echo -e "${YELLOW}   you to choose the image (issue #610):${NC}"
        echo -e "${YELLOW}     ./opentranscribe.sh restore <backup>${NC}"
        echo -e "${YELLOW}   then re-run this command. Override with --force-downgrade if certain.${NC}"
        exit 1
    fi
}

# The teardown/pull/restart sequence shared by `update` and `update-full`.
# $1 the compose chain. Any further arguments are a command to run after every refusal and the
# pull but before the teardown (update-full's layout move, which stops the stack itself), so a
# refused upgrade leaves the running stack exactly as it was. The chain is resolved again after it:
# the move can take a file the old chain named.
run_upgrade_sequence() {
    local compose_files="$1"
    shift || true

    preflight_upgrade_env || exit 1
    refuse_data_service_downgrade "$compose_files" || exit 1
    compose_pull_for_upgrade "$compose_files" || exit 1
    if [ "$#" -gt 0 ]; then
        "$@" || exit 1
        compose_files=$(get_compose_files)
    fi
    compose_down_for_upgrade "$compose_files" || exit 1
    [ -z "${UPDATE_TARGET_VERSION:-}" ] || update_pin_image_tag

    if ! perform_phased_restart "$compose_files"; then
        echo -e "${RED}❌ Upgrade did not complete successfully.${NC}"
        echo -e "${YELLOW}   See https://docs.opentranscribe.app/docs/operations/upgrading#common-upgrade-issues${NC}"
        echo -e "${YELLOW}   for recovery steps, or run './opentranscribe.sh logs backend' for details.${NC}"
        exit 1
    fi
}

cmd_update() {
    check_environment
    # `|| true`: same set -e / exit-7-remedy hazard: a failing
    # fix call — a failed fix here must not abort this command before the actual
    # `docker compose` step runs and reports its own, more specific error.
    fix_model_cache_permissions || true

    # Optional target: `update --version vX.Y.Z` moves this install to a
    # specific release; `--rollback` returns it to the previous one. Both
    # work by rewriting OT_IMAGE_TAG in .env (compose reads ${OT_IMAGE_TAG:-latest}), but only
    # after every refusal and the pull; until then the exported variable stands in for it.
    shift || true
    update_parse_args "$@"

    UPDATE_CURRENT_TAG=$(read_env_value OT_IMAGE_TAG)
    UPDATE_CURRENT_TAG="${UPDATE_CURRENT_TAG:-latest}"

    apply_deployment_pins
    local compose_files
    compose_files=$(get_compose_files)

    if [ "$UPDATE_ROLLBACK" = true ]; then
        update_resolve_rollback_target
    fi

    if [ -n "$UPDATE_TARGET_VERSION" ]; then
        # Only a bare release number gains its `v`; a recorded `latest` or `otfresh-<name>` stays as written.
        case "$UPDATE_TARGET_VERSION" in [0-9]*) UPDATE_TARGET_VERSION="v${UPDATE_TARGET_VERSION}" ;; esac
        # The tag is spliced into a sed replacement, .env, an image reference and a `sh -c`
        # run inside the target image, so only characters a tag can contain are accepted.
        case "$UPDATE_TARGET_VERSION" in
            *[!A-Za-z0-9._-]*)
                echo -e "${RED}❌ Not a valid release tag: ${UPDATE_TARGET_VERSION}${NC}"
                exit 2
                ;;
        esac
        update_refuse_unforced_downgrade
        export OT_IMAGE_TAG="$UPDATE_TARGET_VERSION"
        if [ "$UPDATE_ROLLBACK" = true ] && [ "$UPDATE_FORCE_DOWNGRADE" = false ]; then
            update_check_rollback_compat "$compose_files"
        fi
    else
        echo -e "${YELLOW}📥 Updating to the newest images for tag '${UPDATE_CURRENT_TAG}'...${NC}"
    fi

    run_upgrade_sequence "$compose_files"

    echo -e "${GREEN}✅ OpenTranscribe containers updated!${NC}"
    echo ""
    echo -e "${YELLOW}💡 Tip: Run './opentranscribe.sh update-full' to also update scripts and config files${NC}"
    show_access_info
}

# Fetch release-manifest.txt for $1 (the config ref). Sets MANIFEST_BORROWED=1 when the file had
# to come from the default branch because the pinned ref predates it.
#
# The artifact list comes from release-manifest.txt, not from a list
# hardcoded here. See that file's header for the two silent-breakage bugs
# the old duplicated lists caused (missing docker-compose.yml on upgrade,
# missing optional overlay on fresh install).
# Releases published before release-manifest.txt existed have no list to read, and
# following the pin means we now ask them for one. Borrow the list from the
# default branch in that case — the ARTIFACTS still come from $GITHUB_RAW, i.e. the
# pinned release, so this cannot un-pin the install. Same fallback as
# setup-opentranscribe.sh's download_release_manifest_artifacts(); see issue #683.
#
# issue #723: a borrowed manifest is NEWER than $BRANCH, so it can list a REQUIRED
# entry that tag never shipped (NOTICE, added required in 91128ecb). `optional`
# alone does not absorb that — it only helps entries someone remembered to flag,
# and a required-on-principle file is deliberately never flagged optional. So once
# the manifest is known to be borrowed, a download failure for ANY entry means
# "this tag predates the file" and is skipped rather than fatal.
update_fetch_manifest() {
    local branch="$1" github_raw="$2" fallback_branch
    MANIFEST_BORROWED=0
    echo "  Downloading release-manifest.txt..."
    if ! curl -fsSL "$github_raw/release-manifest.txt" -o release-manifest.txt.new; then
        rm -f release-manifest.txt.new
        fallback_branch=$(resolve_default_branch)

        # A signed release carries its own manifest in the signed list, so a missing one is a failure,
        # never a reason to take an unsigned list from another branch.
        if [ "${RELEASE_SIGNING_MODE:-}" = unsigned ] && [ -n "$fallback_branch" ] && [ "$fallback_branch" != "$branch" ] &&
            curl -fsSL "${OPENTRANSCRIBE_RAW_BASE:-https://raw.githubusercontent.com/attevon-llc/OpenTranscribe}/${fallback_branch}/release-manifest.txt" \
                -o release-manifest.txt.new; then
            MANIFEST_BORROWED=1
            echo -e "  ${YELLOW}⚠️${NC}  $branch predates release-manifest.txt — using the file list from '${fallback_branch}'."
            echo -e "     Config files are still downloaded from $branch; files that release"
            echo -e "     does not have are skipped, whether or not the manifest marks them optional."
        else
            rm -f release-manifest.txt.new
            echo -e "  ${RED}✗${NC} could not fetch release-manifest.txt from $branch"
            echo -e "  ${YELLOW}Refusing to update config files from an unknown artifact list.${NC}"
            echo -e "  ${YELLOW}Use './opentranscribe.sh update' to update images only.${NC}"
            exit 1
        fi
    fi
    if ! release_signing_check_staged release-manifest.txt.new release-manifest.txt; then
        rm -f release-manifest.txt.new
        exit 1
    fi
    # Stays staged: it replaces the live manifest together with the artifacts, never before them.
    release_stage_add release-manifest.txt ""
}

# Stage one manifest artifact ($1 path, $2 flags) from $3 (raw base URL) as <path>.new and verify it;
# nothing live is replaced here (update_download_manifest_artifacts commits once every file passed).
# Echoes the result line and returns 1 only for a REQUIRED artifact that failed or a file that failed
# verification, including an optional one.
update_download_artifact() {
    local artifact_path="$1" artifact_flags="$2" github_raw="$3" branch="$4"
    local artifact_dir
    artifact_dir=$(dirname "$artifact_path")
    [ "$artifact_dir" = "." ] || mkdir -p "$artifact_dir"

    # -s: an empty 200 body must not replace a working file (the installer checks the same).
    # The signed list decides what exists: an unlisted path is never fetched, and a listed one whose
    # bytes differ from the signed hash is a hard failure even when optional.
    local signed=1
    if release_signing_unlisted "$artifact_path"; then
        signed=0
    fi
    if [ "$signed" -eq 1 ] && curl -fsSL "$github_raw/$artifact_path" -o "${artifact_path}.new" && [ -s "${artifact_path}.new" ]; then
        if ! release_signing_check_staged "${artifact_path}.new" "$artifact_path"; then
            rm -f "${artifact_path}.new"
            return 1
        fi
        release_stage_add "$artifact_path" "$artifact_flags"
        echo -e "  ${GREEN}✓${NC} $artifact_path"
        return 0
    fi
    rm -f "${artifact_path}.new"
    [ "$signed" -eq 1 ] || echo -e "  ${YELLOW}ℹ${NC}  $artifact_path is not in the signed release file list"
    case ",$artifact_flags," in
        *,optional,*)
            echo -e "  ${YELLOW}⚠️${NC} $artifact_path (optional, not in this release)"
            ;;
        *)
            if [ "$MANIFEST_BORROWED" -eq 1 ]; then
                echo -e "  ${YELLOW}⚠️${NC} $artifact_path (required by a newer manifest, but $branch predates it — skipped)"
            else
                echo -e "  ${RED}✗${NC} $artifact_path (REQUIRED — download failed)"
                return 1
            fi
            ;;
    esac
    return 0
}

# Walk the staged release manifest and stage every non-`preserve` artifact, then install them all
# together. Exits 1, with every staged file deleted and the previous install untouched, when any
# required one failed or any file failed verification: a partial config set is worse than the old one.
update_download_manifest_artifacts() {
    local branch="$1" github_raw="$2"
    local update_failed=0 manifest_line artifact_path artifact_flags
    while IFS= read -r manifest_line || [ -n "$manifest_line" ]; do
        # Strip comments and blanks.
        case "$manifest_line" in '' | '#'*) continue ;; esac

        artifact_path=$(printf '%s' "$manifest_line" | cut -f1 | tr -d '[:space:]')
        artifact_flags=$(printf '%s' "$manifest_line" | cut -s -f2)
        [ -n "$artifact_path" ] || continue

        case ",$artifact_flags," in *,preserve,*) continue ;; esac

        update_download_artifact "$artifact_path" "$artifact_flags" "$github_raw" "$branch" || update_failed=1
    done <release-manifest.txt.new

    if [ "$update_failed" -ne 0 ]; then
        release_stage_discard
        echo ""
        echo -e "${RED}❌ One or more required files failed to download or verify.${NC}"
        echo -e "${YELLOW}Nothing was changed: the previous files are all still in place.${NC}"
        exit 1
    fi
    release_stage_commit
}

# Report new .env keys rather than touching the user's .env. A release that
# adds a required setting is otherwise invisible: Settings uses
# extra="ignore", so a missing var is silently defaulted, not an error.
#
# issue #709: that report only sees a key that is ABSENT. Also flag a key
# that is PRESENT but whose VALUE has rotted (scripts/lib/stale-env-values.sh
# lists the seeded cases). Same warn-only, never-rewrite contract;
# run before teardown.
update_report_env_drift() {
    local new_keys stale_findings
    if [ -f .env ] && [ -f .env.example ]; then
        new_keys=$(grep -oE '^[A-Z_][A-Z0-9_]*=' .env.example 2>/dev/null | tr -d '=' | sort -u |
            while read -r key; do
                grep -qE "^${key}=" .env || echo "  • $key"
            done)
        if [ -n "$new_keys" ]; then
            echo ""
            echo -e "${YELLOW}📋 New settings in this release (your .env was NOT modified):${NC}"
            echo "$new_keys"
            echo -e "${YELLOW}   Defaults apply unless you add them to .env (FLOWER_PASSWORD and MinIO encryption are required in production) — see .env.example.${NC}"
        fi
    fi

    if [ -f .env ] && declare -F check_stale_env_values >/dev/null; then
        stale_findings=$(check_stale_env_values .env)
        if [ -n "$stale_findings" ]; then
            echo ""
            echo -e "${YELLOW}⚠️  Settings in .env whose VALUE has gone stale (your .env was NOT modified):${NC}"
            echo "$stale_findings"
        fi
    fi
    declare -F update_report_admin_editable_env >/dev/null && update_report_admin_editable_env
    return 0
}

# .env lines the admin UI now edits (plan 04 ENV-3). The list is generated from the settings
# registry (scripts/lib/admin-editable-env.txt, scripts/build/generate-env-reference.py); a
# value in .env still applies until an admin saves one. Lists only, never edits the file.
update_report_admin_editable_env() {
    local list=./scripts/lib/admin-editable-env.txt editable
    [ -f .env ] && [ -f "$list" ] || return 0
    editable=$(grep -v '^#' "$list" | while IFS=$'\t' read -r key page; do
        # `if`, not `&&`: the loop's status is its last command's, and under `set -e` a last key
        # that .env does not set would end the whole update here, silently.
        if [ -n "$key" ] && grep -qE "^${key}=" .env; then echo "  • $key (Settings: $page)"; fi
    done)
    if [ -n "$editable" ]; then
        echo ""
        echo -e "${BLUE}ℹ️  Settings in your .env that the admin UI now edits (your .env was NOT modified):${NC}"
        echo "$editable"
        echo -e "${BLUE}   The .env value applies until an admin saves one in the UI.${NC}"
    fi
    return 0
}

# A release can introduce a NEW model (v0.5.0 adds the chat reranker and
# the content-redaction weights). Nothing in the upgrade path fetches it:
#
#   * Online deployments self-heal — the model lazy-downloads from
#     HuggingFace on first use, so the only symptom is a long pause the
#     first time someone touches that feature.
#   * OFFLINE deployments do not. deploy/compose/docker-compose.offline.yml sets
#     HF_HUB_OFFLINE=1, so a newly-required model that is not already in
#     the cache is a hard failure with no network to recover from.
#
# So say so, and make refreshing the cache one command rather than
# something the user has to know about.
update_print_model_cache_note() {
    if [ -f scripts/ops/download-models.sh ]; then
        echo ""
        echo -e "${BLUE}🧠 Model cache${NC}"
        echo "  This release may need engine models your cache does not have yet."
        echo "  The engine never downloads a model on first use: until its models are fetched"
        echo "  and verified it is not ready, and uploads stay in processing. Fetch them now:"
        echo "    ./opentranscribe.sh download-models"
        echo "  Air-gapped: copy the models/ directory of a new offline package instead."
    fi
}

# Establish RELEASE_SIGNING_MODE for ref $1: `verified` (signed file list fetched and checked) or, only
# with --allow-unsigned and only for a ref that publishes no signed metadata, `unsigned`. Returns 1 when
# the update must not proceed.
# ===== release verifier =====
#
# update-full verifies a release with scripts/lib/release-verify.sh, but the documented upgrade from
# 0.6.x starts from an install that has only this file: 0.6.x shipped no verifier. So this script is
# the trust root and pins the verifier instead of copying it: OT_RELEASE_VERIFY_SHA256 is the SHA-256
# of that library with its keyring body left out (ot_verifier_digest), and the keyring that counts is
# this script's own. Both are written by scripts/release/signing-keys.sh sync, never by hand;
# `signing-keys.sh check` (release stage 30-verify) and test_manager_verifier_bootstrap.py fail when
# either is stale.

ot_release_keyring() {
    cat <<'OT_RELEASE_KEYRING'
# cosign.pub, fingerprint bc42333956c602c0a63596fe871e79ec81848b5ace274b8c01fdf8ad22129346
-----BEGIN PUBLIC KEY-----
MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEAuc52F5BTVLbVi9hkQTAkT3cIdFM
FfCH4UHvWpynis+XAOJMNEyUY0ItwRipe8/49R7wqdvzxBr+NSckDFpNLA==
-----END PUBLIC KEY-----
OT_RELEASE_KEYRING
}

OT_RELEASE_VERIFY_SHA256="62c281e601d0e7c25ab946c6cdc82913a5568ee66518fee462a262fcd4969c08"

# SHA-256 of verifier file $1 with the body of its keyring heredoc left out.
ot_verifier_digest() {
    awk '/<<.OT_RELEASE_KEYRING.$/ { print; skip = 1; next } /^OT_RELEASE_KEYRING$/ { skip = 0 } !skip { print }' "$1" |
        openssl dgst -sha256 | awk '{print $NF}'
}

# Load the verifier for ref $1 (raw base URL $2): the install's own copy when it matches the pin, else
# the release's, fetched over https only. A copy that does not match is never sourced. Returns 1 to refuse.
update_load_verifier() {
    local ref="$1" raw="$2" lib=scripts/lib/release-verify.sh copy rc=0
    if ! command -v openssl >/dev/null 2>&1; then
        echo -e "${RED}❌ openssl is required to verify the release signature and was not found.${NC}"
        return 1
    fi
    copy=$(mktemp "${TMPDIR:-/tmp}/ot-release-verify.XXXXXX") || return 1
    if ! { [ -f "$lib" ] && cp "$lib" "$copy" && [ "$(ot_verifier_digest "$copy")" = "$OT_RELEASE_VERIFY_SHA256" ]; }; then
        echo "  Fetching the release verifier for ${ref}..."
        if ! curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 30 \
            --max-filesize 1048576 "$raw/$lib" -o "$copy"; then
            echo -e "${RED}❌ Could not fetch the release verifier: $raw/$lib${NC}"
            rc=1
        elif [ "$(ot_verifier_digest "$copy")" != "$OT_RELEASE_VERIFY_SHA256" ]; then
            echo -e "${RED}❌ The release verifier of '${ref}' does not match the one this opentranscribe.sh was released with.${NC}"
            echo -e "${YELLOW}   Fetch the opentranscribe.sh of the release you are updating to, then run update-full again:${NC}"
            echo "     curl -fsSL ${raw}/opentranscribe.sh -o opentranscribe.sh"
            rc=1
        fi
    fi
    if [ "$rc" -eq 0 ]; then
        # shellcheck source=scripts/lib/release-verify.sh
        . "$copy"
        # The digest leaves the keyring out, so the library's own keyring is never the one used.
        release_signing_keyring() { ot_release_keyring; }
    fi
    rm -f "$copy"
    return "$rc"
}

# Establish RELEASE_SIGNING_MODE for ref $1 (raw base URL $2): `verified` (signed file list fetched and
# checked) or, only with --allow-unsigned and only for a ref that publishes no signed metadata,
# `unsigned`. Returns 1 when the update must not proceed.
update_require_signature() {
    update_load_verifier "$1" "$2" || return 1
    release_signing_begin "$1"
}

# Refuse a signed release OLDER than the one last installed from signed metadata (recorded in
# .opentranscribe-release), unless --allow-downgrade: a verified signature proves who signed a release,
# not that it is the newest. $1 ref, $2 true when --allow-downgrade was given.
update_refuse_signed_downgrade() {
    local release='^v?[0-9]+\.[0-9]+\.[0-9]+$' last older
    [ "${RELEASE_SIGNING_MODE:-}" = verified ] && [ "$2" != true ] && [ -f .opentranscribe-release ] || return 0
    last=$(head -n 1 .opentranscribe-release)
    [[ $last =~ $release && $1 =~ $release ]] || return 0
    older=$(printf '%s\n%s\n' "${last#v}" "${1#v}" | sort -V | head -1)
    if [ "$older" = "${1#v}" ] && [ "${1#v}" != "${last#v}" ]; then
        echo -e "${RED}❌ Refusing to move config files from $last back to the older release $1.${NC}"
        echo -e "${YELLOW}   A valid signature does not prove a release is the newest. If you really mean${NC}"
        echo -e "${YELLOW}   to roll back: ./opentranscribe.sh update-full --allow-downgrade${NC}"
        return 1
    fi
}

# Download and verify the release's files for ref $1 from $2 (raw base URL), then hand over: exec the
# manager just downloaded with `update-full --continue`, so a release can change the layout (or
# anything else the rest of the update does) with no manual step. Never returns.
update_full_download_and_hand_over() {
    local branch="$1" github_raw="$2"
    # The Compose floor (C17) before the first file of this install changes.
    ot_compose_version_ok || exit 1

    # Backup current opentranscribe.sh
    cp opentranscribe.sh opentranscribe.sh.bak 2>/dev/null || true

    echo -e "${BLUE}📄 Updating configuration files...${NC}"

    # Back up the base compose file too — it is now updated, so a bad release
    # should be recoverable without re-running the installer.
    cp docker-compose.yml docker-compose.yml.bak 2>/dev/null || true

    update_fetch_manifest "$branch" "$github_raw"
    # Kept for the downloaded manager, which archives what the new list drops. A copy left by an
    # unfinished earlier run is the older list, so it wins.
    if [ ! -f "$LAYOUT_PREVIOUS_MANIFEST" ] && [ -f release-manifest.txt ]; then
        cp release-manifest.txt "$LAYOUT_PREVIOUS_MANIFEST"
    fi
    update_download_manifest_artifacts "$branch" "$github_raw"
    [ "${RELEASE_SIGNING_MODE:-}" = verified ] && printf '%s\n' "$branch" >.opentranscribe-release

    echo -e "${BLUE}↪ Continuing with the downloaded opentranscribe.sh...${NC}"
    exec "${BASH:-bash}" ./opentranscribe.sh update-full --continue
}

cmd_update_full() {
    # The dispatcher passes the subcommand itself as $1.
    shift || true
    # The override is a per-run flag only: a value left in the environment must not turn verification off.
    # Exported because scripts/lib/release-verify.sh (update_load_verifier) is what reads it.
    export RELEASE_ALLOW_UNSIGNED=0
    unset OPENTRANSCRIBE_ALLOW_UNSIGNED
    local arg allow_downgrade=false resume=false
    for arg in "$@"; do
        case "$arg" in
            --allow-unsigned) export RELEASE_ALLOW_UNSIGNED=1 ;;
            --allow-downgrade) allow_downgrade=true ;;
            # Set by the handover below: the files are downloaded and verified, the rest runs here.
            --continue) resume=true ;;
            *)
                echo -e "${RED}❌ Unknown option for update-full: ${arg}${NC}"
                echo "Usage: ./opentranscribe.sh update-full [--allow-unsigned] [--allow-downgrade] [--continue]"
                exit 2
                ;;
        esac
    done
    check_environment

    if [ "$resume" = false ]; then
        echo -e "${YELLOW}📥 Full update: Updating configuration files and Docker images...${NC}"
        echo ""

        local branch encoded_branch github_raw
        branch=$(resolve_config_ref) || exit 1

        # URL-encode the branch name (replace / with %2F for feature branches)
        encoded_branch="${branch//\//%2F}"
        # OPENTRANSCRIBE_RAW_BASE: unset for real installs; the release rehearsal points it at a
        # loopback server holding the commit under test (scripts/release/rehearse-local-source.sh).
        github_raw="${OPENTRANSCRIBE_RAW_BASE:-https://raw.githubusercontent.com/attevon-llc/OpenTranscribe}/${encoded_branch}"

        # Fail closed: nothing below is downloaded until the signed file list for this ref verifies.
        update_require_signature "$branch" "$github_raw" || exit 1
        update_refuse_signed_downgrade "$branch" "$allow_downgrade" || exit 1
        update_full_download_and_hand_over "$branch" "$github_raw"
    fi

    # The downloaded manager from here on. The Compose floor first, as in the download step above.
    ot_compose_version_ok || exit 1
    update_report_env_drift

    echo ""
    echo -e "${BLUE}🐳 Updating Docker images...${NC}"
    # `|| true`: same set -e / exit-7-remedy hazard: a failing
    # fix call — a failed fix here must not abort this command before the actual
    # `docker compose` step runs and reports its own, more specific error.
    fix_model_cache_permissions || true
    apply_deployment_pins
    local compose_files
    compose_files=$(get_compose_files)
    # Same gate as `update` and the same phased startup: a bare `up -d` lets compose's dependency
    # resolver give up on the backend's health wait and SIGTERM it mid-Alembic, and update-full is
    # the MORE likely of the two to run a long migration chain (#410). The layout move runs inside
    # it, after the #410 refusals, so a refused upgrade leaves the running stack untouched.
    run_upgrade_sequence "$compose_files" \
        migrate_install_layout release-manifest.txt "$LAYOUT_PREVIOUS_MANIFEST" layout_stop_stack

    update_print_model_cache_note

    echo ""
    echo -e "${GREEN}✅ Full update complete!${NC}"
    echo ""
    echo -e "${YELLOW}📝 Notes:${NC}"
    echo "  • Your .env configuration was preserved"
    echo "  • SSL certificates were preserved (if configured)"
    echo "  • Database and transcriptions were preserved"
    echo "  • Old script backed up to opentranscribe.sh.bak"
    echo "  • Old base compose backed up to docker-compose.yml.bak"
    echo ""
    show_access_info
}

cmd_clean() {
    check_environment
    echo -e "${RED}⚠️  WARNING: This will remove ALL data including transcriptions!${NC}"
    read -p "Are you sure you want to continue? (y/N) " -n 1 -r
    echo
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        echo -e "${YELLOW}🗑️  Removing all data...${NC}"
        apply_deployment_pins
        compose_files=$(get_compose_files)
        read -r -a compose_chain <<<"$compose_files"
        ot_drain_gpu_workers "$compose_files"
        docker compose "${compose_chain[@]}" down -v
        echo -e "${GREEN}✅ All data removed${NC}"
    else
        echo -e "${GREEN}✅ Operation cancelled${NC}"
    fi
}

cmd_shell() {
    check_environment
    service=${2:-backend}
    echo -e "${BLUE}🔧 Opening shell in $service container...${NC}"
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    docker compose "${compose_chain[@]}" exec "$service" /bin/bash || docker compose "${compose_chain[@]}" exec "$service" /bin/sh
}

cmd_backup_restore() {
    check_environment
    require_db_helpers
    # No apply_deployment_pins here, deliberately: this arm never starts or pulls
    # anything — backup_database/restore_database only `docker compose exec`
    # into containers that are already running, so no pin is read by it. This is the ONE case arm below `case "${1:-help}" in` that
    # resolves `compose_files=$(get_compose_files)` without a preceding
    # apply_deployment_pins call, and it is exempt for that reason, not an oversight —
    # backend/tests/unit/tooling/test_opentranscribe_arm64_pin_ordering.py asserts this arm is
    # the ONLY exemption in the structural "every get_compose_files() consumer applies
    # the pins first" check, by name, so a second silent exemption would fail loudly.
    compose_files=$(get_compose_files)

    # opentr.sh gets these from its prologue `set -a; source ./.env`; this script
    # deliberately has no such prologue (it greps individual keys — see
    # preflight_upgrade_env). Without these explicit reads a restore would DROP/CREATE
    # the DEFAULT database name on any install that customised them (issue #613).
    POSTGRES_USER=$(read_env_value POSTGRES_USER)
    POSTGRES_DB=$(read_env_value POSTGRES_DB)
    BACKUP_HOST_PATH=$(read_env_value BACKUP_HOST_PATH)
    export POSTGRES_USER POSTGRES_DB BACKUP_HOST_PATH

    cmd="$1"; shift
    # The shared functions are written for opentr.sh's execution semantics, which
    # deliberately omit `set -e` (many `|| true` paths). They contain several statements
    # of the form `[ -n "$x" ] && rm -f "$x"`, which return 1 when $x is empty and would
    # abort THIS script mid-restore under the `set -e` at the top of this file. Rather
    # than retrofit `set -e` correctness across ~350 lines of a DROP DATABASE path —
    # exactly where a subtle retrofit bug is unrecoverable — match the semantics the
    # code was written for, for the duration of this one call.
    set +e
    if [ "$cmd" = "backup" ]; then
        backup_database "$compose_files" "./opentranscribe.sh" "$@"
    else
        restore_database "$compose_files" "./opentranscribe.sh" "$@"
    fi
    rc=$?
    set -e
    exit $rc
}

cmd_config() {
    check_environment
    echo -e "${BLUE}⚙️  Current Configuration:${NC}"
    echo "Environment file (.env):"
    # Mask the value of anything credential-shaped: this output ends up in terminals,
    # screen shares and pasted bug reports, and the first lines of .env are the passwords.
    grep -E "^[A-Z]" .env | head -20 |
        sed -E 's/^([A-Za-z0-9_]*(PASSWORD|SECRET|TOKEN|_KEY|KEY_|CREDENTIAL|DATABASE_URL)[A-Za-z0-9_]*)=.+/\1=********/'
    echo ""
    echo "Docker Compose configuration:"
    # Validate the chain `start` would use, not the default file set.
    apply_deployment_pins
    local compose_files
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    if docker compose "${compose_chain[@]}" config >/dev/null 2>&1; then
        echo "  ✅ Valid"
    else
        echo "  ❌ Invalid"
    fi
}

cmd_health() {
    check_environment
    echo -e "${BLUE}🩺 Health Check:${NC}"

    # Check container status
    echo "Container Status:"
    apply_deployment_pins
    compose_files=$(get_compose_files)
    read -r -a compose_chain <<<"$compose_files"
    docker compose "${compose_chain[@]}" ps --format "table {{.Service}}\t{{.Status}}\t{{.Ports}}"

    echo ""
    echo "Service Health:"

    # Source .env to get port values
    # shellcheck source=/dev/null
    source .env 2>/dev/null || true

    # Backend health
    if curl -s "http://localhost:${BACKEND_PORT:-5174}/health" >/dev/null 2>&1; then
        echo "  ✅ Backend: Healthy"
    else
        echo "  ❌ Backend: Unhealthy"
    fi

    # Frontend health
    if curl -s "http://localhost:${FRONTEND_PORT:-5173}" >/dev/null 2>&1; then
        echo "  ✅ Frontend: Healthy"
    else
        echo "  ❌ Frontend: Unhealthy"
    fi

    # Database health
    if docker compose "${compose_chain[@]}" exec -T postgres pg_isready -U postgres >/dev/null 2>&1; then
        echo "  ✅ Database: Healthy"
    else
        echo "  ❌ Database: Unhealthy"
    fi

    # NGINX health (only if configured)
    nginx_server_name=""
    nginx_server_name=$(read_env_value NGINX_SERVER_NAME)

    if [ -n "$nginx_server_name" ]; then
        if curl -s -k "https://localhost:${NGINX_HTTPS_PORT:-443}/health" >/dev/null 2>&1 ||
            curl -s "http://localhost:${NGINX_HTTP_PORT:-80}/health" >/dev/null 2>&1; then
            echo "  ✅ NGINX: Healthy (https://$nginx_server_name)"
        else
            # Check if container is running but not responding
            if [ "$(docker compose "${compose_chain[@]}" ps nginx 2>/dev/null | grep -c "Up")" -gt 0 ]; then
                echo "  ⚠️  NGINX: Running but not responding"
            else
                echo "  ❌ NGINX: Not running"
            fi
        fi
    fi
}

setup_ssl_check_prereqs() {
    if [ ! -f scripts/ops/generate-ssl-cert.sh ]; then
        echo -e "${RED}❌ SSL certificate generation script not found${NC}"
        echo "   Expected: scripts/ops/generate-ssl-cert.sh"
        echo ""
        echo "   Download it from:"
        echo "   mkdir -p scripts/ops && curl -fsSL $(raw_url_for scripts/ops/generate-ssl-cert.sh) -o scripts/ops/generate-ssl-cert.sh"
        echo "   chmod +x scripts/ops/generate-ssl-cert.sh"
        exit 1
    fi

    # Check if deploy/compose/docker-compose.nginx.yml exists
    if [ ! -f deploy/compose/docker-compose.nginx.yml ]; then
        echo -e "${RED}❌ NGINX docker-compose file not found${NC}"
        echo "   Expected: deploy/compose/docker-compose.nginx.yml"
        echo ""
        echo "   Download it from:"
        echo "   curl -fsSL $(raw_url_for deploy/compose/docker-compose.nginx.yml) -o deploy/compose/docker-compose.nginx.yml"
        exit 1
    fi

    # Check if nginx/site.conf.template exists. Not fetched here: update-full downloads it at the pinned
    # release AND verifies it against the signed file list, while a bare curl would not (the template is
    # rendered into the proxy config).
    if [ ! -f nginx/site.conf.template ]; then
        echo -e "${RED}❌ NGINX configuration template not found${NC}"
        echo "   Expected: nginx/site.conf.template"
        echo -e "${YELLOW}   Restore it (verified against the signed release):  ./opentranscribe.sh update-full${NC}"
        exit 1
    fi
}

# Asks for the hostname; leaves the validated answer in SSL_HOSTNAME.
setup_ssl_prompt_hostname() {
    local current_hostname user_hostname hostname
    echo "Enter a hostname for your OpenTranscribe installation:"
    echo "(e.g., opentranscribe.local, transcribe.home, your-hostname.lan)"
    echo ""

    # Get current NGINX_SERVER_NAME from .env if exists
    current_hostname=""
    current_hostname=$(read_env_value NGINX_SERVER_NAME)

    if [ -n "$current_hostname" ]; then
        read -r -p "Hostname [$current_hostname]: " user_hostname
        hostname="${user_hostname:-$current_hostname}"
    else
        read -r -p "Hostname [opentranscribe.local]: " user_hostname
        hostname="${user_hostname:-opentranscribe.local}"
    fi

    # The hostname is spliced into a sed replacement and an openssl config below.
    if ! ot_is_valid_hostname "$hostname"; then
        echo ""
        echo -e "${RED}❌ '$hostname' is not a valid hostname${NC}"
        echo "   Use letters, digits, dots and hyphens only (e.g. opentranscribe.local)."
        exit 1
    fi

    echo ""
    echo -e "${GREEN}✓ Using hostname: $hostname${NC}"
    echo ""

    SSL_HOSTNAME="$hostname"
}

setup_ssl_issue_certs() {
    local hostname="$SSL_HOSTNAME" keep_certs=""
    if [ -f "nginx/ssl/server.crt" ] && [ -f "nginx/ssl/server.key" ]; then
        echo -e "${YELLOW}⚠️  Existing SSL certificates detected!${NC}"
        echo "   nginx/ssl/server.crt and nginx/ssl/server.key already exist."
        echo ""
        read -p "Issue a new server certificate (the CA is kept)? (y/N) " -n 1 -r
        echo
        if [[ ! $REPLY =~ ^[Yy]$ ]]; then
            echo -e "${GREEN}✓ Keeping existing certificates${NC}"
            keep_certs=true
        fi
        echo ""
    fi

    if [ "${keep_certs:-}" != true ]; then
        echo -e "${BLUE}Generating SSL certificates...${NC}"
        if bash scripts/ops/generate-ssl-cert.sh "$hostname" --auto-ip; then
            echo ""
            echo -e "${GREEN}✓ SSL certificates generated successfully!${NC}"
        else
            echo -e "${RED}❌ Failed to generate SSL certificates${NC}"
            exit 1
        fi
    fi
}

setup_ssl_write_env() {
    local hostname="$SSL_HOSTNAME"
    if [ -f .env ]; then
        if grep -qE "^#*[[:space:]]*NGINX_SERVER_NAME=" .env; then
            sed_env_inplace "s|^#*[[:space:]]*NGINX_SERVER_NAME=.*|NGINX_SERVER_NAME=$hostname|"
        else
            append_env_line ""
            append_env_line "# HTTPS/SSL Configuration"
            append_env_line "NGINX_SERVER_NAME=$hostname"
        fi
        echo -e "${GREEN}✓ Updated .env with NGINX_SERVER_NAME=$hostname${NC}"
    fi
}

setup_ssl_print_next_steps() {
    local hostname="$SSL_HOSTNAME" lan_ip
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${YELLOW}📋 HTTPS Setup Complete - Next Steps${NC}"
    echo -e "${YELLOW}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo ""
    lan_ip="$(ot_detect_lan_ip)"
    echo "1. Configure DNS (choose one):"
    echo "   • Router DNS: Add $hostname → ${lan_ip:-your server IP}"
    echo "   • /etc/hosts: Add '${lan_ip:-YOUR_SERVER_IP}  $hostname'"
    echo "   (Skip this step to use the server's IP address instead; the certificate covers it.)"
    echo ""
    echo "2. Trust the CA once on each device (a renewed server certificate needs nothing more):"
    echo "   • Copy nginx/ssl/ca.crt (not server.crt) to the device and import it; keep ca.key here only"
    echo ""
    echo "3. Restart OpenTranscribe:"
    echo "   ./opentranscribe.sh restart"
    echo ""
    echo "4. Access at: https://$hostname"
    if [ -n "$lan_ip" ]; then
        echo "   or by address: https://$lan_ip"
    fi
    echo "   (Use this port-443 address, not the plain http://...:5173 one:"
    echo "   browsers refuse sign-in cookies and microphone access over plain HTTP.)"
    echo ""
}

cmd_setup_ssl() {
    check_environment
    echo -e "${BLUE}🔒 HTTPS/SSL Setup${NC}"
    echo ""

    # Check if generate-ssl-cert.sh exists
    setup_ssl_check_prereqs
    # Prompt for hostname
    setup_ssl_prompt_hostname
    # Check for existing certificates
    setup_ssl_issue_certs
    # Update .env file with NGINX_SERVER_NAME
    setup_ssl_write_env
    echo ""
    setup_ssl_print_next_steps
}

version_detect_local() {
    local local_version
    # Ask the running backend what it is. /api/version is unauthenticated and
    # needs no DB, so it answers even on a degraded stack.
    #
    # This replaced `docker compose exec -T backend python -c "from
    # app.core.version import VERSION"`, which had never worked: the module
    # exports APP_VERSION, not VERSION, so the import always raised and the
    # command always fell through to "unknown". The version check was dead
    # code from the day it was written.
    local_version="unknown"
    local_version=$(curl -fsS --connect-timeout 3 \
        "http://localhost:${BACKEND_PORT:-5174}/api/version" 2>/dev/null |
        grep -o '"version"[[:space:]]*:[[:space:]]*"[^"]*"' |
        head -1 | cut -d'"' -f4 || echo "")
    [ -n "$local_version" ] || local_version="unknown"

    # Fallback: ask the container directly (backend up, port not published).
    if [ "$local_version" = "unknown" ] && [ "$(docker compose ps 2>/dev/null | grep -c "backend.*Up")" -gt 0 ]; then
        local_version=$(docker compose exec -T backend printenv APP_VERSION 2>/dev/null | tr -d '\r' || echo "unknown")
        [ -n "$local_version" ] || local_version="unknown"
    fi

    # Last resort: the VERSION file the installer wrote next to the compose files.
    if [ "$local_version" = "unknown" ] && [ -f VERSION ]; then
        local_version=$(tr -d '[:space:]' <VERSION)
    fi
    echo "$local_version"
}

version_report_updates() {
    local local_version="$1" latest_version
    # Check for latest version from GitHub
    echo ""
    echo -e "${BLUE}Checking for updates...${NC}"
    latest_version=$(resolve_latest_release)
    latest_version="${latest_version#v}"

    if [ -n "$latest_version" ]; then
        echo "  Latest release: $latest_version"
        echo ""

        if [ "$local_version" != "unknown" ] && [ "$local_version" != "$latest_version" ]; then
            echo -e "${YELLOW}📦 Update available!${NC}"
            echo ""
            echo "  To update containers only:"
            echo "    ./opentranscribe.sh update"
            echo ""
            echo "  To update everything (recommended):"
            echo "    ./opentranscribe.sh update-full"
        elif [ "$local_version" = "$latest_version" ]; then
            echo -e "${GREEN}✅ You are running the latest version${NC}"
        else
            echo -e "${YELLOW}💡 Run './opentranscribe.sh update-full' to ensure you have the latest version${NC}"
        fi
    else
        echo -e "${YELLOW}⚠️  Could not check for updates (no internet or GitHub API limit)${NC}"
        echo ""
        echo "  To update manually:"
        echo "    ./opentranscribe.sh update-full"
    fi
}

cmd_version() {
    echo -e "${BLUE}OpenTranscribe Version Information${NC}"
    echo ""

    local local_version
    local_version=$(version_detect_local)

    echo "  Local version: ${local_version:-unknown}"

    version_report_updates "$local_version"

    echo ""
    echo -e "${BLUE}Container Images:${NC}"
    docker images --format "table {{.Repository}}\t{{.Tag}}\t{{.CreatedSince}}" 2>/dev/null | grep -E "opentranscribe|REPOSITORY" || echo "  No OpenTranscribe images found"
    echo ""
}

case "${1:-help}" in
    start)
        cmd_start "$@"
        ;;
    stop)
        cmd_stop "$@"
        ;;
    restart)
        cmd_restart "$@"
        ;;
    status)
        cmd_status "$@"
        ;;
    compose-files)
        cmd_compose_files "$@"
        ;;
    download-models)
        cmd_download_models "$@"
        ;;
    logs)
        cmd_logs "$@"
        ;;
    update)
        cmd_update "$@"
        ;;
    update-full)
        cmd_update_full "$@"
        ;;
    clean)
        cmd_clean "$@"
        ;;
    shell)
        cmd_shell "$@"
        ;;
    backup | restore)
        cmd_backup_restore "$@"
        ;;
    config)
        cmd_config "$@"
        ;;
    health)
        cmd_health "$@"
        ;;
    setup-ssl)
        cmd_setup_ssl "$@"
        ;;
    version)
        cmd_version "$@"
        ;;
    footprint)
        cmd_footprint "$@"
        ;;
    doctor)
        cmd_doctor "$@"
        ;;
    help | --help | -h)
        show_help
        ;;
    *)
        echo -e "${RED}❌ Unknown command: $1${NC}"
        show_help
        exit 1
        ;;
esac
