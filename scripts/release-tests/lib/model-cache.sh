#!/bin/bash
# model-cache.sh — seeding the release-test model cache.
#
# ⚠️ THE INVARIANT THIS FILE EXISTS FOR
#
# No file under a model cache's ``nltk_data`` may be multiply linked
# (``st_nlink > 1``).
#
# nltk 3.10 added ``pathsec`` hardening against CWE-59 (link following). It
# REFUSES to open any file under ``nltk_data`` whose link count is above one,
# on the reasoning that a hardlink can point at an inode outside the data
# root. ``requirements.txt`` pins ``nltk==3.10.4`` deliberately — the pin
# comment reads "pathsec hardening is required, not avoided" — so this is a
# property the application depends on, not an accident to work around.
#
# Both rehearsal scenarios used to seed their per-run cache with
# ``rsync -a --link-dest=<src> <src> <dst>``. Passing the SAME directory as
# both source and link-dest makes rsync hardlink every file rather than copy
# it — which is exactly the point (a ~5 GB cache costs no disk) and is
# perfectly safe for the HuggingFace, torch, sentence-transformers and
# pyannote trees. Applied to ``nltk_data`` it raises every file to
# ``st_nlink >= 2`` on the first run, and nltk then refuses to tokenize.
#
# The observed symptom was NOT an nltk error. It was every transcription in
# both scenarios ending in ``status=error``, with the real cause only in the
# ``media_file.last_error_message`` column of a database the harness tore down
# on its way out:
#
#     Security Violation [pathsec.open]: refusing multiply-linked file
#     '…/nltk_data/tokenizers/punkt_tab/english/collocations.tab'
#     (st_nlink=3); a hardlink can point at an outside-root inode (CWE-59)
#
# So: hardlink the big trees, COPY the pathsec-sensitive one, and assert the
# invariant at seed time so a regression fails here — loudly, in seconds —
# instead of ten minutes later as an opaque pipeline failure.
#
# Depends on guardrails.sh for gr_log/gr_ok/gr_warn/gr_die; source it first.

# Cache subdirectories whose consumer refuses multiply-linked files. Keep this
# a list rather than a single value: it is a property of the CONSUMER library,
# and a second hardened library would join nltk here rather than fork the code.
MC_PATHSEC_SUBDIRS=("nltk_data")

mc_is_pathsec_subdir() {
    local candidate="$1" sub
    for sub in "${MC_PATHSEC_SUBDIRS[@]}"; do
        [[ "$candidate" == "$sub" ]] && return 0
    done
    return 1
}

# Cache subdirectories that must be a REAL COPY for a DIFFERENT reason than
# MC_PATHSEC_SUBDIRS above: not because the consumer refuses a hardlink, but
# because the consumer is ALLOWED to rewrite the files in place, and a
# hardlink would let that rewrite reach back through the shared cache to a
# live source it must never touch.
#
# diar-native (issue #670): backend/app/transcription/native_provision.py
# runs `diar-server provision-models` from the FastAPI lifespan on every
# backend boot. It is idempotent — it short-circuits on a VALID
# diar-provision.json marker and only re-exports when the marker is judged
# stale — but "valid" is judged by whichever diar-server BINARY is running,
# and test-upgrade.sh deliberately runs an OLDER release's binary against
# these exact files (its FROM stage, phase 03/04). If that older binary's
# own exporter_version/model_set expectations disagree with the marker on
# disk, it re-exports, OVERWRITING the named .onnx/.npy files IN PLACE.
# Unlike HuggingFace's content-addressed blob store (a changed model gets a
# NEW blob under a new hash, so an old hardlinked blob is never touched),
# diar-native's files are the same path every time — a rewrite is a rewrite
# of whatever the path is linked to.
#
# This is not hypothetical for THIS harness specifically:
# test-upgrade.sh's shared cache (lib.model-cache.sh callers, phase 03) is
# mounted directly as MODEL_CACHE_DIR for the stacks under test — there is
# no per-run copy, unlike test-fresh-install.sh — and that shared cache is
# itself seeded by HARDLINK from this host's own live, currently-in-use
# model cache. A hardlinked diar-native subtree means a re-export during a
# rehearsal corrupts the live host's diarizer weights.
#
# Checked before assuming this belongs here, the same way nltk's inclusion
# was checked: unlike nltk, nothing in diar-server / native_provision.py /
# the `ort` crate refuses to open a multiply-linked file (no st_nlink /
# CWE-59-style guard found anywhere in the export or serving path) — so this
# is NOT a pathsec-shaped crash, it is a silent-corruption risk, and a real
# copy is the same fix for a different reason. Deliberately NOT merged into
# MC_PATHSEC_SUBDIRS: that list's own name, and every message
# mc_assert_no_hardlinks/mc_break_hardlinks print, specifically claim "nltk
# pathsec refuses" — folding a corruption concern in there would make those
# messages lie about a directory that never refuses anything.
#
# engine (v0.8.0): `ot-engine` writes under `${MODEL_CACHE_DIR}/engine` in place (the
# `models verify` marker engine-provision.json, the speakrs tune file, the CUDA kernel cache),
# so it has the same rewrite-reaches-the-source hazard and gets a real copy too.
MC_NO_HARDLINK_SUBDIRS=("diar-native" "engine")

mc_is_no_hardlink_subdir() {
    local candidate="$1" sub
    for sub in "${MC_NO_HARDLINK_SUBDIRS[@]}"; do
        [[ "$candidate" == "$sub" ]] && return 0
    done
    return 1
}

# Break every hardlink under a directory by replacing each multiply-linked
# file with an independent copy of itself. Idempotent, and a no-op when the
# tree is already clean.
mc_break_hardlinks() {
    local dir="$1"
    [[ -d "$dir" ]] || return 0

    local broken=0 failed=0 f tmp
    while IFS= read -r -d '' f; do
        tmp="${f}.mc-unlink.$$"
        if cp -p "$f" "$tmp" 2>/dev/null && mv -f "$tmp" "$f" 2>/dev/null; then
            broken=$(( broken + 1 ))
        else
            rm -f "$tmp" 2>/dev/null || true
            failed=$(( failed + 1 ))
        fi
    done < <(find "$dir" -type f -links +1 -print0 2>/dev/null)

    if (( failed > 0 )); then
        gr_warn "could not break $failed hardlink(s) under $dir"
    fi
    if (( broken > 0 )); then
        gr_ok "broke $broken hardlink(s) under $dir (this cache subdir must not be multiply-linked)"
    fi
    return 0
}

# Hard-fail if any file under a directory is still multiply linked. This is
# the gate: it converts a silent, ten-minutes-later transcription failure into
# an immediate one that names the cause.
mc_assert_no_hardlinks() {
    local dir="$1"
    local context="${2:-model cache}"
    [[ -d "$dir" ]] || return 0

    # ⚠️ NO `find ... | head -5` HERE, AND NO PIPE INTO AN EARLY-EXITING CONSUMER AT ALL.
    #
    # This was `offenders=$(find "$dir" -type f -links +1 2>/dev/null | head -5)`. Callers
    # source this lib after guardrails.sh, which sets `set -euo pipefail` (guardrails.sh:19).
    # `head -5` closes the pipe after the fifth path, `find` dies of SIGPIPE, pipefail makes
    # **141** the status of the command substitution, and `set -e` aborts the script on the
    # ASSIGNMENT — before the `gr_die` two lines below ever runs.
    #
    # So the guard produced a bare, unexplained `exit 141` with NO output whatsoever, in
    # exactly the case it exists to report: MEASURED with a nested tree shaped like real
    # nltk_data, 40/40 runs at the incident's own **130** poisoned files aborted silently
    # (0/40 at 6 and at 30 — the flat 6-file case never reproduced it, which is why the shape
    # survived review). The nltk-pathsec incident this whole file was written for had 130.
    #
    # `find -print0` into a `while read` (the same idiom mc_break_hardlinks above already
    # uses) has no early-exiting consumer, so nothing can SIGPIPE: the reader drains the
    # producer to EOF. The display trim then happens in-shell on the captured array, via
    # `${offenders[@]:0:5}` — deliberately not `printf ... | head -5`, which would reintroduce
    # the identical hazard (printf is a builtin, but a builtin producer still exits 141 once
    # its output exceeds the pipe buffer and the reader has gone).
    local -a offenders=()
    local f
    while IFS= read -r -d '' f; do
        offenders+=("$f")
    done < <(find "$dir" -type f -links +1 -print0 2>/dev/null)

    if (( ${#offenders[@]} > 0 )); then
        local count=${#offenders[@]}
        # Full list captured above; only the DISPLAY is trimmed. `count` is the real total.
        local shown
        shown=$(printf '%s\n' "${offenders[@]:0:5}")
        gr_die "$context: $count file(s) under $dir are multiply linked (st_nlink>1)." \
               $'\n'"       nltk >=3.10 pathsec refuses these (CWE-59) and EVERY transcription" \
               $'\n'"       will fail with 'Security Violation [pathsec.open]'." \
               $'\n'"       First offenders:"$'\n'"$shown"
    fi
    gr_ok "$context: no multiply-linked files under $(basename "$dir") (nltk pathsec safe)"
}

# Seed one cache subdirectory from a source tree.
#
# Hardlinks (cheap, no disk cost) for ordinary trees; a real copy for the
# pathsec-sensitive ones (MC_PATHSEC_SUBDIRS) and the ones whose consumer can
# rewrite files in place (MC_NO_HARDLINK_SUBDIRS). Falls back to a plain copy
# if rsync is unavailable or fails, because a slow correct seed beats a fast
# broken one.
mc_seed_subdir() {
    local src_root="$1" dst_root="$2" sub="$3"
    local src="$src_root/$sub" dst="$dst_root/$sub"

    # ⚠️ A MISSING SOURCE IS ANNOUNCED, NOT SWALLOWED.
    #
    # This was a bare `[[ -d "$src" ]] || return 0`, and that silence is how the shared
    # rehearsal cache went four weeks with NO `diar-native` subdirectory while every caller
    # asked for one and every caller reported "model cache seeded". The visible consequence
    # was a full ONNX export at first backend boot in Scenarios A and C — several minutes,
    # over the network, on a path the harness believes it pre-seeded specifically so it would
    # not depend on HuggingFace mid-rehearsal.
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

    if mc_is_pathsec_subdir "$sub" || mc_is_no_hardlink_subdir "$sub"; then
        # Real copy — see the header (nltk pathsec refusal, or a consumer
        # that can rewrite in place, e.g. diar-native). --no-links so a
        # symlink in the source cannot smuggle a link into the copy either.
        if command -v rsync >/dev/null 2>&1; then
            rsync -a --copy-links "$src/" "$dst/" 2>/dev/null || \
                cp -rL "$src/." "$dst/" 2>/dev/null || \
                gr_warn "could not seed $sub — it will download on first start"
        else
            cp -rL "$src/." "$dst/" 2>/dev/null || \
                gr_warn "could not seed $sub — it will download on first start"
        fi
        # The SOURCE tree may itself already be poisoned by an older run that
        # hardlinked it; a faithful copy of a linked tree can inherit the
        # links, so normalise the destination unconditionally.
        mc_break_hardlinks "$dst"
    else
        if command -v rsync >/dev/null 2>&1; then
            rsync -a --link-dest="$src/" "$src/" "$dst/" 2>/dev/null || \
                cp -rL "$src/." "$dst/" 2>/dev/null || \
                gr_warn "could not seed $sub — it will download on first start"
        else
            cp -rL "$src/." "$dst/" 2>/dev/null || \
                gr_warn "could not seed $sub — it will download on first start"
        fi
    fi
    return 0
}

# Seed a whole cache: every subdirectory present in the source, then assert
# the pathsec invariant on the result.
mc_seed_cache() {
    local src_root="$1" dst_root="$2"
    shift 2
    local subs=("$@")

    if [[ ${#subs[@]} -eq 0 ]]; then
        subs=(huggingface torch nltk_data sentence-transformers pyannote diar-native engine)
    fi

    local sub
    for sub in "${subs[@]}"; do
        mc_seed_subdir "$src_root" "$dst_root" "$sub"
    done

    for sub in "${MC_PATHSEC_SUBDIRS[@]}"; do
        mc_assert_no_hardlinks "$dst_root/$sub" "seeded model cache"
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
    (( ${#subs[@]} )) || subs=(huggingface torch nltk_data sentence-transformers pyannote diar-native engine)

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

    if (( ${#topped[@]} )); then
        gr_ok "topped up the shared model cache: ${topped[*]}"
        for sub in "${MC_PATHSEC_SUBDIRS[@]}"; do
            mc_assert_no_hardlinks "$shared_root/$sub" "topped-up model cache"
        done
    fi
    return 0
}
