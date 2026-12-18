#!/bin/bash
# Publish the GitHub Release. THE LAST STAGE, deliberately.
#
# The installer resolves "latest" from the GitHub Release, so this is the switch
# that points new users at the version. Publishing it before the images are up
# and promoted would hand people a version whose images do not exist — which is
# also why release-validate.yml does NOT create the release.
#
# Refuses until CI is green for the tag's SHA.
#
# Exit: 0 released · 1 refused or failed

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT" || exit 2

VERSION="${1:-${RELEASE_VERSION:-}}"
JSON_OUT="${JSON_OUT:-false}"
# No USER_NS here any more: the repo namespace comes from security-scan.sh list-repos, which
# reads DOCKERHUB_USERNAME itself, so the two cannot resolve to different namespaces.
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'
: "${VERSION:?95-finish.sh needs a version}"

# Severities from release-criteria.yaml; outcomes from here. Bidirectional — see
# criteria-lib.sh. Exported because the consumer lives across a file boundary.
export STAGE_ID=finish
# shellcheck source=scripts/release/criteria-lib.sh
source "$SCRIPT_DIR/criteria-lib.sh"

# This stage publishes the GitHub Release, so every gate below stays a hard early exit rather
# than accumulating: continuing past a failed check to collect a fuller criteria[] would mean
# running closer to the irreversible step. `fail_out` emits what was recorded SO FAR and exits
# the ORIGINAL code. It deliberately does not call criteria_assert_all_checked — on an early
# exit the later criteria really are unchecked, and the library exits 2 for that, which would
# turn a gate failure (1) into a pipeline-misuse code.
fail_out() {
    local rc="$1"; shift
    if [[ "$JSON_OUT" == "true" ]]; then
        printf '{"stage":"finish","version":"%s","status":"fail","criteria":[%s],"next":[%s]}\n' \
            "$VERSION" "$(criteria_json)" "${1:-\"read the finding above\"}"
    fi
    exit "$rc"
}

if ! command -v gh >/dev/null 2>&1; then
    record gh-cli-available fail "gh is not installed" "https://cli.github.com/"
    echo -e "${RED}gh CLI required${NC}" >&2
    fail_out 1 '"install the gh CLI"'
fi
record gh-cli-available pass

if ! git rev-parse "$VERSION" >/dev/null 2>&1; then
    record tag-exists fail "$VERSION is not tagged in this repo" \
        "./scripts/release/release.sh tag $VERSION --yes"
    echo -e "${RED}$VERSION is not tagged${NC}" >&2
    fail_out 1 "\"./scripts/release/release.sh tag $VERSION --yes\""
fi
record tag-exists pass

# The images MUST exist before the release names the version.
#
# Derived from security-scan.sh's component table, never listed here — this loop used to read
# `for repo in backend frontend`, so a release could be published --latest with the lite and
# docs images entirely absent from Docker Hub. See scripts/release/published-repos.sh.
# shellcheck source=scripts/release/published-repos.sh
source "$SCRIPT_DIR/published-repos.sh"

# Capture into a variable FIRST, and propagate the exit. Feeding the function straight into
# the loop as `done < <(release_published_repos_or_die)` looks equivalent and is not: process
# substitution runs in a SUBSHELL, so the helper's `exit 3` would end that subshell only. The
# loop would then read zero lines, `missing` would stay empty, and the stage would PASS — the
# precise silent-zero-iteration failure the helper exists to prevent, reintroduced at its own
# call site. `$( )` is a subshell too, but its status lands in $? where `|| exit` can see it.
list_rc=0
repos_tsv="$(release_published_repos_or_die)" || list_rc=$?
if ((list_rc != 0)); then
    record all-images-published not-measured \
        "security-scan.sh list-repos yielded nothing (rc=$list_rc)" \
        "./scripts/security/security-scan.sh list-repos"
    fail_out "$list_rc" '"./scripts/security/security-scan.sh list-repos"'
fi

missing=()
repos_seen=0
while IFS=$'\t' read -r component repo; do
    [[ -n "$repo" ]] || continue
    repos_seen=$((repos_seen + 1))
    docker manifest inspect "${repo}:${VERSION}" >/dev/null 2>&1 ||
        missing+=("${component} (${repo}:${VERSION})")
done <<<"$repos_tsv"

if ((repos_seen == 0)); then
    # Non-empty TSV made entirely of blank lines. COULD NOT CHECK, never "all published".
    record all-images-published not-measured "no repo lines to check"
    echo -e "${RED}derived zero repos to check — refusing to publish a release${NC}" >&2
    fail_out 1 '"./scripts/security/security-scan.sh list-repos"'
fi
if [[ ${#missing[@]} -gt 0 ]]; then
    record all-images-published fail "absent from Docker Hub: ${missing[*]}" \
        "./scripts/release/release.sh publish $VERSION --yes"
    echo -e "${RED}not on Docker Hub — publish before finishing:${NC}" >&2
    printf '  %s\n' "${missing[@]}" >&2
    fail_out 1 "\"./scripts/release/release.sh publish $VERSION --yes\""
fi
record all-images-published pass

# CI must be green for this tag.
if [[ "${SKIP_CI_CHECK:-false}" != "true" ]]; then
    sha=$(git rev-list -n 1 "$VERSION")
    concl=$(gh run list --workflow release-validate.yml --limit 20 \
        --json headSha,conclusion,status \
        --jq ".[] | select(.headSha==\"$sha\") | .conclusion" 2>/dev/null | head -1)
    if [[ "$concl" != "success" ]]; then
        record ci-green-for-tag fail "release-validate.yml conclusion: ${concl:-no run found}" \
            "gh run list --workflow release-validate.yml"
        echo -e "${RED}release-validate.yml is not green for $VERSION (${concl:-no run found})${NC}" >&2
        echo "  gh run list --workflow release-validate.yml" >&2
        echo "  SKIP_CI_CHECK=true to override, with a reason recorded in the ledger" >&2
        fail_out 1 '"gh run list --workflow release-validate.yml"'
    fi
    record ci-green-for-tag pass
    echo -e "${GREEN}CI green for $VERSION${NC}" >&2
else
    # NOT a pass. SKIP_CI_CHECK is an operator opt-out, and recording it as a pass would put
    # "CI was green" in the ledger for a release where CI was never consulted — the same class
    # of drift as reporting could-not-scan as no-findings (issue #681).
    record ci-green-for-tag not-measured "SKIP_CI_CHECK=true — operator waived the CI gate" \
        "gh run list --workflow release-validate.yml"
    echo -e "${YELLOW}SKIP_CI_CHECK=true — the CI gate was WAIVED, not satisfied${NC}" >&2
fi

semver="${VERSION#v}"
notes=$(awk -v v="$semver" '
    $0 ~ "^## \\["v"\\]" {p=1; next}
    p && /^## \[/ {exit}
    p {print}
' CHANGELOG.md)
if [[ -z "$notes" ]]; then
    record changelog-section fail "no ## [$semver] section in CHANGELOG.md" \
        "add a '## [$semver]' section — it becomes the release notes"
    echo -e "${RED}no CHANGELOG section for $semver${NC}" >&2
    fail_out 1 '"add the CHANGELOG section for this version"'
fi
record changelog-section pass

# ⚠️ TWO separate size limits, and v0.5.0 blew through both (2,917 lines / ~350 KB).
#
#   1. argv.   The body used to be passed as `--notes "$notes"`. Linux caps a SINGLE argv
#              entry at MAX_ARG_STRLEN (128 KiB, not tunable), so `gh` died with
#              "Argument list too long" before making a request. That is why this now goes
#              through a FILE — correct at any size, so the write is unconditional.
#   2. GitHub. The API rejects a release body over ~125,000 characters. `--notes-file` does
#              not help with that one: it is the server's limit, not the shell's.
#
# So an over-long section is trimmed to its `### Overview` — which is the readable summary a
# release page should carry anyway — plus a link to the full entry. The trim is ANNOUNCED and
# recorded, never silent: a body quietly cut mid-sentence at 125,000 bytes is worse than
# either the full text or an honest excerpt.
GH_RELEASE_BODY_MAX="${GH_RELEASE_BODY_MAX:-120000}"
notes_file="$(mktemp)"
section_file="$(mktemp)"
trap 'rm -f "$notes_file" "$section_file"' EXIT
printf '%s\n' "$notes" >"$section_file"

changelog_url="https://github.com/attevon-llc/OpenTranscribe/blob/${VERSION}/CHANGELOG.md"

# The body is BUILT by scripts/lib/release_notes_body.py, not assembled here. Two reasons,
# and the second is why the logic left this file:
#
#   * Size. GitHub rejects a body over ~125,000 characters, and v0.5.0's section is ~350 KB.
#   * ANCHORS. The first version of this trim kept `### Overview` alone — and that Overview
#     links to `[Upgrade Notes](#upgrade-notes)` TWICE, for the AGPL §13 obligations and the
#     breaking-change list. With the Upgrade Notes section gone from the body, GitHub
#     generates no such anchor and both links resolve to nothing. That shipped on the real
#     v0.5.0 release: the published body had one heading and one dead anchor.
#
# So the module keeps `Upgrade Notes` as well as `Overview`, and rewrites any anchor that is
# still referenced with no surviving heading into an absolute CHANGELOG link. A dead link
# looks live until it is clicked, which makes it worse than no link at all — the reason this
# is a checked criterion and not a best-effort `head -c`.
body_notes=""
if ! body_notes="$(python3 "$SCRIPT_DIR/../lib/release_notes_body.py" \
    --section-file "$section_file" \
    --out "$notes_file" \
    --cap "$GH_RELEASE_BODY_MAX" \
    --changelog-url "$changelog_url" 2>&1)"; then
    record changelog-body-within-github-limit fail \
        "release_notes_body.py could not build the body: ${body_notes}" \
        "python3 scripts/lib/release_notes_body.py --help"
    echo -e "${RED}could not build the release body${NC}" >&2
    echo "${body_notes}" >&2
    fail_out 1 '"fix the CHANGELOG section for this version"'
fi
[[ -n "$body_notes" ]] && echo -e "${YELLOW}${body_notes}${NC}" >&2

body_bytes=$(wc -c <"$notes_file")
if [[ -n "$body_notes" ]]; then
    record changelog-body-within-github-limit pass \
        "section ${#notes} B -> body ${body_bytes} B (cap ${GH_RELEASE_BODY_MAX}); $(printf '%s' "$body_notes" | tr '\n' ';')"
else
    record changelog-body-within-github-limit pass \
        "section ${#notes} B published verbatim, within ${GH_RELEASE_BODY_MAX} B"
fi

# --- BEGIN release-assets (issue #781) ---
# Release assets: an SBOM per published leg, each with a published checksum. Derived and
# gated, never a bare existence glob (issue #781) — see release-assets.sh's header for the
# full history of why "attach whatever is there" shipped releases with zero, or three STALE,
# SBOMs and nobody noticed either way.
#
# These BEGIN/END markers bound the block backend/tests/unit/tooling/test_release_finish_assets.py
# extracts to drive against a scratch scan dir — see that file's header for why extraction
# beats running the whole stage (gh-cli/tag/Docker-Hub/CI preconditions this block does not
# need). Keep the block self-contained between the markers: it may assume $VERSION,
# $SCRIPT_DIR, $repos_tsv and the record/fail_out contract are already in scope, and must not
# spill state the markers don't capture.
# shellcheck source=scripts/release/release-assets.sh
source "$SCRIPT_DIR/release-assets.sh"

scan_dir="$(release_assets_resolve_scan_dir "$VERSION")"

expected_sboms_output="$(release_assets_expected_sboms "$repos_tsv")"
expected_sboms_rc=$?
mapfile -t expected_sboms <<<"$expected_sboms_output"
if [[ ${#expected_sboms[@]} -eq 1 && -z "${expected_sboms[0]}" ]]; then
    expected_sboms=()
fi

if ((expected_sboms_rc != 0)) || ((${#expected_sboms[@]} == 0)); then
    # Could not derive the expected set at all — COULD NOT CHECK, never "nothing to ship".
    # Same rule 50-scan.sh's own legs_expected==0 branch applies to the identical question.
    record sbom-per-published-leg not-measured \
        "could not derive the expected SBOM set from docker-build-push.sh list-platforms" \
        "./scripts/build/docker-build-push.sh list-platforms"
    record sbom-describes-this-version not-measured "no legs to check"
    record asset-checksums not-measured "no assets derived"
    echo -e "${RED}derived zero expected SBOMs — refusing to publish a release with no evidence${NC}" >&2
    fail_out 1 '"./scripts/build/docker-build-push.sh list-platforms"'
fi

missing_sboms=()
present_sboms=()
for name in "${expected_sboms[@]}"; do
    sbom_path="${scan_dir}/${name}"
    if [[ -f "$sbom_path" ]]; then
        present_sboms+=("$sbom_path")
    else
        missing_sboms+=("$name")
    fi
done

if ((${#missing_sboms[@]} > 0)); then
    record sbom-per-published-leg fail \
        "missing in ${scan_dir}: ${missing_sboms[*]}" \
        "./scripts/release/release.sh scan $VERSION"
    echo -e "${RED}missing SBOM(s) in ${scan_dir}: ${missing_sboms[*]}${NC}" >&2
    fail_out 1 "\"./scripts/release/release.sh scan $VERSION\""
fi
record sbom-per-published-leg pass

wrong_version_sboms=()
for sbom_path in "${present_sboms[@]}"; do
    release_assets_sbom_matches_version "$sbom_path" "$VERSION" ||
        wrong_version_sboms+=("$(basename "$sbom_path")")
done

if ((${#wrong_version_sboms[@]} > 0)); then
    # Presence is not evidence (P6): an unreadable, corrupt, or stale-version SBOM sitting in
    # scan_dir must fail exactly like a missing one — never pass because a file happened to
    # exist there.
    record sbom-describes-this-version fail \
        "describing another version (or unreadable): ${wrong_version_sboms[*]}" \
        "./scripts/release/release.sh scan $VERSION"
    echo -e "${RED}SBOM(s) do not describe ${VERSION}: ${wrong_version_sboms[*]}${NC}" >&2
    fail_out 1 "\"./scripts/release/release.sh scan $VERSION\""
fi
record sbom-describes-this-version pass

# NOT `$(...)`-captured: release_assets_checksum_dir sets RELEASE_ASSETS_CHECKSUM_DIR itself
# rather than printing it, because its EXIT trap must govern THIS script's exit, not a
# command-substitution subshell's (see the function's own header for the reasoning).
release_assets_checksum_dir "${present_sboms[@]}"
checksum_dir="$RELEASE_ASSETS_CHECKSUM_DIR"
checksum_assets=()
for sbom_path in "${present_sboms[@]}"; do
    sidecar="${checksum_dir}/$(basename "$sbom_path").sha256"
    if [[ ! -f "$sidecar" ]]; then
        record asset-checksums fail "no checksum produced for $(basename "$sbom_path")"
        echo -e "${RED}checksum generation failed for $(basename "$sbom_path")${NC}" >&2
        fail_out 1
    fi
    checksum_assets+=("$sidecar")
done
record asset-checksums pass

# The offline/Windows packages are a standing, explicit project decision (releasing.md), not
# a run-time operator opt-out: they are developer-built and never distributed via the GitHub
# Release, so there is nothing here to attach and nothing to fail. `waived` (rather than a
# bare `not-measured`) is belt-and-braces, matching the `warn` severity already declared for
# both in release-criteria.yaml.
record offline-package-attached not-measured \
    "offline package is developer-built and not distributed via the GitHub Release (releasing.md)" \
    "" waived
record windows-package-attached not-measured \
    "Windows installer needs Inno Setup on Windows and is developer-built, not distributed via the GitHub Release" \
    "" waived

assets=("${present_sboms[@]}" "${checksum_assets[@]}")
[[ -f "${checksum_dir}/SHA256SUMS" ]] && assets+=("${checksum_dir}/SHA256SUMS")
# --- END release-assets ---

# --- BEGIN release-signing ---
# Sign the file list the installer and `update-full` verify (docs/design/update_signing_plan.md). The
# key is the owner's cosign key, supplied through COSIGN_KEY and COSIGN_PASSWORD (the same pair that
# signed the images); with none (or an unusable one) this fails closed BEFORE the GitHub release is
# created, because an unsigned release would fail every verified install.
# sign-artifacts.sh exits 3 for "no usable key" and 1 for a signing/verification failure.
sign_rc=0
sign_out="$("$SCRIPT_DIR/sign-artifacts.sh" "$VERSION")" || sign_rc=$?
if ((sign_rc == 3)); then
    record release-signing-key-configured fail \
        "COSIGN_KEY / COSIGN_PASSWORD unset or unusable (see the message above)" \
        "export COSIGN_KEY=<cosign.key outside the repo> COSIGN_PASSWORD=...; see releasing.md 'Release signing key'"
    record release-artifacts-signed not-measured "no usable signing key"
    echo -e "${RED}cannot sign the release: no usable signing key${NC}" >&2
    fail_out 1 '"export COSIGN_KEY=<cosign.key outside the repo> and COSIGN_PASSWORD, then re-run finish"'
fi
record release-signing-key-configured pass
if ((sign_rc != 0)) || [[ -z "$sign_out" ]]; then
    record release-artifacts-signed fail "sign-artifacts.sh failed (rc=${sign_rc})" \
        "./scripts/release/sign-artifacts.sh $VERSION"
    echo -e "${RED}signing the release artifacts failed${NC}" >&2
    fail_out 1 "\"./scripts/release/sign-artifacts.sh $VERSION\""
fi
record release-artifacts-signed pass
mapfile -t signing_assets <<<"$sign_out"
assets+=("${signing_assets[@]}")
# --- END release-signing ---

# The documented hand-off of scan reports into tracked security/reports/ (left uncommitted for
# scripts/security/push-security-reports.sh); nothing before this stage writes there.
published_reports="$(release_assets_publish_reports "$scan_dir")"
echo "  copied ${published_reports} scan report(s) into security/reports/ (uncommitted)" >&2

# ─────────────────────────────────── "Latest" is a POLICY decision, not a constant (G4) ──
#
# `--latest` was passed unconditionally. `90-promote.sh` already refuses to move Docker
# `:latest` backwards on a hotfix cut from an old release/<minor> branch (issue #784), and
# this stage would then have moved the GITHUB "Latest" pointer backwards anyway — the one
# the installer actually resolves (`setup-opentranscribe.sh`'s release resolution, and
# `verify-install-paths.sh`'s "default one-liner" path). So the guard that exists to stop a
# backport downgrading every user held for the images and leaked at the install script.
#
# The same two authorities decide it, through the SAME predicate 90-promote.sh uses rather
# than a second implementation: git tags for the candidate list, Docker Hub as the filter.
#
# `newest_published_release` returning 1 means "I do not know", never "nothing is
# published" — and "I don't know whether this is a downgrade" is not a licence to move the
# pointer every new user follows. Refuse (this stage's contract has no code for a
# precondition; 1 = refused or failed).
#
# ⚠️ `--latest=false` is an EXPLICIT false, not an omitted flag. Omitting it hands the
# decision to GitHub's own "automatic based on date and version" heuristic, which is exactly
# the guess this block exists to replace.
#
# --- BEGIN latest-policy ---
# (extracted verbatim and driven against stub predicates by
#  backend/tests/unit/tooling/test_release_finish_latest_policy.py — keep the markers)
# shellcheck source=scripts/release/patch-lib.sh
source "$SCRIPT_DIR/patch-lib.sh"

latest_flag="--latest"
if ! newest_published=$(newest_published_release); then
    record github-latest-policy not-measured \
        "could not resolve the newest published release from git tags x Docker Hub" \
        "check network access / DOCKERHUB_USERNAME, then re-run finish"
    echo -e "${RED}cannot determine the newest published release — refusing to mark \"Latest\" blind${NC}" >&2
    fail_out 1 '"resolve Docker Hub / git-tag access, then re-run finish"'
fi
if ver_lt "$VERSION" "$newest_published"; then
    latest_flag="--latest=false"
    record github-latest-policy pass \
        "$VERSION < $newest_published — backport: GitHub \"Latest\" is left on $newest_published"
    echo -e "${YELLOW}${VERSION} is older than ${newest_published} — this release will NOT be marked \"Latest\"${NC}" >&2
    echo -e "${YELLOW}  (the installer resolves \"latest\"; marking a backport would downgrade every new install)${NC}" >&2
else
    record github-latest-policy pass \
        "$VERSION >= $newest_published — marking \"Latest\" does not move it backwards"
fi
# --- END latest-policy ---

echo -e "${YELLOW}Creating the GitHub Release for $VERSION (published, not draft)${NC}" >&2
if ! gh release create "$VERSION" \
    --title "$VERSION" \
    "$latest_flag" \
    --notes-file "$notes_file" \
    "${assets[@]}"; then
    record github-release-created fail "gh release create failed" \
        "gh release view $VERSION   # it may exist already"
    fail_out 1 "\"gh release view $VERSION\""
fi
record github-release-created pass

# Prove what was just published, before anyone merges the installer to the default branch: run the
# REAL installer path (release-manifest download + signature verification, no override) against the
# live GitHub Release assets. A signing key that is not in the keyring, a missing .sig asset or a hash
# that does not match fails here, not on the first user's install.
echo -e "${YELLOW}Verifying the published release installs with its signature...${NC}" >&2
if ./scripts/guards/verify-install-paths.sh --ref "$VERSION" >&2; then
    record signed-install-verified pass
else
    record signed-install-verified fail \
        "the installer could not install the published $VERSION with its signature" \
        "fix the signing assets, then ./scripts/guards/verify-install-paths.sh --ref $VERSION; do NOT merge to the default branch"
    echo -e "${RED}the published release does not verify: do not merge the release branch to the default branch${NC}" >&2
    fail_out 1 "\"./scripts/guards/verify-install-paths.sh --ref $VERSION\""
fi

echo -e "${GREEN}released $VERSION${NC}" >&2
[[ ${#assets[@]} -gt 0 ]] && echo "  assets: ${assets[*]}" >&2

# The public demo pulls GitHub's "Latest" on a timer, so it can only be checked now that the
# release exists. Reaching this line means the release IS published: a failure below reports
# the demo, it cannot un-publish anything.
# --- BEGIN demo-upgraded ---
# (extracted verbatim and driven against stub record/fail_out by
#  backend/tests/unit/tooling/test_release_demo_upgraded.py — keep the markers)
# shellcheck source=scripts/release/demo-status-lib.sh
source "$SCRIPT_DIR/demo-status-lib.sh"
if ! demo_status_configured; then
    record demo-upgraded not-measured \
        "no demo configured (set DEMO_STATUS_CMD or DEMO_STATUS_FILE to check one)" "" waived
elif [[ "$latest_flag" != "--latest" ]]; then
    record demo-upgraded not-measured \
        "$VERSION is not marked Latest, which is all the demo follows" "" waived
else
    demo_wait="${DEMO_UPGRADE_WAIT_SECONDS:-2400}"
    demo_poll="${DEMO_UPGRADE_POLL_SECONDS:-30}"
    demo_deadline=$((SECONDS + demo_wait))
    demo_verdict=unreadable
    while :; do
        if demo_record="$(demo_status_fetch 2>/dev/null)"; then
            demo_verdict="$(demo_status_verdict "$VERSION" <<<"$demo_record")"
        else
            demo_verdict=unreadable
        fi
        [[ "$demo_verdict" == upgraded || "$demo_verdict" == failed ]] && break
        ((SECONDS >= demo_deadline)) && break
        sleep "$demo_poll"
    done
    case "$demo_verdict" in
        upgraded) record demo-upgraded pass ;;
        failed)
            record demo-upgraded fail "the demo tried $VERSION and rolled back" \
                "read the demo host's journal for opentranscribe-demo-upgrade.service"
            echo -e "${RED}$VERSION is published, but the demo did not upgrade to it${NC}" >&2
            fail_out 1 '"read the demo host journal; fix; the demo will not retry a rolled-back tag on its own"'
            ;;
        pending)
            record demo-upgraded fail "the demo had not reached $VERSION after ${demo_wait}s" \
                "check the demo host's opentranscribe-demo-upgrade.timer"
            echo -e "${RED}$VERSION is published, but the demo has not upgraded to it${NC}" >&2
            fail_out 1 '"check the demo host upgrade timer"'
            ;;
        *)
            record demo-upgraded not-measured "the demo's status could not be read" \
                "check DEMO_STATUS_CMD / DEMO_STATUS_FILE"
            echo -e "${RED}$VERSION is published, but the demo's status could not be read${NC}" >&2
            fail_out 1 '"check DEMO_STATUS_CMD / DEMO_STATUS_FILE"'
            ;;
    esac
fi
# --- END demo-upgraded ---

# Both halves of the contract, on the only path where every criterion was reached.
criteria_assert_all_checked

if [[ "$JSON_OUT" == "true" ]]; then
    printf '{"stage":"finish","version":"%s","status":"pass","assets":%d,"criteria":[%s],"next":["verify-published"]}\n' \
        "$VERSION" "${#assets[@]}" "$(criteria_json)"
fi
exit 0
