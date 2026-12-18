#!/usr/bin/env bash
# Repair ownership of the pipeline's shared volumes.
#
# The backend image reserves /scratch/opentranscribe (with an engine/ subdir) so a
# freshly created named volume inherits appuser (uid 1000). Volumes created by an older
# image predate that and are root-owned 0755, which the non-root workers cannot write: the
# engine's WAV handoff between the GPU and CPU stages then silently degrades to a
# re-decode.
#
# Idempotent and safe to run on a live stack — it only touches ownership.
#
#   ./scripts/ops/fix-shared-volume-perms.sh              # default project name
#   COMPOSE_PROJECT_NAME=myproj ./scripts/ops/fix-shared-volume-perms.sh
set -euo pipefail

PROJECT="${COMPOSE_PROJECT_NAME:-$(basename "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)")}"
# appuser is `useradd -u 1000` (explicit) but `groupadd -r appuser` (a system group with
# no explicit GID pin) — it lands at 999, not 1000, verified live via `id appuser` in the
# built image. A volume the Dockerfile chowns at build time is 1000:999; this script's
# default used to be 1000:1000, which doesn't exist in the image, so a volume repaired by
# this script diverged from one created fresh by the image itself (issue #580).
UID_GID="${SHARED_VOLUME_OWNER:-1000:999}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/common.sh
. "$SCRIPT_DIR/../lib/common.sh"

# The repair runs in $OT_HELPER_IMAGE (scripts/lib/common.sh): the stack's own Redis image,
# pinned by index digest, which every install already holds. The PLATFORM is pinned too: a
# multi-arch build once left a linux/arm64 image in this amd64 host's store, and a bare
# `docker run` of it died with `exec format error` (rc=255).
HELPER_PLATFORM="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null || true)"
helper_run() { # helper_run <volume-spec> <cmd...>
    local mount="$1"; shift
    local args=()
    [[ -n "$HELPER_PLATFORM" && "$HELPER_PLATFORM" != "/" ]] && args=(--platform "$HELPER_PLATFORM")
    docker run --rm "${args[@]}" --entrypoint "" --user 0:0 -v "$mount" "$OT_HELPER_IMAGE" "$@"
}

# Issue #661 E2: the pipeline consolidated onto ONE volume, pipeline_scratch, with three
# namespaces (<file_uuid>/, engine/) — transcription-temp and the old sidecar's scratch volume
# no longer exist on a fresh install. Only pipeline_scratch may satisfy the "fixed -eq 0"
# refusal below: a stack that still HAS the two legacy volumes (not yet upgraded/pruned)
# but a root-owned pipeline_scratch must not report success just because the legacy repair
# happened to touch something. Legacy volumes are still repaired when present (harmless,
# keeps a rollback to an older image usable) but never counted.
VOLUMES=(pipeline_scratch)
LEGACY_VOLUMES=(transcription-temp diar-native-tmp)

echo "project: $PROJECT   owner: $UID_GID"
fixed=0
for vol in "${VOLUMES[@]}"; do
    full="${PROJECT}_${vol}"
    if ! docker volume inspect "$full" >/dev/null 2>&1; then
        echo "  $full: absent (created on first use — nothing to repair)"
        continue
    fi
    before=$(helper_run "$full":/v stat -c '%u:%g %a' /v)
    helper_run "$full":/v chown -R "$UID_GID" /v
    # chmod the reserved namespace subdir too (issue #661 E2) so a fresh
    # `os.makedirs(exist_ok=True)` under a repaired-but-not-yet-created parent inherits
    # correctly; `mkdir -p` here is a no-op if the runtime already created them.
    helper_run "$full":/v sh -c \
        'mkdir -p /v/engine && chown "'"$UID_GID"'" /v/engine && chmod 775 /v/engine'
    after=$(helper_run "$full":/v stat -c '%u:%g %a' /v)
    echo "  $full: $before -> $after"
    fixed=$((fixed + 1))
done

for vol in "${LEGACY_VOLUMES[@]}"; do
    full="${PROJECT}_${vol}"
    if ! docker volume inspect "$full" >/dev/null 2>&1; then
        continue
    fi
    before=$(helper_run "$full":/v stat -c '%u:%g %a' /v)
    helper_run "$full":/v chown -R "$UID_GID" /v
    after=$(helper_run "$full":/v stat -c '%u:%g %a' /v)
    echo "  $full: $before -> $after (legacy volume, repaired but not counted)"
done

# A run that repairs zero volumes because every one of them is genuinely absent (a
# never-started stack) looks identical, from this script's own output, to one where
# $PROJECT resolved to the wrong compose project (this checkout's directory name is NOT
# necessarily the compose project the volumes were created under — a git worktree is the
# common case) and every `docker volume inspect` missed for that reason instead. Fail
# loudly rather than silently reporting success either way (issue #602) — a caller that
# genuinely expects "nothing to repair yet" can check for this exact message.
if [ "$fixed" -eq 0 ]; then
    echo "❌ repaired 0 volume(s) for project '$PROJECT' -- every volume was absent." >&2
    echo "   If this project has never been started, that's expected -- ignore this." >&2
    echo "   Otherwise \$PROJECT likely resolved wrong. Pass the real one explicitly:" >&2
    echo "     COMPOSE_PROJECT_NAME=<actual-project> $0" >&2
    exit 1
fi

echo "repaired $fixed volume(s); restart the workers to pick it up:"
echo "  docker compose restart celery-worker celery-cpu-worker"
