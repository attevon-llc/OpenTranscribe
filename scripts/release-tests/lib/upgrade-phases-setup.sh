#!/bin/bash
# Sourced by scripts/release-tests/test-upgrade.sh: phases 00-06 of the upgrade scenario: preflight, builds, the FROM stack, seeding, the pre-upgrade snapshot.
# Defines functions only (plus the shared state the phases read); needs the caller's variables and libs.

# The caller runs under these options; restating them lets shellcheck see that errexit is on here.
set -euo pipefail

# ─── Phase implementations ──────────────────────────────────────────────────

# Names are DERIVED from docker-compose.yml's container_name: set (gr_colliding_container_names), not a
# `^opentranscribe-` prefix: the unrelated `opentranscribe-homepage` site (own project, port 8300) matched the
# prefix and refused all three v0.6.0 rehearsal scenarios, and the stopped-container sweep would have `docker rm`'d it.
ensure_clean_test_state() {
    # Refuse if any live opentranscribe-* container is currently running.
    #
    # The scenario's own compose project (GR_SCENARIO_PROJECT: the stock `opentranscribe`, or a
    # namespaced hop's namespace), by label: that also covers `ot-engine`, which has no
    # `container_name`. A namespaced hop never looks at, stops or removes the stock project, which
    # the stock chain may be running beside it.
    local project="${GR_SCENARIO_PROJECT:?}"
    local running running_project
    running=$(gr_colliding_container_names "" || true)
    running_project=$(docker ps --format '{{.Names}}' \
        --filter "label=com.docker.compose.project=${project}" || true)
    if [[ -n "$running" || -n "$running_project" ]]; then
        gr_die "containers of this scenario's names or project ${project} are running:
$running
$running_project

Stop them with: ./opentr.sh stop  (preserves all data), or the scenario's --cleanup"
    fi
    # Remove stopped containers of this scenario's names or project (would collide on container_name)
    local stopped stopped_project
    stopped=$(gr_colliding_container_names "-a" || true)
    stopped_project=$(docker ps -a --format '{{.Names}}' \
        --filter "label=com.docker.compose.project=${project}" || true)
    stopped="$(printf '%s\n%s' "$stopped" "$stopped_project" | sed '/^$/d' | sort -u)"
    if [[ -n "$stopped" ]]; then
        gr_log "removing stopped containers of project ${project} from previous runs"
        printf '%s\n' "$stopped" | xargs -r docker rm >/dev/null 2>&1 || true
    fi
    # Leftover volumes of this scenario's compose project from previous test runs, by project
    # LABEL, never a name prefix (the homepage project's volumes match `^opentranscribe_`).
    local stale_vols
    stale_vols=$(docker volume ls --format '{{.Name}}' \
        --filter "label=com.docker.compose.project=${project}" || true)
    if [[ -n "$stale_vols" ]]; then
        gr_log "removing stale ${project} volumes from previous runs:"
        echo "$stale_vols" | sed 's/^/  /' >&2
        for vol in $stale_vols; do
            docker volume rm "$vol" >/dev/null 2>&1 ||
                gr_warn "could not remove volume $vol (may be in use)"
        done
    fi
    gr_ok "test state clean — no live containers, no stale volumes"
}

phase_00_preflight() {
    ensure_secrets_file
    gr_preflight
    ensure_clean_test_state
    # If a previous crashed run left the default bridge network in a stale
    # state, clear it now so we don't discover it mid-phase-07 when the only
    # available workaround would be a daemon restart (which real users
    # cannot perform). See _clean_stale_opentranscribe_network below.
    _clean_stale_opentranscribe_network
}

phase_01_build_local_images() {
    # Only :${LOCAL_IMAGE_TAG}, never :latest: retagging :latest locally would affect the live
    # production deployment on this host if its containers ever restart. The build stage made
    # these; a missing one is built through the release's one build entry, never a private
    # `docker build` (RH-5). The engine is a service of every stack; deploy/compose/docker-compose.prod.yml
    # names davidamacey/opentranscribe-engine:${OT_IMAGE_TAG}.
    gr_build_missing_release_images "$LOCAL_IMAGE_TAG" backend frontend engine
}

phase_01b_build_docs_image() {
    # docs is a released image like any other, so the upgrade moves it the same way, by tag.
    # Without it the after-stack has no :$LOCAL_IMAGE_TAG docs image and falls back to
    # deploy/compose/docker-compose.prod.yml's `build: context: ./docs-site`, which rehearses a
    # Docusaurus build rather than the image upgrade a real user gets.
    gr_build_missing_release_images "$LOCAL_IMAGE_TAG" docs
}

phase_02_verify_from_version() {
    gr_log "verifying every image ${FROM_VERSION} installs is still published"
    # Through ver_release_installable, not bare `docker manifest inspect` calls: those asked the
    # registry questions the memo (ver_image_published) already answered while deriving the
    # sources, against a 100-pulls-per-6h anonymous budget. It checks our backend + frontend AND
    # the third-party images FROM's compose pins: v0.5.1's MinIO image is gone from quay.io, and
    # checking only our two images let that hop die in `opentranscribe.sh start` (run 2).
    ver_release_installable "$FROM_VERSION" ||
        gr_die "${FROM_VERSION} cannot be installed from published images (see the line above)"
    gr_ok "${FROM_VERSION} images present on their registries"
}

ut_ensure_from_worktree() { # scratch: dropped on every exit, so a resumed run re-creates it
    local worktree="$TEST_ROOT/worktree-${FROM_VERSION}"
    [[ -d "$worktree" ]] && return 0
    gr_remove_worktrees_under "$worktree"
    gr_log "creating git worktree at $worktree"
    git -C "$REPO_ROOT" worktree add --detach "$worktree" "$FROM_VERSION"
}
_ut_drop_worktrees() { gr_remove_worktrees_under "$TEST_ROOT"; }

phase_03_prepare_v033_compose() {
    local worktree="$TEST_ROOT/worktree-${FROM_VERSION}"
    local stage="$TEST_ROOT/before"
    mkdir -p "$stage"

    cp "$worktree/docker-compose.yml" "$stage/docker-compose.yml"
    local prod overlay_dir # FROM's own layout: the root before 0.7.0, deploy/compose/ since
    prod="$(cp_overlay_path "$worktree" prod)" && overlay_dir="$(dirname "$prod")"
    [[ -f "$worktree/$prod" ]] || gr_die "$FROM_VERSION worktree missing $prod"
    mkdir -p "$stage/$overlay_dir" && cp "$worktree/$prod" "$stage/$prod"

    # Some older releases mount ./database/init_db.sql into postgres for
    # first-boot bootstrapping (v0.3.3 did; newer releases use Alembic
    # exclusively). FEATURE-DETECTED rather than version-gated, so this needs no
    # edit as FROM moves forward and still works if an old FROM is pinned.
    if [[ -d "$worktree/database" ]]; then
        rm -rf "$stage/database"
        cp -R "$worktree/database" "$stage/database"
        gr_ok "copied database/ bootstrap from the $FROM_VERSION worktree"
    fi

    # Inject the release-test label so cleanup can find managed resources.
    # No container/volume rename — we use the stock 'opentranscribe-*' names
    # that the live deployment also uses. The live deployment is stopped
    # before tests run, so there is no collision.
    cp_inject_labels_all "$stage" "$TEST_LABEL"

    # Prod file: pin image tag to FROM_VERSION + label injection. The FROM release's images come
    # from this host when it already holds them (pull_policy: missing; plan 7.5, owner rule
    # 2026-12-19: a pre-publish rehearsal never re-downloads what the host has) and are pulled
    # otherwise. OT_UPGRADE_FROM_PULL=always forces the Docker Hub pull of a new user's upgrade.
    local from_policy="${OT_UPGRADE_FROM_PULL:-missing}"
    [[ "$from_policy" == missing || "$from_policy" == always ]] ||
        gr_die "OT_UPGRADE_FROM_PULL must be missing or always, not '$from_policy'"
    cp_force_pull_policy "$stage/$prod" "$from_policy"
    _record_from_image_source "$from_policy"
    cp_pin_image_tag "$stage/$prod" backend "$FROM_VERSION"
    cp_pin_image_tag "$stage/$prod" frontend "$FROM_VERSION"
    for svc in celery-worker celery-cpu-worker celery-nlp-worker celery-embedding-worker celery-download-worker celery-redaction celery-cloud-asr-worker celery-beat flower internal-rpc; do
        cp_pin_image_tag "$stage/$prod" "$svc" "$FROM_VERSION" 2>/dev/null || true
    done

    # The FROM release's own GPU overlay, when it shipped one (this release retired it, so there is no
    # fallback to the current tree).
    local src_gpu="$worktree/$overlay_dir/docker-compose.gpu.yml" # move-map: keep
    if [[ "$TEST_USE_GPU" == "true" && -f "$src_gpu" ]]; then
        cp "$src_gpu" "$stage/$overlay_dir/docker-compose.gpu.yml" # move-map: keep
        gr_ok "GPU overlay copied from the $FROM_VERSION worktree"
    fi

    # Stage the FROM release's OWN management script, plus whatever else that release
    # shipped alongside it, so phase 04 can start this stack the way a real user on
    # $FROM_VERSION starts theirs.
    #
    # It must be FROM's copy, not HEAD's. A deployment keeps running the script it was
    # installed with until the operator runs `update-full`, which is the one command
    # that re-downloads it (docs-site/docs/operations/upgrading.md). Using HEAD's here
    # meant the FROM stack was driven by a script that release never shipped — so a
    # regression in FROM's own `start`/`get_compose_files` was invisible, and so was any
    # incompatibility between an older script and a newer compose file.
    # REHEARSAL_ALIGNMENT_PLAN.md finding C.
    #
    # common.sh itself exists at every tag back to v0.1.0 (verified: `git show
    # v0.1.0:scripts/common.sh` succeeds) -- issue #783 corrected this comment, which  # move-map: keep
    # previously claimed the file postdates issue #613. What #613 actually changed is
    # that opentranscribe.sh started SOURCING it (for backup/restore); the FROM
    # release's own opentranscribe.sh already decides whether it wants the file via
    # _manager_source_for's feature-detection below, so this `-f` guard is just
    # defensive (tolerating a hypothetical FROM release that removed the file again),
    # not a version-gate on when the file appeared.
    [[ -f "$worktree/opentranscribe.sh" ]] ||
        gr_die "$FROM_VERSION worktree has no opentranscribe.sh — that release had no shipped management script, so this scenario cannot represent a real user of it"
    cp "$worktree/opentranscribe.sh" "$stage/opentranscribe.sh"
    chmod +x "$stage/opentranscribe.sh"
    cp_copy_manager_helpers "$worktree" "$stage"
    gr_ok "staged $FROM_VERSION's own opentranscribe.sh at $stage"

    # Model cache strategy: a PERSISTENT shared cache across test runs (it lives outside any
    # test root, so it survives --cleanup), seeded once from this host's live cache, topped up
    # on every later run, and required to hold verified engine models before anything starts.
    # See mc_prepare_shared_cache in lib/model-cache.sh.
    # The trees the FROM release itself mounts are seeded too, so its stack downloads nothing.
    local shared_cache="$OT_SHARED_MODEL_CACHE"
    local model_cache="$shared_cache"
    local -a from_cache_trees=()
    mapfile -t from_cache_trees < <(mc_compose_cache_subdirs "$worktree/docker-compose.yml" "$worktree/$prod")
    mc_prepare_shared_cache "$model_cache" "${from_cache_trees[@]}"

    docker run --rm -v "$model_cache:/models" busybox:1.37.0@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028 \
        sh -c "$(mc_scoped_chown_script /models 755)" >/dev/null 2>&1 ||
        gr_warn "could not chown model cache (may need sudo)"

    # Generate a .env for the FROM stack with isolated credentials.
    cat >"$stage/.env" <<EOF
# Auto-generated by test-upgrade.sh phase 3
COMPOSE_PROJECT_NAME=${GR_SCENARIO_PROJECT}
# Pin model cache to an absolute path so the chown above takes effect
# (default is ./models relative to the compose file location).
MODEL_CACHE_DIR=$model_cache
FRONTEND_PORT=$TEST_FRONTEND_PORT
BACKEND_PORT=$TEST_BACKEND_PORT
FLOWER_PORT=$TEST_FLOWER_PORT
POSTGRES_PORT=$TEST_POSTGRES_PORT
REDIS_PORT=$TEST_REDIS_PORT
MINIO_PORT=$TEST_MINIO_PORT
MINIO_CONSOLE_PORT=$TEST_MINIO_CONSOLE_PORT
OPENSEARCH_PORT=$TEST_OPENSEARCH_PORT
POSTGRES_USER=postgres
POSTGRES_PASSWORD=$(openssl rand -hex 16)
POSTGRES_DB=opentranscribe
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=$(openssl rand -hex 16)
MINIO_BUCKET=opentranscribe
JWT_SECRET_KEY=$(openssl rand -hex 32)
ENCRYPTION_KEY=upgrade-test-$(openssl rand -hex 16)
# Required for phase 05's login to succeed at all (issue #284 A0.9). With ENVIRONMENT
# unset (fail-closed default "production", same reasoning as the REDIS_PASSWORD comment
# below), is_hardened is true, and the seeder NEVER creates the well-known
# admin@example.com / "password" super_admin -- it generates a random password instead
# and only logs it once at container startup, which this harness has no way to capture.
# Setting INITIAL_ADMIN_PASSWORD explicitly forces the known credential while leaving
# every other hardened-mode control (Secure cookies, rate limits, DEBUG off) untouched,
# which is what "a real user's install" is supposed to mean here -- ENVIRONMENT=development
# would relax those too and stop representing one.
INITIAL_ADMIN_PASSWORD=$TEST_ADMIN_PASSWORD
INITIAL_ADMIN_EMAIL=$TEST_ADMIN_EMAIL
HUGGINGFACE_TOKEN=${HUGGINGFACE_TOKEN:-}
WHISPER_MODEL=large-v3-turbo
MODEL_CACHE_DIR=$model_cache
GPU_DEVICE_ID=$TEST_GPU_DEVICE_ID
USE_GPU=true
# The persisted CPU-only opt-out setup-opentranscribe.sh --cpu writes, and the signal
# the TO release's get_compose_files() reads to skip the GPU overlay. The FROM release
# may predate it and simply not find a GPU overlay staged (phase 03 only stages one when
# TEST_USE_GPU=true); the TO side honours this, so both halves of the upgrade agree on
# the topology instead of the harness deciding by withholding a file.
FORCE_CPU_MODE=$([[ "$TEST_USE_GPU" == "true" ]] && echo false || echo true)
COMPUTE_TYPE=float16
BATCH_SIZE=16
LLM_PROVIDER=
# Required by _validate_production_secrets on BOTH sides of the upgrade. Omitting
# it made the v0.5.0 backend refuse to start after the upgrade while v0.4.1 booted
# fine from the same file -- v0.4.1's gate was fail-OPEN (ENVIRONMENT defaulted to
# "development"), v0.5.0's is fail-CLOSED. That divergence is a real breaking
# change for users and is tracked in #410; this line is about the harness
# representing a correctly-configured deployment, not about hiding it.
REDIS_PASSWORD=$(openssl rand -hex 16)
$(et_service_credentials)
# Pins every service image (this scenario writes its own .env, not env-template.sh's);
# phase 07 rewrites it to the target version when the stack is swapped.
OT_IMAGE_TAG=${OT_TEST_IMAGE_TAG:-latest}
EOF
    # A namespaced hop renames the FROM release's containers and moves its ports (no-op for the
    # stock hop). Again after the swap (phase 07) and on the rollback tree (phase 13).
    sc_apply_namespace "$stage"
    chmod 600 "$stage/.env"
    gr_ok "$FROM_VERSION compose staged at $stage"
}

# _record_from_image_source POLICY -- write which FROM release images this host already held, and
#   so where phase 04's `start` takes them from, to $TEST_ROOT/from-images.txt (the run's evidence).
_record_from_image_source() {
    local policy="$1" repo image where
    {
        echo "pull_policy=${policy}"
        for repo in backend frontend; do
            image="${DOCKERHUB_USERNAME:-davidamacey}/opentranscribe-${repo}:${FROM_VERSION}"
            if docker image inspect "$image" >/dev/null 2>&1; then
                where=local
                [[ "$policy" == always ]] && where="docker-hub (forced; a local copy exists)"
            else
                where=docker-hub
            fi
            printf '%s\t%s\n' "$image" "$where"
        done
    } >"$TEST_ROOT/from-images.txt"
    gr_log "FROM images: $(tail -n +2 "$TEST_ROOT/from-images.txt" | tr '\t\n' ': ')"
}

phase_04_start_from_stack() {
    local stage="$TEST_ROOT/before"

    # ── Start the FROM stack with the FROM release's OWN shipped script. ───────
    #
    # `./opentranscribe.sh start` is what a real user on $FROM_VERSION runs; phase 03
    # staged that release's own copy of it beside its own compose files. Two things
    # this replaces, both of which were second implementations of shipped logic:
    #
    #   * a hand-built `-f docker-compose.yml -f deploy/compose/docker-compose.prod.yml [-f
    #     <gpu overlay>]` chain keyed on the harness's own TEST_USE_GPU, which
    #     left FROM's get_compose_files() — GPU vs CPU-only, nginx — never
    #     executed by a release gate; and
    #   * an explicit `compose pull`. Phase 03 sets pull_policy (missing: the host's copy when it
    #     has one, else Docker Hub) on the FROM prod overlay, so `up` pulls on its own, as a real
    #     user's `start` does.
    #
    # `./opentr.sh` is deliberately not used anywhere in this scenario: it is the
    # DEVELOPMENT script, absent from release-manifest.txt on purpose, and no curl
    # install has it (see _stage_manager_at's comment for the measured reason).
    # Full write-up: REHEARSAL_ALIGNMENT_PLAN.md finding A/C.
    pushd "$stage" >/dev/null
    gr_log "running '${FROM_VERSION}'s own ./opentranscribe.sh start (real user path; images per $TEST_ROOT/from-images.txt)"
    ./opentranscribe.sh start || {
        popd >/dev/null
        gr_die "'${FROM_VERSION} opentranscribe.sh start' failed"
    }
    popd >/dev/null

    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    ac_wait_for_health 900
}

phase_05_seed_data() {
    API_BASE="http://localhost:${TEST_BACKEND_PORT}/api"
    export API_BASE
    # The backend creates a default admin (admin@example.com / password) on first
    # start, so registration is not needed.
    ac_login "$TEST_ADMIN_EMAIL" "$TEST_ADMIN_PASSWORD"

    [[ -d "$TEST_MEDIA_DIR" ]] || gr_die "TEST_MEDIA_DIR missing: $TEST_MEDIA_DIR"
    local media_files=()
    while IFS= read -r f; do
        media_files+=("$f")
        # SORTED, then the first two: `find` alone is in arbitrary directory order, so WHICH files
        # get seeded would vary between runs and phase 11 could not reliably reserve an unseeded
        # file (the "new data post-upgrade" assertion would re-upload something already present).
    done < <(find "$TEST_MEDIA_DIR" -maxdepth 1 -type f \
        \( -iname "*.mp3" -o -iname "*.m4a" -o -iname "*.mp4" \
        -o -iname "*.wav" -o -iname "*.flac" -o -iname "*.ogg" \) \
        -size "-$TEST_MEDIA_MAX_SIZE" | sort | head -2)
    ((${#media_files[@]} > 0)) || gr_die "no media files in $TEST_MEDIA_DIR (need 1-2 small audio/video files)"

    local file_ids=()
    for path in "${media_files[@]}"; do
        local fid
        fid=$(ac_upload_file "$path")
        gr_log "queued upload: $(basename "$path") -> uuid=$fid"
        file_ids+=("$fid")
    done

    for fid in "${file_ids[@]}"; do
        ac_wait_for_file_status "$fid" 1800
    done
    printf '%s\n' "${file_ids[@]}" >"$TEST_ROOT/seeded-file-ids.txt"
    # Recorded so phase 11 can pick a file that was NOT seeded here. If it
    # re-uploaded a seeded file, a pass could come from pre-upgrade state
    # rather than from the upgraded stack doing new work.
    printf '%s\n' "${media_files[@]##*/}" >"$TEST_ROOT/seeded-media-names.txt"
    gr_ok "seeded $(wc -l <"$TEST_ROOT/seeded-file-ids.txt") files"
}

snapshot_state() {
    local label="$1" # "before" or "after"
    local out="$TEST_ROOT/snapshots/$label"
    mkdir -p "$out"

    # Ensure API_BASE is set even when resuming from a later phase that
    # didn't run phase_04/phase_08 (which would otherwise export it).
    API_BASE="${API_BASE:-http://localhost:${TEST_BACKEND_PORT}/api}"
    export API_BASE

    gr_log "snapshotting state to $out"

    # API surface: the sorted "METHOD /path" set from the running stack's
    # OpenAPI document. Diffed in phase 10 to catch a route that disappeared
    # across the upgrade — a break for every existing client, and something no
    # data-level assertion can see.
    #
    # Tolerant of absence: a hardened deployment serves no openapi.json
    # (ENABLE_API_DOCS=false), and an old FROM may not expose it at this path.
    # Phase 10 records SKIP rather than failing when either side is empty.
    curl -fsS --max-time 15 "http://localhost:${TEST_BACKEND_PORT}/api/openapi.json" 2>/dev/null |
        python3 -c '
import json, sys
try:
    spec = json.load(sys.stdin)
except Exception:
    sys.exit(1)
for path, methods in sorted(spec.get("paths", {}).items()):
    for method in sorted(methods):
        if method.lower() in {"get", "post", "put", "patch", "delete"}:
            print(f"{method.upper()} {path}")
' >"$out/routes.txt" 2>/dev/null || : >"$out/routes.txt"
    gr_log "  captured $(wc -l <"$out/routes.txt") API routes"

    # Runtime build identity, so the report says what was actually running on
    # each side rather than what we believe we deployed.
    curl -fsS --max-time 10 "http://localhost:${TEST_BACKEND_PORT}/api/version" \
        >"$out/version.json" 2>/dev/null ||
        echo '{"version":"unavailable"}' >"$out/version.json"

    # Postgres deterministic queries (the scenario's postgres service, found by label, and the
    # 'postgres' superuser).
    # All queries are tolerant of missing tables: an old FROM may predate
    # alembic_version (bootstrapped via init_db.sql) or lack newer tables.
    local pg
    pg="$(sc_container postgres)"
    docker exec "$pg" psql -U postgres -d opentranscribe -tAc \
        "SELECT version_num FROM alembic_version" >"$out/alembic_head.txt" 2>/dev/null ||
        echo "(alembic_version table absent — pre-Alembic schema)" >"$out/alembic_head.txt"
    docker exec "$pg" psql -U postgres -d opentranscribe -tAc \
        "SELECT id, filename, status FROM media_file ORDER BY id" >"$out/media_files.txt" 2>/dev/null ||
        echo "(media_file query failed)" >"$out/media_files.txt"
    # transcript_segment.file_id was renamed to media_file_id at some point;
    # try the new name first, fall back to the old name for v0.3.3.
    docker exec "$pg" psql -U postgres -d opentranscribe -tAc \
        "SELECT media_file_id, COUNT(*) FROM transcript_segment GROUP BY media_file_id ORDER BY media_file_id" >"$out/segment_counts.txt" 2>/dev/null ||
        docker exec "$pg" psql -U postgres -d opentranscribe -tAc \
            "SELECT file_id, COUNT(*) FROM transcript_segment GROUP BY file_id ORDER BY file_id" >"$out/segment_counts.txt" 2>/dev/null ||
        echo "(transcript_segment query failed)" >"$out/segment_counts.txt"
    docker exec "$pg" psql -U postgres -d opentranscribe -tAc \
        "SELECT id, name FROM speaker ORDER BY id" >"$out/speakers.txt" 2>/dev/null ||
        echo "(speaker table query failed — schema may differ)" >"$out/speakers.txt"
    # display_name per speaker (id|name), for phase 11b's "names survive the upgrade" check.
    # Recorded as a parenthesised marker when the FROM schema cannot answer.
    fc_snapshot_speaker_names "$out/speaker_display_names.txt"
    # Row counts for phase 11b's "the upgrade ran over a POPULATED database and lost nothing". Taken
    # before the v448 seed below so the seed never inflates the baseline; the post-upgrade file also
    # carries the stamped-speaker count the v449 backfill record is compared with.
    if [[ "$label" == "after" ]]; then
        fc_snapshot_counts "$out/row_counts.txt" post || true
        # v448 ran during this startup: capture what it did to the rows seeded BEFORE it.
        fc_snapshot_v448_tasks "$out/v448_tasks.txt" || true
    else
        fc_snapshot_counts "$out/row_counts.txt" pre || true
        # Give v448 real work: duplicate and superseded ACTIVE task rows the FROM schema accepts
        # (fc_seed_v448_tasks records "not applicable" instead when FROM already shipped v448).
        FC_FROM_BACKEND_DIR="$TEST_ROOT/worktree-${FROM_VERSION}/backend"
        export FC_FROM_BACKEND_DIR FROM_VERSION
        fc_seed_v448_tasks "$out/v448_seed.txt" || true
    fi

    # MinIO ETag list (proves no object body mutation)
    local minio
    minio="$(sc_container minio)"
    docker exec "$minio" sh -c '
        mc alias set local http://localhost:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null 2>&1 || true
        mc ls --recursive --json local/opentranscribe 2>/dev/null
    ' >"$out/minio_etags.json" 2>/dev/null || echo "[]" >"$out/minio_etags.json"

    # Transcript dump per file (for prefix comparison)
    if [[ -f "$TEST_ROOT/seeded-file-ids.txt" ]]; then
        while IFS= read -r fid; do
            ac_get_transcript "$fid" >"$out/transcript-$fid.json" 2>/dev/null || true
        done <"$TEST_ROOT/seeded-file-ids.txt"
    fi

    # File-level API listing
    ac_list_files >"$out/files.json" 2>/dev/null || true
}

phase_06_snapshot_pre() {
    snapshot_state before
}

# _capture_minio_etags OUT_PATH
#   Same MinIO ETag capture snapshot_state uses, factored out so the rollback
#   tail (phase 15, R-11) can call it around a DB-only restore without
#   re-running the rest of snapshot_state.
_capture_minio_etags() {
    local out="$1"
    local minio
    minio="$(sc_container minio)"
    docker exec "$minio" sh -c '
        mc alias set local http://localhost:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null 2>&1 || true
        mc ls --recursive --json local/opentranscribe 2>/dev/null
    ' >"$out" 2>/dev/null || echo "[]" >"$out"
}

# _stage_manager_at SRC_STAGE_DIR
#   (Re)stages a copy of opentranscribe.sh + scripts/lib/common.sh under TEST_ROOT, paired
#   with BOTH compose files + .env from SRC_STAGE_DIR (e.g. $TEST_ROOT/before or
#   $TEST_ROOT/after) so `docker compose exec ...` inside the staged opentranscribe.sh
#   resolves the SAME running project/containers this scenario already has up.
#   Echoes the staged directory.
#
#   Renamed from _stage_opentr_at (issue #613). opentr.sh is deliberately NOT on
#   release-manifest.txt — its backup/restore path uses bare `docker compose` with no
#   -f chain, which only works in a repo clone (opentr.sh exports COMPOSE_FILE with
#   deploy/compose/dev/docker-compose.dev.yml, which supplies image:/build: for every application service). A curl install has
#   no override file, so the base compose project alone is INVALID (measured: `docker
#   compose -f docker-compose.yml exec -T postgres echo hi` fails with "service ... has
#   neither an image nor a build context specified"). This function used to stage ONLY
#   docker-compose.yml for exactly that reason — which meant phase 06b was rehearsing a
#   broken command shape and never noticed, because SRC_STAGE_DIR's postgres container
#   was already running from an EARLIER, correctly-chained `docker compose up` (phase
#   04/08's own compose_args includes deploy/compose/docker-compose.prod.yml), so `exec` still found
#   it despite the invalid project. The fix stages opentranscribe.sh (which resolves its
#   own compose chain via get_compose_files(), including deploy/compose/docker-compose.prod.yml) and
#   both compose files, so this rehearses the command a real user actually has.
#
#   SECOND PARAMETER (optional): the directory to take opentranscribe.sh + common.sh
#   FROM, defaulting to $REPO_ROOT (i.e. HEAD, the TO release). Callers pass the FROM
#   worktree when the command being rehearsed is one that release actually shipped —
#   see _manager_source_for below, which decides that by FEATURE-DETECTING the arm
#   rather than by comparing versions.
_stage_manager_at() {
    local src_stage="$1"
    local script_src="${2:-$REPO_ROOT}"
    local dst="$TEST_ROOT/manager-stage"
    mkdir -p "$dst/scripts" "$dst/backups"
    cp "$script_src/opentranscribe.sh" "$dst/opentranscribe.sh"
    chmod +x "$dst/opentranscribe.sh"
    [[ -n "$(cp_manager_common_rel "$script_src")" ]] || gr_die "$script_src has no common.sh for the manager to source"
    # common.sh resolves its helpers relative to ITS OWN directory
    # (voiceprint_helper_path), so staging common.sh alone gives a manager that fails at
    # run time. Observed 2026-09-07: `./opentranscribe.sh backup` aborted the upgrade hop
    # at phase 06b because scripts/ops/voiceprint-backup.py was not staged beside it — and the
    # reason was invisible, since that error went to stdout inside the artifact redirect.
    # Copied conditionally: an older tag legitimately predates the helper.
    # backend/tests/unit/tooling/test_upgrade_manager_stage_helpers.py fails if common.sh ever
    # gains a sibling dependency that is not staged here.
    cp_copy_manager_helpers "$script_src" "$dst"
    cp "$src_stage/docker-compose.yml" "$dst/docker-compose.yml"
    cp_stage_manager_prod "$src_stage" "$dst" || gr_die "$src_stage has no prod overlay — opentranscribe.sh's" \
        "get_compose_files() needs it, and a base-only compose project is invalid (issue #613)"
    cp "$src_stage/.env" "$dst/.env"
    echo "$dst"
}

# _manager_source_for ARM
#   Echo the directory whose opentranscribe.sh should drive a given command, preferring
#   the FROM release's own copy and falling back to HEAD's when that release did not
#   ship the command at all.
#
#   FEATURE-DETECTED, never version-gated. Measured against the real FROM release
#   (v0.4.1): its opentranscribe.sh has no `backup|restore` arm — issue #613 moved
#   backup/restore into this script for v0.5.0 — and no `--version` handling in
#   `update`. So a v0.4.1 user genuinely CANNOT run `./opentranscribe.sh backup`, which
#   is exactly why upgrading.md also gives the raw `docker compose exec ... pg_dump`
#   recipe and why phase 06b takes BOTH artifacts. Asking the file whether it dispatches
#   the arm means this needs no edit as FROM moves forward: from v0.5.0 onward the
#   answer flips to "yes" on its own and the rehearsal becomes strictly more faithful.
#
#   Also requires scripts/lib/common.sh, since _stage_manager_at copies it unconditionally
#   and the backup/restore implementation lives there.
_manager_source_for() {
    local arm="$1"
    local from_dir="$TEST_ROOT/worktree-${FROM_VERSION}"
    if [[ -f "$from_dir/opentranscribe.sh" && -n "$(cp_manager_common_rel "$from_dir")" ]] &&
        grep -qE "^[[:space:]]*[a-z|-]*\b${arm}\b[a-z|-]*\)" "$from_dir/opentranscribe.sh"; then
        echo "$from_dir"
    else
        echo "$REPO_ROOT"
    fi
}
