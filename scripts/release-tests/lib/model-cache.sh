#!/bin/bash
# model-cache.sh — seeding the release-test model cache.
#
# The big trees (huggingface, nltk_data) are hardlinked from the source cache: cheap, no data
# duplication, safe because nothing rewrites them in place. Trees a consumer rewrites in place
# (MC_NO_HARDLINK_SUBDIRS) are real copies.
#
# Depends on guardrails.sh for gr_log/gr_ok/gr_warn/gr_die; source it first.

# Cache subdirectories that must be a REAL COPY: the consumer is ALLOWED to rewrite the files
# in place, and a hardlink would let that rewrite reach back through the shared cache to a
# live source it must never touch.
#
# engine: `ot-engine` writes under `${MODEL_CACHE_DIR}/engine` in place (the `models verify`
# marker engine-provision.json, the speakrs tune file, the CUDA kernel cache). Unlike
# HuggingFace's content-addressed blob store, those files are the same path every time, so a
# rewrite is a rewrite of whatever the path is linked to — and test-upgrade.sh's shared cache is
# mounted directly as MODEL_CACHE_DIR for the stacks under test and seeded by HARDLINK from this
# host's own live cache. A hardlinked engine subtree would let a rehearsal corrupt the live
# host's engine weights, silently.
MC_NO_HARDLINK_SUBDIRS=("engine")

mc_is_no_hardlink_subdir() {
    local candidate="$1" sub
    for sub in "${MC_NO_HARDLINK_SUBDIRS[@]}"; do
        [[ "$candidate" == "$sub" ]] && return 0
    done
    return 1
}

# Seed one cache subdirectory from a source tree.
#
# Hardlinks (cheap, no disk cost) for ordinary trees; a real copy for the ones whose consumer
# can rewrite files in place (MC_NO_HARDLINK_SUBDIRS). Falls back to a plain copy
# if rsync is unavailable or fails, because a slow correct seed beats a fast
# broken one.
mc_seed_subdir() {
    local src_root="$1" dst_root="$2" sub="$3"
    local src="$src_root/$sub" dst="$dst_root/$sub"

    # ⚠️ A MISSING SOURCE IS ANNOUNCED, NOT SWALLOWED.
    #
    # This was a bare `[[ -d "$src" ]] || return 0`, and that silence is how the shared
    # rehearsal cache went four weeks with a subdirectory missing while every caller
    # asked for it and every caller reported "model cache seeded". The visible consequence
    # was a cold download at first start, on a path the harness believes it pre-seeded
    # specifically so it would not depend on the network mid-rehearsal.
    #
    # `gr_warn`, not `gr_die`: a subdir a particular source genuinely does not have
    # (`onnx` only exists on newer releases) must not
    # abort a rehearsal. But it must be in the log, because "it will download on first start"
    # is a fact about the run's duration and its network dependence.
    if [[ ! -d "$src" ]]; then
        gr_warn "model cache: no '$sub' under $src_root — it will download/export on first start"
        return 0
    fi
    mkdir -p "$dst"

    if mc_is_no_hardlink_subdir "$sub"; then
        # Real copy — see MC_NO_HARDLINK_SUBDIRS (a consumer that can rewrite in place, e.g.
        # engine). --copy-links so a symlink in the source cannot smuggle a link into the copy.
        if command -v rsync >/dev/null 2>&1; then
            rsync -a --copy-links "$src/" "$dst/" 2>/dev/null ||
                cp -rL "$src/." "$dst/" 2>/dev/null ||
                gr_warn "could not seed $sub — it will download on first start"
        else
            cp -rL "$src/." "$dst/" 2>/dev/null ||
                gr_warn "could not seed $sub — it will download on first start"
        fi
    else
        if command -v rsync >/dev/null 2>&1; then
            rsync -a --link-dest="$src/" "$src/" "$dst/" 2>/dev/null ||
                cp -rL "$src/." "$dst/" 2>/dev/null ||
                gr_warn "could not seed $sub — it will download on first start"
        else
            cp -rL "$src/." "$dst/" 2>/dev/null ||
                gr_warn "could not seed $sub — it will download on first start"
        fi
    fi
    return 0
}

# Seed a whole cache: every subdirectory present in the source.
mc_seed_cache() {
    local src_root="$1" dst_root="$2"
    shift 2
    local subs=("$@")

    if [[ ${#subs[@]} -eq 0 ]]; then
        subs=(huggingface nltk_data engine)
    fi

    local sub
    for sub in "${subs[@]}"; do
        mc_seed_subdir "$src_root" "$dst_root" "$sub"
    done

    return 0
}

# The live host cache the shared rehearsal cache is seeded FROM: the MAIN checkout's
# `models/`, in every scenario. Derived, not hardcoded per scenario: it was spelled out as an
# absolute literal in exactly one of the three scenarios, which is why only that one could ever
# repair the shared cache.
#
# ⚠️ The main checkout, not REPO_ROOT. A rehearsal normally runs from a git worktree
# (`.claude/worktrees/<name>`), and a worktree has no `models/` of its own: the deployment's
# cache lives beside the main checkout. `${REPO_ROOT}/models` made Scenarios A and C warn "no
# live cache at <worktree>/models" while Scenario B, whose copy was the absolute literal, topped
# up from the main checkout (rehearsal run 2, 2026-12-10). The main checkout is the parent of
# the repository's common git dir (`git rev-parse --git-common-dir`, which a worktree shares
# with it); outside git, or in a bare layout, REPO_ROOT stands.
mc_live_cache_dir() {
    if [[ -n "${MC_LIVE_CACHE_DIR:-}" ]]; then
        printf '%s\n' "$MC_LIVE_CACHE_DIR"
        return 0
    fi
    local root="${REPO_ROOT:-.}" common=""
    common="$(git -C "$root" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || common=""
    if [[ "$common" == */.git ]]; then
        root="${common%/.git}"
    fi
    printf '%s\n' "$root/models"
}

# mc_cold_seed_usable DIR
#
# True when DIR (Scenario D's `cache`, OT_COLD_CACHE_SEED) holds a VERIFIED engine provisioning
# run: `engine/engine-provision.json`, the marker `ot-engine models verify` writes, non-empty.
#
# Keyed on what D produces. Provisioning is engine-only (`download-models.sh` pulls the engine's
# sets and the punkt_tab data into `engine/` and `nltk_data/`), so D's cache has no
# `huggingface/`. Scenario A keyed this on `huggingface/` and therefore never took D's cache:
# it fell through to the shared cache, which had no engine models either, and the engine
# registered no recogniser or diarizer (rehearsal run 2, 2026-12-10).
mc_cold_seed_usable() {
    [[ -n "${1:-}" && -s "$1/engine/engine-provision.json" ]]
}

# mc_require_engine_models CACHE_DIR
#
# Fail FAST when CACHE_DIR's engine model sets are not the verified, pinned sets of the engine
# manifest under test. Run after seeding and before any stack starts.
#
# Without models the engine advertises no `jobs.asr` / `jobs.diarize`, the backend refuses every
# file with FAILED_PRECONDITION, and the scenario only learns that after its 30-minute
# transcription wait (rehearsal run 2). The check is the Scenario D oracle's own engine unit
# (`lib/cold-model-download.py verify --units engine`): pinned sizes, converted outputs, the
# native Whisper export and a marker entry per set at the pinned revision. Not a second
# definition of "provisioned".
mc_require_engine_models() {
    local cache="${1:?mc_require_engine_models CACHE_DIR}"
    local oracle manifest out rc=0
    oracle="$(dirname "${BASH_SOURCE[0]}")/cold-model-download.py"
    manifest="${MC_ENGINE_MANIFEST:-${REPO_ROOT:?REPO_ROOT unset}/engine/models/manifest.toml}"
    out="$(python3 "$oracle" verify --cache "$cache" --manifest "$manifest" --units engine \
        --optional-sets "${OT_ENGINE_OPTIONAL_SETS:-}" 2>&1)" || rc=$?
    if ((rc == 0)); then
        gr_ok "engine models verified in $cache (pinned sets of $manifest)"
        return 0
    fi
    gr_die "the engine models in $cache are not provisioned (oracle rc=$rc): ${out//$'\n'/; }
Starting the stack would leave the engine with no recogniser or diarizer, and the scenario would
only fail after its transcription wait. Provision the cache first: let Scenario D's cold download
seed it (release.sh rehearse), or run ./scripts/download-models.sh against $(mc_live_cache_dir)."
}

# mc_topup_from_live LIVE_ROOT SHARED_ROOT SUBDIR...
#
# Fill in cache subdirectories that the shared cache is MISSING (absent, or present but
# empty) and the live cache has. Returns 0 always; a subdir neither side has is reported by
# mc_seed_subdir's warning.
#
# WHY THIS IS A SHARED FUNCTION RATHER THAN test-upgrade.sh's PRIVATE `if`
#
# `.seeded-from-live` means "seeded", not "seeded COMPLETELY" — a cache written by an older
# revision of this harness is missing every subdir added since. test-upgrade.sh had a
# hand-rolled top-up for exactly one subdir (`diar-native`, issue #670) inside its own reuse
# branch, so:
#   * the two OTHER scenarios seed from the shared cache and could never repair it — they
#     would silently start with no diar-native export and pay a full ONNX export at first
#     boot (test-fresh-install.sh's phase 03, test-lite-mode.sh's phase 03);
#   * MEASURED 2026-09-07, before this change: the shared cache at
#     $OT_SHARED_MODEL_CACHE had `.seeded-from-live` dated
#     2026-08-10 and NO `diar-native` directory at all, while the live cache had 462 MB of
#     exported weights sitting right there;
#   * and the next subdir added would have repeated the whole story, because a one-subdir
#     `if` does not generalise.
#
# Called by all three scenarios' phase 03, so whichever runs FIRST repairs the shared cache
# and the other two then seed from a complete one.
mc_topup_from_live() {
    local live_root="$1" shared_root="$2"
    shift 2
    local subs=("$@")
    ((${#subs[@]})) || subs=(huggingface nltk_data engine)

    [[ -d "$live_root" ]] || {
        gr_warn "model cache: no live cache at $live_root — cannot top up the shared cache"
        return 0
    }

    local sub topped=()
    for sub in "${subs[@]}"; do
        # Present AND non-empty in the shared cache -> nothing to do. An empty directory is
        # "missing" here: mkdir -p in every caller creates the shell of a subdir that was
        # never populated, so a `-d` test alone reports success for the exact state this
        # function exists to repair.
        [[ -n "$(ls -A "$shared_root/$sub" 2>/dev/null)" ]] && continue
        [[ -n "$(ls -A "$live_root/$sub" 2>/dev/null)" ]] || continue
        gr_log "shared model cache is missing '$sub' — topping it up from $live_root"
        mc_seed_subdir "$live_root" "$shared_root" "$sub"
        topped+=("$sub")
    done

    if ((${#topped[@]})); then
        gr_ok "topped up the shared model cache: ${topped[*]}"
    fi
    return 0
}

# mc_prepare_shared_cache SHARED_ROOT
#
# test-upgrade.sh's persistent shared cache, which it mounts DIRECTLY as MODEL_CACHE_DIR for the
# stacks under test: HuggingFace 503s and rate limits repeatedly flaked runs that downloaded,
# and a cache outside any test root survives --cleanup.
#
# First use (no `.seeded-from-live` sentinel): seed it from the live cache — hardlinks for the
# big trees, a REAL copy of engine, which the engine rewrites in place (MC_NO_HARDLINK_SUBDIRS).
# Every later use: top it up (the sentinel means "seeded", not "seeded completely"; see
# mc_topup_from_live). Then require verified engine models: the TO stack serves nothing
# without them, and the upgrade would only find out after its transcription wait.
mc_prepare_shared_cache() {
    local shared="${1:?mc_prepare_shared_cache SHARED_ROOT}" live
    live="$(mc_live_cache_dir)"
    mkdir -p "$shared/huggingface" "$shared/nltk_data" "$shared/engine"
    if [[ ! -f "$shared/.seeded-from-live" ]]; then
        if [[ -d "$live/huggingface" ]]; then
            gr_log "seeding shared model cache from live cache $live (one-time)"
            mc_seed_cache "$live" "$shared" huggingface nltk_data engine
            gr_ok "shared model cache seeded from live cache"
        else
            gr_warn "no live model cache at $live to seed the shared cache from"
        fi
        touch "$shared/.seeded-from-live" # seeded, or attempted: the top-up repairs it later
    else
        gr_ok "reusing persistent shared model cache at $shared"
        mc_topup_from_live "$live" "$shared" huggingface nltk_data engine
    fi
    mc_require_engine_models "$shared"
}
