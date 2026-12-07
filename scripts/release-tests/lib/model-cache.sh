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

# The live host cache the shared rehearsal cache is seeded FROM. Derived, not hardcoded per
# scenario: it was spelled out as an absolute literal in exactly one of the three scenarios,
# which is why only that one could ever repair the shared cache.
mc_live_cache_dir() {
    printf '%s\n' "${MC_LIVE_CACHE_DIR:-${REPO_ROOT:-.}/models}"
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
