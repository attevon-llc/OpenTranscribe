#!/bin/bash
# Version resolution for the release harness and the release orchestrator.
#
# Two rules this file exists to enforce:
#
# 1. vX.Y.Z is canonical. Docker Hub tags are v-prefixed (docker-build-push.sh
#    force-prepends the v), so every version that crosses a boundary carries it.
#    The two scenarios used to disagree — test-fresh-install.sh defaulted to
#    "v0.4.0" and test-upgrade-from-v033.sh to "0.4.0" — so the upgrade
#    scenario's default never matched a real local build.
#
# 2. The previous release is DISCOVERED, never read from a checked-in file.
#    GitLab's Gitaly deleted its backwards-compatibility CI job precisely
#    because it read the prior version from a VERSION file that went stale and
#    silently tested the wrong release. Our own expected-schemas.tsv rotted the
#    same way (it never got a v0.4.1 row, and nothing read it). Git tags say
#    what was released; Docker Hub says what is actually installable. We
#    require both.
#
# Sourcing contract: requires REPO_ROOT. Optional TEST_ROOT enables caching of
# Docker Hub lookups. Uses gr_* loggers when guardrails.sh is already sourced,
# otherwise falls back to plain echo so this file is usable standalone.

set -euo pipefail

: "${REPO_ROOT:?versions.sh requires REPO_ROOT}"
: "${DOCKERHUB_USERNAME:=davidamacey}"

# Standalone-safe logging (guardrails.sh defines these when present).
if ! declare -F gr_log >/dev/null 2>&1; then
    gr_log() { echo "[versions] $*"; }
    gr_ok() { echo "[versions] ✓ $*"; }
    gr_warn() { echo "[versions] ⚠ $*" >&2; }
    gr_die() {
        echo "[versions] ✗ FATAL: $*" >&2; exit 1
    }
fi

# ---------------------------------------------------------------- normalisation

# vX.Y.Z for a release number given with or without its v. Any other tag (`latest`, a local
# `otfresh-<name>` build) is returned as written: prefixing it named an image that does not exist.
ver_normalize() {
    [[ -n "${1#v}" ]] || return 1
    case "$1" in
        [0-9]*) echo "v$1" ;;
        *) echo "$1" ;;
    esac
}

# X.Y.Z (no prefix) — for pyproject.toml / package.json comparisons.
ver_semver() {
    echo "${1#v}"
}

ver_is_valid() {
    [[ "${1#v}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
}

# Strict less-than on semver. Uses sort -V so v0.10.0 > v0.9.0 (a plain string
# compare gets this backwards, and we will reach 0.10 before long).
ver_lt() {
    local a="${1#v}" b="${2#v}"
    [[ "$a" != "$b" ]] && [[ "$(printf '%s\n%s\n' "$a" "$b" | sort -V | head -1)" == "$a" ]]
}

# ------------------------------------------------------------------- the target

# The release under test. This can only come from the VERSION file: when the
# release tests run, the new git tag does not exist yet and the new images are
# not on Docker Hub.
ver_to_version() {
    if [[ -n "${TO_VERSION:-}" ]]; then
        ver_normalize "$TO_VERSION"
        return
    fi
    local raw
    raw="$(tr -d '[:space:]' <"$REPO_ROOT/VERSION")"
    [[ -n "$raw" ]] || gr_die "VERSION file is empty"
    ver_is_valid "$raw" || gr_die "VERSION file holds '$raw', expected vX.Y.Z"
    ver_normalize "$raw"
}

# ------------------------------------------------------------------ docker hub

# Where the Docker Hub tag memo lives.
#
# ⚠️ It used to be `${TEST_ROOT:-${TMPDIR:-/tmp}}/.hub-tags`, which is wrong in BOTH directions.
# `TEST_ROOT` is a per-run timestamped directory, so a rehearsal re-probed every tag from
# scratch and burned the anonymous 100-pulls-per-6h budget the memo exists to protect. And with
# `TEST_ROOT` unset — `release.sh status`, `90-promote.sh` — it fell back to a bare `/tmp` file
# that NEVER expired, so a cached "no" for a tag published five minutes later stayed "no"
# forever. A stable directory plus a TTL fixes both; neither alone does.
_ver_hub_cache() {
    echo "${OT_HUB_CACHE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe}/hub-tags"
}

#: How long a memoized answer is trusted. A "no" that outlives the publish it was recorded
#: before is the failure mode; 6 h matches the anonymous pull window the memo protects.
OT_HUB_CACHE_TTL_S="${OT_HUB_CACHE_TTL_S:-21600}"

# ver_hub_has <repo-suffix> <tag> — is davidamacey/opentranscribe-<suffix>:<tag>
# published? Memoized: `docker manifest inspect` counts against the anonymous
# 100-pulls-per-6h limit, and previous-version detection probes several tags.
#
# Entries are `<image> <yes|no> <epoch>`; an entry older than OT_HUB_CACHE_TTL_S is ignored and
# re-probed. Appends rather than rewrites (concurrent rehearsals), so the newest matching line
# wins — which is also how a re-probe supersedes an expired one.
ver_hub_has() {
    ver_image_published "${DOCKERHUB_USERNAME}/opentranscribe-${1}:${2}"
}

# ver_image_published <image-ref> — the memoized registry probe behind ver_hub_has, for any
# image reference (a third-party one, a digest-pinned one), same memo file and TTL.
ver_image_published() {
    local image="$1"
    local cache key now
    cache="$(_ver_hub_cache)"
    key="${image}"
    now="$(date +%s)"

    if [[ -f "$cache" ]]; then
        local line cached stamp
        line="$(grep -F "$key " "$cache" 2>/dev/null | tail -1)" || true
        cached="$(awk '{print $2}' <<<"$line")"
        stamp="$(awk '{print $3}' <<<"$line")"
        # A pre-TTL entry has no third field. Treat it as expired rather than as fresh: those
        # are exactly the never-expiring /tmp entries this change exists to retire.
        if [[ -n "$cached" && -n "$stamp" ]] && ((now - stamp < OT_HUB_CACHE_TTL_S)); then
            [[ "$cached" == "yes" ]]
            return
        fi
    fi

    local result="no"
    if docker manifest inspect "$image" >/dev/null 2>&1; then
        result="yes"
    fi
    mkdir -p "$(dirname "$cache")" 2>/dev/null || true
    printf '%s %s %s\n' "$key" "$result" "$now" >>"$cache" 2>/dev/null || true
    [[ "$result" == "yes" ]]
}

# Both the images a deployment actually needs must exist, not just one.
ver_hub_has_release() {
    local tag="$1"
    ver_hub_has backend "$tag" && ver_hub_has frontend "$tag"
}

# ver_release_dependency_images <tag> — the third-party images <tag>'s own docker-compose.yml
# pins (postgres, redis, the object store, opensearch), one per line, read from the tag with
# `git show`. A `${VAR:-default}` resolves to its default; an image still holding a `$` after
# that cannot be named and is left out. Returns 1 when the tag's compose file cannot be read.
ver_release_dependency_images() {
    local compose line image seen=" "
    compose="$(git -C "$REPO_ROOT" show "${1}:docker-compose.yml" 2>/dev/null)" || return 1
    while IFS= read -r line; do
        [[ "$line" =~ ^[[:space:]]*image:[[:space:]]*[\"\']?([^\"\'[:space:]]+) ]] || continue
        image="${BASH_REMATCH[1]}"
        while [[ "$image" =~ \$\{[A-Za-z_][A-Za-z0-9_]*:-([^{}]*)\} ]]; do
            image="${image/"${BASH_REMATCH[0]}"/"${BASH_REMATCH[1]}"}"
        done
        [[ "$image" == *'$'* || "$image" == *opentranscribe-* || "$seen" == *" $image "* ]] && continue
        seen+="$image "
        printf '%s\n' "$image"
    done <<<"$compose"
}

# ver_release_installable <tag> — can a rehearsal install <tag> from published images today?
# Our backend and frontend (ver_hub_has_release) AND every third-party image its compose pins.
#
# Rehearsal run 2 (2026-12-10): the v0.5.1 hop was derived because its backend and frontend are
# on Docker Hub, then died in `opentranscribe.sh start` on
# `quay.io/minio/minio:RELEASE.2025-09-07T16-13-09Z` — "unauthorized", and `docker manifest
# inspect` says "no such manifest". MinIO withdrew its community images (quay.io and Docker Hub
# alike), so every release before v0.6.0, which moved to pgsty/silo, is permanently uninstallable
# from published images. Not transient: retrying the pull cannot fix it. Such a source is skipped
# by name, so the derivation's shortfall is visible in the log, not a failed hop.
ver_release_installable() {
    local tag="$1" images image
    ver_hub_has_release "$tag" || {
        gr_warn "skipping $tag: tagged in git but not published to Docker Hub"; return 1
    }
    if ! images="$(ver_release_dependency_images "$tag")"; then
        gr_warn "skipping $tag: cannot read its docker-compose.yml to check the images it pins"
        return 1
    fi
    while IFS= read -r image; do
        [[ -n "$image" ]] || continue
        if ! ver_image_published "$image"; then
            gr_warn "skipping $tag: it pins $image, which its registry no longer serves (not installable)"
            return 1
        fi
    done <<<"$images"
    return 0
}

# ---------------------------------------------------------------- the previous

# Candidate release tags, newest first, excluding pre-releases.
ver_release_tags() {
    git -C "$REPO_ROOT" tag --list 'v[0-9]*.[0-9]*.[0-9]*' --sort=-v:refname |
        grep -Ev -- '-(rc|beta|alpha|dev)' || true
}

# The release we upgrade FROM. Git tags are the candidate list; Docker Hub is the
# filter. A tag can exist in git while its images were never pushed — that tag is
# not something a real user could be running, so it is not a valid upgrade source.
#
# Honours FROM_VERSION as an explicit override (still Hub-verified).
# Prints nothing and returns 1 when there is no valid previous release, which is
# the legitimate first-release case; callers decide whether that is fatal
# (REQUIRE_PREVIOUS=1) or a skip.
ver_previous_version() {
    local to
    to="$(ver_to_version)"

    if [[ -n "${FROM_VERSION:-}" ]]; then
        local pinned
        pinned="$(ver_normalize "$FROM_VERSION")"
        if ! ver_release_installable "$pinned"; then
            gr_die "FROM_VERSION=$pinned is not installable from published images (see the line above)"
        fi
        echo "$pinned"
        return 0
    fi

    local tag
    while read -r tag; do
        [[ -n "$tag" ]] || continue
        ver_is_valid "$tag" || continue
        # Strictly older than the target, semver-wise.
        ver_lt "$tag" "$to" || continue
        if ver_release_installable "$tag"; then
            echo "$tag"
            return 0
        fi
    done < <(ver_release_tags)

    return 1
}

# ------------------------------------------------------- multi-source upgrades

# Internal: the highest valid, non-prerelease git tag strictly below TO, git-only (no
# Docker Hub check). This is the SAME derivation scripts/release/patch-lib.sh's
# patch_base_tag makes -- needed here too (to detect the "TO is a patch" collapse case
# below) without sourcing patch-lib.sh, which itself sources this file; the dependency
# only goes one way.
_ver_highest_tag_below() {
    local to="$1" tag
    while read -r tag; do
        [[ -n "$tag" ]] || continue
        ver_is_valid "$tag" || continue
        if ver_lt "$tag" "$to"; then
            echo "$tag"
            return 0
        fi
    done < <(ver_release_tags)
    return 1
}

# Internal: the major.minor series a tag belongs to, v-prefixed. v0.10.3 -> v0.10.
# String equality on this value is safe even though sort -V orders v0.10.0 > v0.9.0 --
# that hazard is about ORDERING tags, not about comparing two series names for
# equality, which is what every caller of this helper does.
_ver_series() {
    local v="${1#v}"
    echo "v${v%.*}"
}

# ver_upgrade_sources -> the derived set of upgrade-FROM sources, one per line: the
# newest Hub-published release of each of the last OT_UPGRADE_SOURCE_MINORS (default 2)
# minor series strictly below TO. For v0.5.0 that is {v0.4.1, v0.3.3}.
#
# Why per-minor-series, over the alternatives:
#   - "previous + oldest published" -> {v0.4.1, v0.1.0}, unbounded as history grows.
#   - "previous + previous-minor's .0" -> {v0.4.1, v0.4.0}, whose alembic chains are
#     IDENTICAL (both 45 revisions) -- two hops buying one hop's coverage.
# The per-minor-series rule is bounded, derived, stable as versions advance, selects
# for CHAIN DIVERSITY, and is the only one of the three that reaches the v0.3.3
# bootstrap case (issue #783 premise P8: v0.3.3 shipped only 2 Alembic revisions and
# bootstrapped its schema from database/init_db.sql -- a shape no other rule visits).
#
# A patch TO collapses to ONE hop: a patch adds no Alembic revisions, so a second hop
# would re-measure the identical migration chain at full price for zero additional
# coverage, and would balloon a same-day hotfix's rehearsal duration for nothing.
#
# FROM_VERSIONS (plural, space-separated) OVERRIDES this derivation entirely -- it is
# an override, not the thing that enables multi-hop. Set it and this function echoes
# exactly those entries, normalized, with NO Hub/git validation here: each is validated
# where it is actually USED, by ver_previous_version's existing FROM_VERSION override
# branch (one hop at a time, in the child that runs it), which already gr_dies on an
# unpublished pin. Per-hop validation beats validating the whole list up front, and is
# simpler than doing both.
#
# FROM_VERSION (singular) is resolved by the CALLER before this ever runs and is not
# consulted here.
#
# Prints nothing and returns 0 when there is no published release below TO -- exactly
# ver_previous_version's contract, so callers make the identical skip-vs-fail decision
# (REQUIRE_PREVIOUS=1) either way.
ver_upgrade_sources() {
    local to
    to="$(ver_to_version)"

    if [[ -n "${FROM_VERSIONS:-}" ]]; then
        local v
        for v in $FROM_VERSIONS; do
            ver_normalize "$v"
        done
        return 0
    fi

    # Patch collapse: if the highest tag below TO shares TO's minor series, TO is a
    # patch relative to it, and the multi-source derivation degenerates to the single
    # previous release ver_previous_version already computes (Hub-verified there).
    local highest_below
    if highest_below="$(_ver_highest_tag_below "$to")"; then
        if [[ "$(_ver_series "$to")" == "$(_ver_series "$highest_below")" ]]; then
            local prev
            if prev="$(ver_previous_version)"; then
                echo "$prev"
            fi
            return 0
        fi
    fi

    local minors="${OT_UPGRADE_SOURCE_MINORS:-2}"
    local -a seen_series=()
    local -a result=()
    local -a unavailable=()
    local tag series already s

    while read -r tag; do
        [[ -n "$tag" ]] || continue
        ver_is_valid "$tag" || continue
        ver_lt "$tag" "$to" || continue

        series="$(_ver_series "$tag")"
        already=0
        for s in "${seen_series[@]:-}"; do
            [[ "$s" == "$series" ]] && {
                already=1; break
            }
        done
        ((already == 1)) && continue

        # Dedupe the series BEFORE the Hub probe: once a series has answered (found
        # published), an older tag in the SAME series costs nothing. An UNPUBLISHED
        # newest-in-series does NOT mark the series done, so the next-older tag in it
        # gets probed too -- that is the fallback-within-the-series case.
        if ver_release_installable "$tag"; then
            result+=("$tag")
            seen_series+=("$series")
            ((${#result[@]} >= minors)) && break
        else
            [[ " ${unavailable[*]:-} " == *" $series "* ]] || unavailable+=("$series")
        fi
    done < <(ver_release_tags)

    # A minor series with NO installable release (v0.5.x and older: MinIO withdrew the images they
    # pin) used to leave the derivation one hop short, silently. Fill the gap with the next-older
    # installable release that is not already a hop and whose Alembic head differs from every hop
    # taken so far: a second hop over an IDENTICAL chain is two hops' price for one hop's coverage
    # (the {v0.4.1, v0.4.0} alternative rejected above). Its line carries a tab-separated note,
    # which test-upgrade.sh records in the roll-up REPORT.md and hops.tsv.
    local missing=()
    for s in ${unavailable[@]+"${unavailable[@]}"}; do
        [[ " ${seen_series[*]:-} " == *" $s "* ]] || missing+=("$s")
    done
    if ((${#result[@]} > 0 && ${#result[@]} < minors)); then
        local -a heads=() notes=()
        local chosen head h dup
        for chosen in "${result[@]}"; do
            heads+=("$(ver_tag_alembic_head "$chosen")")
            notes+=("")
        done
        while read -r tag && ((${#result[@]} < minors)); do
            ver_is_valid "$tag" && ver_lt "$tag" "$to" || continue
            [[ " ${result[*]} " == *" $tag "* ]] && continue
            ver_release_installable "$tag" || continue
            head="$(ver_tag_alembic_head "$tag")"
            [[ -n "$head" ]] || continue # an unreadable chain proves no difference
            dup=0
            for h in "${heads[@]}"; do [[ "$h" == "$head" ]] && dup=1; done
            ((dup == 0)) || continue
            result+=("$tag")
            heads+=("$head")
            notes+=("substituted: no installable release in ${missing[*]:-a series below} (schema head ${head} differs from every other hop)")
            gr_warn "upgrade source $tag ${notes[-1]}"
        done < <(ver_release_tags)
        local i
        for i in "${!result[@]}"; do
            printf '%s%s\n' "${result[$i]}" "${notes[$i]:+$'\t'${notes[$i]}}"
        done
        return 0
    fi

    if ((${#result[@]} > 0)); then
        printf '%s\n' "${result[@]}"
    fi
    return 0
}

# ver_load_upgrade_plan — ver_upgrade_source_plan into the caller's parallel globals
# UPGRADE_SOURCES (the hops, in order) and UPGRADE_SOURCE_NOTES (each hop's substitution note, ""
# for a regular hop). Returns the plan's status.
ver_load_upgrade_plan() {
    local plan src note
    plan="$(ver_upgrade_source_plan)" || return $?
    UPGRADE_SOURCES=()
    UPGRADE_SOURCE_NOTES=()
    while IFS=$'\t' read -r src note; do
        [[ -n "$src" ]] || continue
        UPGRADE_SOURCES+=("$src")
        UPGRADE_SOURCE_NOTES+=("${note:-}")
    done <<<"$plan"
}

# ver_tag_alembic_head <tag> — the Alembic head <tag> shipped, read from the tag's own
# backend/alembic with `git archive` (no checkout). Empty when the tag's chain cannot be read.
ver_tag_alembic_head() {
    local dir head=""
    dir="$(mktemp -d "${TMPDIR:-/tmp}/ot-reltest-alembic.XXXXXX")" || return 0
    if git -C "$REPO_ROOT" archive "$1" backend/alembic 2>/dev/null | tar -x -C "$dir" 2>/dev/null; then
        head="$(ver_alembic_head "$dir/backend" 2>/dev/null)" || head=""
    fi
    rm -rf -- "$dir"
    printf '%s' "$head"
}

# ver_upgrade_source_plan — ver_upgrade_sources, failing (exit 3, "not measured") when the
# derivation came back SHORT of OT_UPGRADE_SOURCE_MINORS hops even after substitution. A
# rehearsal that silently runs one hop is the gap the second hop exists to close; one hop is
# legitimate only for a patch TO (it collapses on purpose), a FROM_VERSIONS override, an explicit
# OT_UPGRADE_SOURCE_MINORS=1, or a first release (nothing published below TO at all).
ver_upgrade_source_plan() {
    local plan count minors="${OT_UPGRADE_SOURCE_MINORS:-2}" to highest
    plan="$(ver_upgrade_sources)"
    printf '%s\n' "$plan"
    [[ -z "${FROM_VERSIONS:-}" && -n "$plan" ]] || return 0
    to="$(ver_to_version)"
    if highest="$(_ver_highest_tag_below "$to")" && [[ "$(_ver_series "$to")" == "$(_ver_series "$highest")" ]]; then
        return 0
    fi
    count="$(grep -c . <<<"$plan")"
    ((count >= minors)) && return 0
    gr_warn "only ${count} of ${minors} upgrade source(s) are installable with distinct schema heads below ${to}: ${plan//$'\n'/, }"
    gr_warn "refusing to rehearse fewer hops than OT_UPGRADE_SOURCE_MINORS (pin FROM_VERSIONS, or OT_UPGRADE_SOURCE_MINORS=1 for iteration only)"
    return 3
}

# Advisory cross-check: a tag that exists locally but was never pushed as a
# GitHub Release is a strong hint someone tagged and did not finish. Warning
# only, and only when gh is available — gh must never be a hard dependency.
ver_warn_if_unreleased() {
    local tag="$1"
    command -v gh >/dev/null 2>&1 || return 0
    local found
    found="$(gh release list --limit 50 --json tagName --jq '.[].tagName' 2>/dev/null || true)"
    [[ -n "$found" ]] || return 0
    if ! grep -qx -- "$tag" <<<"$found"; then
        gr_warn "$tag has Docker Hub images but no GitHub Release — was a release abandoned?"
    fi
}

# ---------------------------------------------------------------------- alembic

# The single head of a migration chain, derived from the down_revision graph.
# Accepts any backend dir, including one inside a worktree checked out at an old
# release tag — which is how we learn what head the FROM release shipped with,
# without maintaining a table of it.
# shellcheck disable=SC2120  # optional arg; callers outside this file pass a worktree
ver_alembic_head() {
    local backend_dir="${1:-$REPO_ROOT/backend}"
    python3 "$(dirname "${BASH_SOURCE[0]}")/alembic-head.py" "$backend_dir"
}

# ver_alembic_has_revision BACKEND_DIR REV -- 0 when REV is already in that tree's migration chain
# (used on the FROM worktree to learn whether the FROM release shipped a migration), 1 when not,
# 2 when the chain cannot be read.
ver_alembic_has_revision() {
    python3 "$(dirname "${BASH_SOURCE[0]}")/alembic-head.py" "$1" --has-revision "$2"
}

# ---------------------------------------------------------------- capabilities

# ver_tree_has_version_endpoint TREE -- 0 when the checkout at TREE ships the /api/version
# endpoint module, 1 when not. A FROM tree has it at the flat path (v0.5.0 up to the backend
# move) or in the system domain folder (after it); both are accepted, or B-5 of
# test-upgrade.sh would skip silently for every release of the other layout.
ver_tree_has_version_endpoint() {
    local tree="$1"
    [[ -f "$tree/backend/app/api/endpoints/version.py" ]] && return 0 # move-map: keep
    [[ -f "$tree/backend/app/api/endpoints/system/version.py" ]]
}

# ------------------------------------------------------------------- reporting

ver_summary() {
    local to from head
    to="$(ver_to_version)"
    head="$(ver_alembic_head 2>/dev/null || echo '<unresolved>')"
    if from="$(ver_previous_version)"; then
        :
    else
        from="<none published>"
    fi
    echo "  target version (VERSION):  $to"
    echo "  previous published:        $from"
    echo "  alembic head (derived):    $head"
}
