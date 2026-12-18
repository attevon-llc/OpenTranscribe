#!/bin/bash

# Common functions for OpenTranscribe shell scripts
# These functions are used by opentr.sh to provide common functionality
#
# Usage: source ./scripts/lib/common.sh
#
# NOTE: opentr.sh runs under `set -uo pipefail`, and this file is sourced INTO
# that shell — so every expansion here of a variable this file does not itself
# assign must carry a `:-` default, or the whole script aborts with "unbound
# variable". Relying on the caller's defaults block is not enough: it defaults
# the vars it happens to know about, and `GPU_DEVICE_ID` was missing from it for
# as long as the check below existed, which killed `./opentr.sh start dev` on
# every checkout with no .env (a fresh clone, and every git worktree — .env is
# gitignored, so it never comes along).

# Ownership the backend/worker images actually run as. `backend/Dockerfile.prod` pins the
# UID explicitly (`useradd -u 1000`) but creates the group with `groupadd -r appuser`, a
# system group with no GID pin — it lands at 999, not 1000 (verified live:
# `id appuser` -> uid=1000(appuser) gid=999(appuser)). Every chown of a path the containers
# own must use this, not a hardcoded 1000:1000, so a host directory or volume repaired by a
# script matches one created by the image itself (issue #580).
# NOTE: only the owner bits are load-bearing today — nothing here relies on group access —
# so a stale 1000:1000 was cosmetically wrong rather than broken. Keep it correct anyway:
# the moment a path needs group-write between two identities, the wrong GID becomes a bug.
CONTAINER_UID_GID="${CONTAINER_UID_GID:-1000:999}"

# The image every ownership repair runs in: the stack's own Redis image (Alpine, BusyBox sh, chown,
# stat, find), which every install already has, so an air-gapped host pulls nothing. Pinned to the
# base compose file's `redis` reference (opentranscribe.sh carries the same line for a standalone
# run); backend/tests/unit/tooling/test_helper_image_pin.py keeps them equal.
OT_HELPER_IMAGE="redis:8.2.11-alpine3.22@sha256:da23c2478319ceb4903857d77a2fd7aa5137d9e9d4c8165dafbacedac6403e95"

# Grace period (seconds) given to CUDA-holding services on `docker stop`/`down`/`restart`
# before the daemon SIGKILLs them (issue #782). Ships to end users
# (the `scripts/lib/common.sh` row of release-manifest.txt), so this is the ONE source both front ends read; opentr.sh's
# own defaults block ALSO carries a `: "${OT_STOP_GRACE_GPU:=30}"` (required by
# backend/tests/unit/tooling/test_shell_env_var_guards.py's contract, and it is what makes this
# name visible to opentranscribe.sh in the drift-guard scan even though that script does
# not source this assignment at all — see its own fallback definition for the real
# production path). Kept in sync with the `${OT_STOP_GRACE_GPU:-30}s` compose default by
# backend/tests/unit/tooling/test_stop_grace_period_wiring.py.
OT_STOP_GRACE_GPU="${OT_STOP_GRACE_GPU:-30}"

# Give the CUDA-holding services a chance to release VRAM cleanly BEFORE any
# down/stop/restart reaches them (issue #782). Compose v2.29.7 bakes
# `stop_grace_period` into each container's `Config.StopTimeout` at CREATE time and the
# daemon honours it even for this bare `stop` — that is the PRIMARY fix, already declared
# in docker-compose.yml. The explicit `-t` here is the migration bridge: a container
# created before that key existed keeps `StopTimeout=null` until it is recreated, and this
# is what covers it in the meantime.
#
# Scoped to the CUDA-holding SERVICES ONLY — deliberately never a global `down -t N`,
# which would also hand OpenSearch/Postgres/MinIO N seconds to hang in and make an IDLE
# stop slower (issue #782 AC#3). `COMPOSE_PROFILES="*"` so a chain that does not happen to
# activate the gpu-scale profile for THIS invocation still reaches a service
# defined under it — the same reasoning `fresh_destroy()`'s `down` call already uses.
#
# $1 is a pre-split "-f a.yml -f b.yml" compose-files chain, unquoted at the call site on
# purpose (the same word-splitting idiom every other compose call in this file relies on).
# Safe to call against a chain/project where none of these services are defined or
# running: `stop` on an absent service name is a no-op under `2>/dev/null || true`.
ot_drain_gpu_workers() {
    local chain="$1"
    # shellcheck disable=SC2086 # the compose-files chain is a pre-split `-f a.yml -f b.yml` word list that must split here
    COMPOSE_PROFILES="*" docker compose $chain stop -t "$OT_STOP_GRACE_GPU" \
        celery-worker \
        celery-worker-gpu-scaled celery-redaction celery-cpu-worker \
        2>/dev/null || true
}

#######################
# UTILITY FUNCTIONS
#######################

# Check if Docker is running and exit if not
check_docker() {
    local docker_output
    if docker_output=$(docker info 2>&1); then
        return 0
    fi

    if grep -qi "permission denied" <<<"$docker_output"; then
        echo ""
        echo "❌ Error: Permission denied accessing Docker."
        echo ""
        # `${USER:-$(id -un)}`: USER is not maintained by bash, so it is unset under `env -i`,
        # in a bare container and in some cron/systemd units — and this is the message whose
        # whole job is to EXPLAIN a permission failure, so under `set -u` the explanation was
        # itself the crash. `id -un` can fail too (a container with no passwd entry for the
        # uid), so it falls back again rather than substituting an empty parenthetical.
        echo "Your user (${USER:-$(id -un 2>/dev/null || echo "unknown")}) is not in the 'docker' group."
        echo "Run the following commands, then log out and back in:"
        echo ""
        echo "  sudo usermod -aG docker \$USER"
        echo "  newgrp docker"
        echo ""
        echo "Or re-run this script with sudo."
    elif grep -qi "cannot connect\|is the docker daemon running\|no such file" <<<"$docker_output"; then
        echo ""
        echo "❌ Error: Docker daemon is not running."
        echo ""
        echo "Start it with:"
        echo "  sudo systemctl start docker"
        echo ""
        echo "To start on boot:  sudo systemctl enable docker"
    else
        echo ""
        echo "❌ Error: Failed to connect to Docker."
        echo "Details: $docker_output"
    fi
    exit 1
}

# read_env_value KEY [ENV_FILE]
#   Reads one plain-config value out of a dotenv file the way `docker compose` reads it, so a
#   gate here never sees a different value than the container gets. Grammar, from
#   https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/
#   ("Env file syntax"), confirmed against `docker compose config` (Compose v5.8.1) by
#   backend/tests/unit/tooling/test_env_value_reader.py:
#     - a repeated key: the LAST line wins (the docs are silent; Compose does this);
#     - `'single quoted'` is literal and its quotes are removed (`\'` is a quote);
#     - `"double quoted"` has its quotes removed and processes \n \r \t \\ \"; any other
#       backslash stays;
#     - an unquoted value keeps backslashes, keeps inner spaces, loses surrounding whitespace;
#     - an inline comment on an unquoted value starts at a `#` preceded by a SPACE (compose-go: a
#       tab does not count, and a `#` at the start of the value is data, so `KEY=#abc` reads
#       `#abc`); on a quoted value it follows the closing quote;
#     - leading whitespace before the key and an `export ` prefix are accepted.
#   Not done: `$VAR` / `${VAR}` interpolation (a plain-config read; none of our keys use it) and
#   multi-line quoted values.
#
#   NOT for secrets. REDIS_PASSWORD / JWT_SECRET_KEY / ENCRYPTION_KEY may legitimately contain
#   `#` (even ` #`), so those reads deliberately do NOT go through this and keep their raw
#   `cut -d= -f2-` form.
#
#   The key is compared as a string, not a regex. `|| true` is load-bearing: callers run under
#   `set -e`. opentranscribe.sh keeps one identical copy (it can run without this file);
#   test_env_value_reader.py fails if the two differ.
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

# Lock a dotenv file to owner-only. Idempotent, safe to call on every startup.
# `.env` holds JWT_SECRET_KEY, ENCRYPTION_KEY and every DB/MinIO/OpenSearch/Redis
# password; `cp .env.example .env` inherits the umask (0644 on a default host), and
# GNU `sed -i` preserves whatever mode it found. Called UNCONDITIONALLY from every
# path that creates or writes `.env` (issue #857) -- not from inside one creation
# branch, which is how this used to live only inside ensure_minio_kms_secret's
# *CHANGE_ME* case below: setup-opentranscribe.sh's _create_initial_env replaces
# that placeholder BEFORE this function ever runs, so on a normal install the case
# never matches and the chmod was provably unreachable.
ensure_env_permissions() {
    local env_file="${1:-.env}"
    [ -f "$env_file" ] || return 0
    chmod 600 "$env_file" 2>/dev/null ||
        echo "⚠️  Could not chmod 600 ${env_file} — it may be world-readable."
}

# True when $1 is a plain DNS name: letters, digits, dots and hyphens, no leading or
# trailing punctuation, at most 253 characters. The hostname is later spliced into a
# sed replacement and an openssl config file, so anything else must be refused here.
ot_is_valid_hostname() {
    local name="${1:-}"
    [[ ${#name} -le 253 && "$name" =~ ^[a-zA-Z0-9]([a-zA-Z0-9.-]*[a-zA-Z0-9])?$ ]]
}

# Echo this machine's LAN address: the source address of the default route, or nothing.
# Empty beats wrong -- `hostname -I` is GNU-only (empty on macOS/BSD) and its first entry
# is not guaranteed to be the LAN address (it can be a Docker bridge). Callers print a
# placeholder when this is empty rather than a made-up address.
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

# Generate a real MinIO KMS secret key on first run if .env.example's shipped placeholder
# was never replaced (issue #614): MinIO needs <key-name>:<base64-32-bytes> (see the minio
# service in docker-compose.yml), the same format the offline and Windows installers write.
# Only the SHIPPED PLACEHOLDER is rewritten: never clobber a real key, never invent one for
# an install that may already hold data. An EMPTY key while auto-encryption is on (the
# compose default since 0.7.0) cannot boot MinIO, so that returns 1 with the remedy instead
# of a crash loop; an explicit MINIO_KMS_AUTO_ENCRYPTION=off is left alone.
ensure_minio_kms_secret() {
    local env_file="${1:-.env}"
    [ -f "$env_file" ] || return 0

    # Guard against ambiguous input BEFORE reading "the" current value: two matching
    # lines (a real key first, a leftover placeholder line second, or vice versa) means
    # `tail -1` and the sed replace-all below can silently pick or rewrite the wrong one
    # -- possibly clobbering a real, already-in-use key. Fail closed and name the fix
    # rather than guess.
    # `|| true` INSIDE the substitution, not after the assignment: `local match_count`
    # combined with `=$(...)` on one line reports the `local` builtin's own exit status
    # under `set -e`, but split as `local match_count; match_count=$(...)` the
    # assignment's status IS grep's -- and grep exits 1 on zero matches, which would
    # abort this whole function under opentranscribe.sh's `set -e`. Keeping the guard
    # inside the substitution keeps the count correct either way.
    local match_count
    match_count=$(grep -cE '^MINIO_KMS_SECRET_KEY=' "$env_file" || true)
    if [ "$match_count" -gt 1 ]; then
        echo "❌ Error: ${env_file} has ${match_count} lines starting with MINIO_KMS_SECRET_KEY= -- refusing to guess which one is real."
        echo "   Remove the duplicate line(s) by hand, then re-run."
        return 1
    fi

    local current
    current=$(grep -E '^MINIO_KMS_SECRET_KEY=' "$env_file" | tail -1 | cut -d'=' -f2- | tr -d ' "' || true)

    case "$current" in
        *CHANGE_ME*)
            local generated
            generated="opentranscribe-key:$(openssl rand -base64 32)"
            # No confirmation prompt (unlike other .env edits): only the shipped placeholder is
            # replaced, so nothing of the operator's is lost. The generated key is what matters:
            # losing it makes every object encrypted with it unreadable, so warn loudly.
            # -i with a glued suffix is the only form both GNU and BSD (macOS) sed accept; the suffix
            # is unique to this process so removing it cannot delete a backup the operator made.
            local sed_suffix=".ot-sed.$$"
            sed -i"$sed_suffix" "s|^MINIO_KMS_SECRET_KEY=.*|MINIO_KMS_SECRET_KEY=${generated}|" "$env_file"
            rm -f "${env_file}${sed_suffix}"
            # `cp .env.example .env` leaves mode 0644 and `sed -i` keeps it; the real secret just
            # written must not stay world-readable (as install-offline-package.sh also does).
            ensure_env_permissions "$env_file"
            echo "🔑 Generated MINIO_KMS_SECRET_KEY in ${env_file} (replaced the .env.example placeholder) so MinIO KMS auto-encryption can boot."
            echo "⚠️  This static key is the evaluation default: MinIO documents it as not for production and it cannot be rotated."
            echo "   For production use MinIO KMS/KES or AWS SSE-KMS: docs-site/docs/operations/object-storage.md (Encryption at rest)."
            echo "⚠️  BACK UP this value now: ${env_file}'s MINIO_KMS_SECRET_KEY. MinIO decrypts every"
            echo "   object written under KMS auto-encryption with this exact key -- if it is lost,"
            echo "   everything encrypted with it becomes permanently unreadable, with no recovery."
            # opentr.sh already sourced the placeholder into this shell, and compose prefers an
            # inherited env var over .env, so re-export or the patched file is ignored.
            export MINIO_KMS_SECRET_KEY="$generated"
            ;;
        "")
            local storage kms
            storage=$(read_env_value STORAGE_BACKEND "$env_file" | tr '[:upper:]' '[:lower:]')
            kms=$(read_env_value MINIO_KMS_AUTO_ENCRYPTION "$env_file" | tr '[:upper:]' '[:lower:]')
            case "${storage:-minio}" in minio) ;; *) return 0 ;; esac
            case "${kms:-on}" in on | true | 1) ;; *) return 0 ;; esac
            echo "❌ ${env_file} has no MINIO_KMS_SECRET_KEY, but object-store encryption is on"
            echo "   (MINIO_KMS_AUTO_ENCRYPTION defaults to on), so MinIO cannot start. Either add a key"
            echo "   and BACK IT UP -- objects written from then on are unreadable without it:"
            echo "     MINIO_KMS_SECRET_KEY=opentranscribe-key:<output of: openssl rand -base64 32>"
            echo "   or, to store objects unencrypted on purpose, add both:"
            echo "     MINIO_KMS_AUTO_ENCRYPTION=off"
            echo "     ALLOW_UNENCRYPTED_OBJECT_STORE=true"
            return 1
            ;;
    esac
}

# Create required directories
create_required_dirs() {
    # Check if the models directory exists and create it if needed
    if [ ! -d "./backend/models" ]; then
        echo "📁 Creating models directory..."
        mkdir -p ./backend/models
    fi

    # Check if the temp directory exists and create it if needed
    if [ ! -d "./backend/temp" ]; then
        echo "📁 Creating temp directory..."
        mkdir -p ./backend/temp
    fi
}

# Fix model cache permissions for non-root container user
fix_model_cache_permissions() {
    # Read MODEL_CACHE_DIR from .env if it exists
    # An exported MODEL_CACHE_DIR wins (opentr.sh resolves it worktree-aware; same in the three
    # helpers below). Re-reading the raw .env value made them work on <worktree>/models instead.
    local MODEL_CACHE_DIR="${MODEL_CACHE_DIR:-}"
    if [ -z "$MODEL_CACHE_DIR" ] && [ -f .env ]; then
        MODEL_CACHE_DIR=$(read_env_value MODEL_CACHE_DIR .env)
    fi

    # Use default if not set
    MODEL_CACHE_DIR="${MODEL_CACHE_DIR:-./models}"

    # Check if model cache directory exists
    if [ ! -d "$MODEL_CACHE_DIR" ]; then
        echo "📁 Creating model cache directory: $MODEL_CACHE_DIR"
        mkdir -p "$MODEL_CACHE_DIR/huggingface" "$MODEL_CACHE_DIR/nltk_data"
    fi

    # Ensure all required subdirectories exist.
    #
    # ⚠️ These MUST be created here, before `compose up`, even though nothing has written to
    # them yet. Each is a bind-mount source: if it does not exist when the container starts,
    # dockerd creates it **root-owned**, and the container user (appuser) then cannot write it.
    # The ownership loop below only repairs directories that exist, so creating them is what
    # lets the repair reach them.
    mkdir -p "$MODEL_CACHE_DIR/huggingface" "$MODEL_CACHE_DIR/nltk_data" "$MODEL_CACHE_DIR/opensearch-synonyms" "$MODEL_CACHE_DIR/engine" "$MODEL_CACHE_DIR/engine/licences" "$MODEL_CACHE_DIR/password-blocklist" 2>/dev/null

    # Check ownership of parent AND all subdirectories (subdirs may be root-owned
    # even if the parent is correctly owned by UID 1000)
    local needs_fix=false
    for dir in "$MODEL_CACHE_DIR" "$MODEL_CACHE_DIR"/*/; do
        [ -d "$dir" ] || continue
        local owner
        owner=$(stat -c '%u' "$dir" 2>/dev/null || stat -f '%u' "$dir" 2>/dev/null || echo "unknown")
        if [ "$owner" != "1000" ]; then
            needs_fix=true
            break
        fi
    done

    if [ "$needs_fix" = true ]; then
        echo "🔧 Fixing model cache permissions for non-root container (UID 1000)..."

        # Try using Docker to fix permissions (works without sudo)
        if command -v docker &>/dev/null; then
            if docker run --rm --entrypoint sh --user 0:0 -v "$MODEL_CACHE_DIR:/models" "$OT_HELPER_IMAGE" -c "chown -R $CONTAINER_UID_GID /models && chmod -R 755 /models" >/dev/null 2>&1; then
                echo "✅ Model cache permissions fixed using Docker"
                return 0
            fi
        fi

        # Fallback: try direct chown if user has permissions
        if chown -R "$CONTAINER_UID_GID" "$MODEL_CACHE_DIR" >/dev/null 2>&1 && chmod -R 755 "$MODEL_CACHE_DIR" >/dev/null 2>&1; then
            echo "✅ Model cache permissions fixed"
            return 0
        fi

        # If both methods fail, show warning
        echo "⚠️  Warning: Could not automatically fix model cache permissions"
        echo "   If you encounter permission errors, run: ./scripts/ops/fix-model-permissions.sh"
        return 1
    fi

    return 0
}

# Fix ownership of the shared pipeline_scratch Docker named volume.
#
# The volume is created root-owned by default, which blocks the non-root
# container user (UID 1000) from staging the preprocessed WAV into it —
# turning the Phase 2 shared-memory handoff into a silent fallback to
# MinIO. This helper resolves the namespaced volume (compose prefixes
# it with the project name) and chowns it via a throwaway helper container
# container — same pattern used for the model cache.
#
# Safe to run multiple times. No-op when the volume doesn't exist yet
# (first boot before compose up).
fix_pipeline_scratch_permissions() {
    if ! command -v docker &>/dev/null; then
        return 0
    fi

    # Resolve THIS project's volume by compose labels. A suffix match across all volumes
    # picked the first `*_pipeline_scratch` of ANY project (a --fresh stack, a rehearsal
    # stack) and chowned it. Unknown project => do nothing rather than guess.
    local vol project
    if ! declare -F ot_compose_project >/dev/null; then
        return 0
    fi
    project=$(ot_compose_project)
    if [ -z "$project" ]; then
        return 0
    fi
    vol=$(docker volume ls -q \
        --filter "label=com.docker.compose.project=${project}" \
        --filter "label=com.docker.compose.volume=pipeline_scratch" 2>/dev/null | head -1)

    if [ -z "$vol" ]; then
        # Volume not created yet — will be picked up on next invocation after
        # `docker compose up`. Silent return; not an error.
        return 0
    fi

    # Cheap probe: if the volume already mounts as UID 1000, skip the chown.
    local owner
    owner=$(docker run --rm --entrypoint sh --user 0:0 -v "$vol:/scratch" "$OT_HELPER_IMAGE" -c "stat -c %u /scratch" 2>/dev/null || echo "unknown")
    if [ "$owner" = "1000" ]; then
        return 0
    fi

    echo "🔧 Fixing pipeline_scratch volume permissions for non-root container (UID 1000)..."
    if docker run --rm --entrypoint sh --user 0:0 -v "$vol:/scratch" "$OT_HELPER_IMAGE" \
        -c "chown -R $CONTAINER_UID_GID /scratch && chmod 775 /scratch" >/dev/null 2>&1; then
        echo "✅ pipeline_scratch permissions fixed"
        return 0
    fi

    echo "⚠️  Warning: Could not fix pipeline_scratch permissions."
    echo "   Scratch-volume handoff will fall back to MinIO until this is resolved."
    echo "   Manual fix:"
    echo "     docker run --rm --entrypoint chown --user 0:0 -v $vol:/scratch $OT_HELPER_IMAGE -R $CONTAINER_UID_GID /scratch"
    return 1
}

# The two durable-state named volumes the non-root backend writes: app_data (/app/data, the GDPR
# erasure journal) and audit_fallback_logs (/var/log/opentranscribe). The backend images chown
# those mount points at build time, but a named volume takes its ownership from the image only
# when it is CREATED, so a volume made by an image that did not reserve them (the lite image
# before it did) stays root-owned after an upgrade and the app user gets EACCES. Same project
# scoping and helper-container pattern as fix_pipeline_scratch_permissions; the stat probe makes it a
# no-op once the volume is owned by UID 1000. Safe to run on every start/upgrade.
fix_state_volume_permissions() {
    command -v docker &>/dev/null || return 0
    declare -F ot_compose_project >/dev/null || return 0
    local project name vol owner
    project=$(ot_compose_project)
    [ -n "$project" ] || return 0
    for name in app_data audit_fallback_logs; do
        vol=$(docker volume ls -q \
            --filter "label=com.docker.compose.project=${project}" \
            --filter "label=com.docker.compose.volume=${name}" 2>/dev/null | head -1)
        [ -n "$vol" ] || continue
        owner=$(docker run --rm --entrypoint sh --user 0:0 -v "$vol:/state" "$OT_HELPER_IMAGE" -c "stat -c %u /state" 2>/dev/null || echo "unknown")
        [ "$owner" = "1000" ] && continue
        echo "🔧 Fixing ${name} volume permissions for non-root container (UID 1000)..."
        if docker run --rm --entrypoint sh --user 0:0 -v "$vol:/state" "$OT_HELPER_IMAGE" \
            -c "chown -R $CONTAINER_UID_GID /state" >/dev/null 2>&1; then
            echo "✅ ${name} permissions fixed"
        else
            echo "⚠️  Warning: Could not fix ${name} permissions; the backend may fail to write it."
            echo "   Manual fix: docker run --rm --entrypoint chown --user 0:0 -v $vol:/state $OT_HELPER_IMAGE -R $CONTAINER_UID_GID /state"
        fi
    done
    return 0
}

# Every named-volume ownership repair a start, reset or rebuild needs (one call site per path).
fix_volume_permissions() {
    fix_pipeline_scratch_permissions
    fix_state_volume_permissions
}

# Host CPU architecture, normalized to the names Docker/OCI manifests use
# (amd64 / arm64), so a caller never has to know that `uname -m` says x86_64 on
# one and aarch64 on the other. Anything else is echoed through unchanged.
host_architecture() {
    local machine
    machine=$(uname -m 2>/dev/null || echo unknown)
    case "$machine" in
        x86_64 | amd64) echo "amd64" ;;
        aarch64 | arm64) echo "arm64" ;;
        *) echo "$machine" ;;
    esac
}

# The deployment mode this run will actually use, env var beating .env.
# read_env_value only ever reads .env, so a preflight that exports
# DEPLOYMENT_MODE (see arm64_deployment_preflight below) would otherwise be
# invisible to every consumer that asks .env directly.
effective_deployment_mode() {
    local mode="${DEPLOYMENT_MODE:-}"
    if [ -z "$mode" ]; then
        mode=$(read_env_value DEPLOYMENT_MODE)
    fi
    echo "$mode" | tr '[:upper:]' '[:lower:]'
}

#######################
# INFO FUNCTIONS
#######################

# The larger concerns live beside this file. Each is a shipped file (release-manifest.txt rows), so
# a missing one means a half-updated install: say how to repair it instead of failing on the first
# call to one of its functions.
_ot_common_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
for _ot_module in pg-restore stack-health voiceprint-backup backup; do
    if [ ! -f "$_ot_common_dir/$_ot_module.sh" ]; then
        echo "scripts/lib/$_ot_module.sh is missing next to common.sh; run ./opentranscribe.sh update-full" >&2
        # shellcheck disable=SC2317 # the sourced-or-run idiom: `return` works when sourced, `exit` when run; ShellCheck reads the `exit` as unreachable
        return 1 2>/dev/null || exit 1
    fi
    # shellcheck source=/dev/null  # one of pg-restore.sh, stack-health.sh, voiceprint-backup.sh, backup.sh
    . "$_ot_common_dir/$_ot_module.sh"
done
unset _ot_common_dir _ot_module
