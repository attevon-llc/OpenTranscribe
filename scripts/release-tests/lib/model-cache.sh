#!/bin/bash
# model-cache.sh — seeding the release-test model cache.
#
# The big trees (huggingface, nltk_data) are hardlinked from the source cache: cheap, no data
# duplication, safe because nothing rewrites them in place. The engine tree is split: its pinned
# weights are hardlinked, the files the engine writes (MC_ENGINE_WRITABLE) are real copies.
#
# Depends on guardrails.sh for gr_log/gr_ok/gr_warn/gr_die; source it first.

# Source of the main-checkout rule (ot_main_checkout_root), shared with test-runs-dir.sh.
# shellcheck source=main-checkout.sh
source "$(dirname "${BASH_SOURCE[0]}")/main-checkout.sh"

# Cache subdirectories seeded in two parts (see mc_seed_split_subdir): the big IMMUTABLE weight files are
# hard-linked, everything the consumer may write is a real copy. Without the hard links a
# rehearsal duplicated the whole engine tree (78 GB measured 2026-12-12).
#
# Why hard-linking the weights is safe (read from engine/crates/ot-engine-server/src/models/):
#   * a weight file is only ever created as `<name>.partial` and then `rename`d over its name
#     (pull.rs `fetch` -> `rename`, convert.rs `write_pinned` -> `rename`, export.rs
#     `convert` into `*.partial` then `remove_dir_all` + `rename`): a new inode every time, never a
#     write into the old one. A rename or unlink in the cache's own directory cannot reach the
#     inode `models/` still links to. (`order_metadata` in nemo.rs does overwrite in place, but on
#     the just-written `.partial`, never on a pinned weight.)
#   * the in-place writers are all small or JIT files: `licences/acceptances.jsonl` (O_APPEND,
#     acceptance.rs `append`), the `engine-provision.json` and `model-precision.json` markers
#     (tmp+rename, but copied anyway), `tune/` (speakrs tune file and `.tune.lock`, written by the
#     speakrs library) and `cuda-cache/` (the driver's JIT cache, CUDA_CACHE_PATH).
# Those names are MC_ENGINE_WRITABLE and are always REAL copies. Any other file below
# MC_LINK_MIN_BYTES is copied too, so a writable file this list does not know about cannot reach
# `models/`: only a >= 1 MiB file outside the list is linked, and nothing in the engine rewrites one.
#
# Only MC_LINK_SUBDIRS are linked whole. Every other tree is split like the engine's: a FROM
# release's own caches (torch, sentence-transformers, opensearch-ml, ...; mc_compose_cache_subdirs)
# are written by an older release this harness does not audit, so its small files are copies.
MC_LINK_SUBDIRS=(huggingface nltk_data)
MC_ENGINE_WRITABLE=(engine-provision.json model-precision.json licences tune cuda-cache)
MC_LINK_MIN_BYTES=1048576

mc_is_split_subdir() {
    local candidate="$1" sub
    for sub in "${MC_LINK_SUBDIRS[@]}"; do
        [[ "$candidate" == "$sub" ]] && return 1
    done
    return 0
}

# mc_compose_cache_subdirs COMPOSE_FILE... -> the model-cache trees those compose files bind-mount
#   (`${MODEL_CACHE_DIR:-./models}/<name>`), one per line, sorted. The FROM release's own files say
#   which caches its stack reads, so no list of them is kept here.
mc_compose_cache_subdirs() {
    { grep -ohE 'MODEL_CACHE_DIR:-[^}]*[}]/[A-Za-z0-9._-]+' "$@" 2>/dev/null || true; } |
        sed 's|.*}/||' | sort -u
}

# mc_require_same_fs SRC DST
#
# Hard links cannot cross filesystems, and rsync --link-dest then silently COPIES instead, which
# is how a 78 GB duplicate appears. Refuse, unless MC_ALLOW_CROSS_FS_COPY=1 asks for the copy.
# DST need not exist: its nearest existing ancestor is compared.
mc_require_same_fs() {
    local src="$1" dst="$2" anc="$2" a b
    while [[ ! -e "$anc" && "$anc" != "/" ]]; do
        anc="$(dirname "$anc")"
    done
    a="$(stat -c %d "$src" 2>/dev/null)" || return 0
    b="$(stat -c %d "$anc" 2>/dev/null)" || return 0
    [[ "$a" == "$b" ]] && return 0
    [[ "${MC_ALLOW_CROSS_FS_COPY:-}" == "1" ]] && return 0
    gr_die "model cache: $src and $dst are on different filesystems, so the weights cannot be hard-linked and would be copied in full. Put OT_TEST_RUNS_DIR (default <main checkout>/.test-runs) on the filesystem that holds models/, or set MC_ALLOW_CROSS_FS_COPY=1 to accept the copy."
}

# Seed an engine-shaped subdirectory: link the big immutable files, copy the rest.
mc_seed_split_subdir() {
    local src="$1" dst="$2" name
    local excl=()
    for name in "${MC_ENGINE_WRITABLE[@]}"; do
        excl+=("--exclude=/$name")
    done
    if command -v rsync >/dev/null 2>&1; then
        {
            rsync -a --copy-links "${excl[@]}" --min-size="$MC_LINK_MIN_BYTES" --link-dest="$src/" "$src/" "$dst/" &&
                rsync -a --copy-links "${excl[@]}" --max-size="$((MC_LINK_MIN_BYTES - 1))" "$src/" "$dst/"
        } 2>/dev/null || {
            gr_warn "could not link-seed $src; falling back to a full copy"
            cp -RL "$src/." "$dst/" 2>/dev/null || gr_warn "could not seed $src — it will download on first start"
            return 0
        }
    else
        cp -RL "$src/." "$dst/" 2>/dev/null || gr_warn "could not seed $src — it will download on first start"
        return 0
    fi
    for name in "${MC_ENGINE_WRITABLE[@]}"; do
        [[ -e "$src/$name" ]] || continue
        mc_publish_copy "$src/$name" "$dst" "$name" || gr_warn "could not copy $name into $dst"
    done
}

# mc_publish_copy SRC DST_DIR NAME
#
# A real copy of SRC published as DST_DIR/NAME by rename, so a reader that holds no lock (a stack
# mounting the cache, a verify) sees the old file or the new one, never a missing or half-written
# one. A file is replaced in one rename; a directory is swapped by two renames back to back.
mc_publish_copy() {
    local src="$1" dir="$2" name="$3" stage old
    stage="$(mktemp -d "$dir/.mc-publish.XXXXXX")" || return 1
    if ! cp -RL "$src" "$stage/$name" 2>/dev/null; then
        rm -rf "$stage"
        return 1
    fi
    if [[ -d "$stage/$name" && -d "$dir/$name" ]]; then
        old="$stage/old"
        mv -T "$dir/$name" "$old" && mv -T "$stage/$name" "$dir/$name" || {
            rm -rf "$stage"
            return 1
        }
    else
        [[ ! -d "$dir/$name" ]] || rm -rf "${dir:?}/$name"
        mv -fT "$stage/$name" "$dir/$name" || {
            rm -rf "$stage"
            return 1
        }
    fi
    rm -rf "$stage"
}

# mc_with_cache_lock [--shared] ROOT CMD [ARG...]
#
# Runs CMD holding ROOT's lock (ROOT.lock beside the tree, never inside it: a stack mounts ROOT).
# Every writer of the shared cache (the first seed, a top-up) holds it exclusively and a scenario
# seeding its own cache FROM it holds it shared, so two legs that start on the same scheduler tick
# never seed one tree together or read a half-seeded one (pre-flight R4, 2026-12-21). The wait is
# bounded by MC_CACHE_LOCK_WAIT_S (default 1800 s; a seed is hard links, about a minute).
# Never nest it for one ROOT in one process: a second open of the lock file is a second holder.
mc_with_cache_lock() {
    local mode=-x
    if [[ "${1:-}" == --shared ]]; then
        mode=-s
        shift
    fi
    local root="${1:?mc_with_cache_lock ROOT CMD}" fd rc=0 wait_s="${MC_CACHE_LOCK_WAIT_S:-1800}"
    shift
    command -v flock >/dev/null 2>&1 ||
        gr_die "model cache: flock (util-linux) is needed to share $root between rehearsal legs"
    mkdir -p "$(dirname "$root")"
    exec {fd}>>"$root.lock" || gr_die "model cache: cannot open $root.lock"
    if ! flock "$mode" -w "$wait_s" "$fd"; then
        exec {fd}>&-
        gr_die "model cache: another leg held $root.lock for ${wait_s}s (MC_CACHE_LOCK_WAIT_S)"
    fi
    "$@" || rc=$?
    exec {fd}>&-
    return "$rc"
}

# Seed one cache subdirectory from a source tree.
#
# Hard links (cheap, no disk cost) for ordinary trees; the engine tree is split (see
# MC_ENGINE_WRITABLE above). Falls back to a plain copy if rsync is unavailable or fails, because
# a slow correct seed beats a fast broken one.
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
    mc_require_same_fs "$src" "$dst"

    if mc_is_split_subdir "$sub"; then
        mc_seed_split_subdir "$src" "$dst"
    else
        if command -v rsync >/dev/null 2>&1; then
            rsync -a --link-dest="$src/" "$src/" "$dst/" 2>/dev/null ||
                cp -RL "$src/." "$dst/" 2>/dev/null ||
                gr_warn "could not seed $sub — it will download on first start"
        else
            cp -RL "$src/." "$dst/" 2>/dev/null ||
                gr_warn "could not seed $sub — it will download on first start"
        fi
    fi
    return 0
}

# mc_scoped_chown_script ROOT MODE
#
# The shell snippet (run as root in a busybox container) that makes the cache usable by the
# container account WITHOUT touching a shared inode: directories (always this cache's own) and
# files with a single link. A multiply-linked file is the same inode as one in `models/`, and a
# chown/chmod of it would change the live stack's file. MODE is a chmod mode (`755`, `u+w`).
mc_scoped_chown_script() {
    local root="${1:?root}" mode="${2:?mode}"
    printf 'find %s \( -type d -o -type f -links 1 \) -exec chown 1000:999 {} + -exec chmod %s {} +' \
        "$root" "$mode"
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
    printf '%s\n' "$(ot_main_checkout_root "${REPO_ROOT:-.}")/models"
}

# mc_cold_seed_usable DIR
#
# True when DIR (Scenario D's `cache`, OT_COLD_CACHE_SEED) holds a VERIFIED engine provisioning
# run: the `engine-provision.json` in the engine model directory, the marker `ot-engine models verify` writes, non-empty.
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
seed it (release.sh rehearse), or run ./scripts/ops/download-models.sh against $(mc_live_cache_dir)."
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

# mc_prepare_shared_cache SHARED_ROOT [SUBDIR...]
#
# test-upgrade.sh's persistent shared cache, which it mounts DIRECTLY as MODEL_CACHE_DIR for the
# stacks under test: HuggingFace 503s and rate limits repeatedly flaked runs that downloaded,
# and a cache outside any test root survives --cleanup.
#
# First use (no `.seeded-from-live` sentinel): seed it from the live cache — hardlinks for the
# big trees, and for engine's pinned weights; its writable files are REAL copies (MC_ENGINE_WRITABLE).
# Every later use: top it up (the sentinel means "seeded", not "seeded completely"; see
# mc_topup_from_live). SUBDIRs are the further trees the FROM release mounts
# (mc_compose_cache_subdirs): without them its own `start` created them empty and its workers and
# OpenSearch downloaded models from the internet mid-rehearsal (D-050 F10). Then require verified
# engine models: the TO stack serves nothing without them, and the upgrade would only find out
# after its transcription wait.
mc_prepare_shared_cache() {
    local shared="${1:?mc_prepare_shared_cache SHARED_ROOT}" live sub
    shift
    local -a subs=(huggingface nltk_data engine)
    for sub in "$@"; do
        [[ " ${subs[*]} " == *" $sub "* ]] || subs+=("$sub")
    done
    live="$(mc_live_cache_dir)"
    # Seed or top up, then verify, all under the cache's lock: a second leg waits, then finds the
    # sentinel and a complete tree.
    mc_with_cache_lock "$shared" mc_seed_or_topup_shared "$live" "$shared" "${subs[@]}"
}

# mc_seed_or_topup_shared LIVE SHARED SUBDIR... -- mc_prepare_shared_cache's body; hold the lock.
mc_seed_or_topup_shared() {
    local live="$1" shared="$2" sub
    shift 2
    for sub in "$@"; do
        mkdir -p "$shared/$sub"
    done
    if [[ ! -f "$shared/.seeded-from-live" ]]; then
        if [[ -d "$live/huggingface" ]]; then
            gr_log "seeding shared model cache from live cache $live (one-time)"
            mc_seed_cache "$live" "$shared" "$@"
            gr_ok "shared model cache seeded from live cache"
        else
            gr_warn "no live model cache at $live to seed the shared cache from"
        fi
        touch "$shared/.seeded-from-live" # seeded, or attempted: the top-up repairs it later
    else
        gr_ok "reusing persistent shared model cache at $shared"
        mc_topup_from_live "$live" "$shared" "$@"
    fi
    mc_require_engine_models "$shared"
}
