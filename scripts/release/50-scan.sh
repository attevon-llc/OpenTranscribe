#!/bin/bash
# Scan the LOCALLY BUILT images. Never the registry.
#
# SCAN_SOURCE=local matters: run_parallel_scans' default path does `docker rmi`
# then `docker pull` of :latest, i.e. it scans the PREVIOUS release. That is
# correct only after a push and actively wrong as a pre-push gate.
#
# Exit: 0 clean · 1 blocking findings OR could-not-scan
#
# security-scan.sh distinguishes those two (1 = scanned with findings, 2 = never
# scanned; issue #681). This stage deliberately maps both onto 1, because the
# RELEASE runner's exit codes mean something else entirely — 2 there is "misuse"
# and 3 is "precondition unmet". Both scan outcomes are gate failures, so they
# get the gate-failure code, with the distinction carried in the message.

set -uo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT" || exit 2

VERSION="${1:-${RELEASE_VERSION:-}}"
JSON_OUT="${JSON_OUT:-false}"
BLUE='\033[0;34m'
NC='\033[0m'

: "${VERSION:?50-scan.sh needs a version}"

# Reports are staged in a gitignored dir under .release/, NEVER in tracked security/reports/: a scan
# that rewrote tracked files made every later build in this checkout `<sha>-dirty` and stack_target
# refused it (STALE_CODE). Only 95-finish.sh copies the publishable reports into security/reports/.
OUT_DIR="${OT_SCAN_DIR:-./.release/${VERSION}/scan-reports}"
mkdir -p "$OUT_DIR"

RED='\033[0;31m'
GREEN='\033[0;32m'

# Leave a breadcrumb naming where THIS version's reports actually landed (issue #781).
# Written unconditionally, as soon as OUT_DIR is resolved — before any scan runs, and
# regardless of whether the scan later passes or fails — so 95-finish.sh's asset gate can
# find the real reports even when OT_SCAN_DIR relocated them, instead of falling back to
# ./security/reports and silently checking (or shipping) nothing.
mkdir -p ".release/${VERSION}"
printf '%s\n' "$OUT_DIR" >".release/${VERSION}/scan-dir"

# Severities from release-criteria.yaml; outcomes from here. Bidirectional — see
# criteria-lib.sh. Exit 2 from the library means the pipeline's own wiring disagrees with
# itself, which is distinct from (and does not disturb) this stage's 0/1/3 gate contract.
# Exported: the consumer of this variable now lives in criteria-lib.sh, across a file
# boundary, so a bare assignment would be invisible to both shellcheck and a reader.
export STAGE_ID=scan
# shellcheck source=scripts/release/criteria-lib.sh
source "$SCRIPT_DIR/criteria-lib.sh"

# The images must exist locally at THIS tag before we scan.
#
# security-scan.sh reads IMAGE_TAG and defaults it to `latest`. This stage used
# to export VERSION= instead -- a name that script never reads -- so every scan
# silently fell back to :latest, i.e. the PREVIOUS release. The v0.5.0 gate was
# reporting on the v0.4.1 image, built four months earlier, and its 35 CRITICALs
# were v0.4.1's.
#
# So the tag is asserted rather than assumed: a missing image fails here instead
# of quietly redirecting the scan to whatever :latest happens to point at.
#
# Components/repos are DERIVED from security-scan.sh's own list-repos command
# (issue #680), not hardcoded — `backend frontend docs` used to be the whole
# list here, which silently never checked (or scanned) `lite` once it existed.
declare -A REPO_FOR_COMPONENT=()
while IFS=$'\t' read -r component repo; do
    REPO_FOR_COMPONENT["$component"]="$repo"
done < <(./scripts/security/security-scan.sh list-repos)

# An UNDERIVABLE repo list is COULD NOT CHECK, never "nothing to check".
#
# `done < <(cmd)` runs the reader in this shell but `cmd` in a SUBSHELL, so a
# non-zero exit from `security-scan.sh list-repos` — or any output shape this
# loop cannot parse — is invisible here: the loop simply reads EOF, iterates
# zero times, and leaves REPO_FOR_COMPONENT empty. The `missing` loop below
# then iterates over nothing, finds nothing missing, and this stage PASSES
# having verified that zero images were built. `set -e` does not save it
# either: the subshell's status is not the loop's.
#
# Same rule the two `legs_declared == 0` / `legs_verified == 0` guards apply
# further down, and the same rule #681 established for the scanner itself —
# "scanned, findings tolerable" and "never scanned" must stay distinguishable.
if ((${#REPO_FOR_COMPONENT[@]} == 0)); then
    echo -e "${RED}could not derive any component->repo mapping${NC}" >&2
    echo "  './scripts/security/security-scan.sh list-repos' produced no usable rows." >&2
    echo "  Refusing to report a clean scan over an empty component set." >&2
    echo "  Check: ./scripts/security/security-scan.sh list-repos" >&2
    exit 3
fi

missing=()
for repo in "${REPO_FOR_COMPONENT[@]}"; do
    docker image inspect "${repo}:${VERSION}" >/dev/null 2>&1 || missing+=("${repo}:${VERSION}")
done
if ((${#missing[@]})); then
    echo -e "${RED}not built locally at ${VERSION}:${NC}" >&2
    printf '  %s\n' "${missing[@]}" >&2
    echo "run the build stage first: ./scripts/release/release.sh build ${VERSION}" >&2
    exit 3
fi

echo -e "${BLUE}Scanning locally built ${VERSION} images${NC}" >&2

# RELEASE_HOST_ARCH_ONLY: only the host-arch legs exist (see 40-build.sh). SCAN_PLATFORM is
# security-scan.sh's own single-leg knob, so the unbuilt legs are never looked up locally or
# pulled from the registry; they are recorded as an exception at the per-leg check below.
HOST_ONLY=false
[[ "${RELEASE_HOST_ARCH_ONLY:-}" == "1" || "${RELEASE_HOST_ARCH_ONLY:-}" == "true" ]] && HOST_ONLY=true
HOST_PLATFORM="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}' 2>/dev/null || echo linux/amd64)"
SCAN_LEG_ENV=()
[[ "$HOST_ONLY" == "true" ]] && SCAN_LEG_ENV=(SCAN_PLATFORM="$HOST_PLATFORM")

# Scanning explicitly by the components this stage actually has local images for avoids a
# false "could not scan" on an image nothing here ever built.
rc=0
components_attempted=0
could_not_scan=() # components whose scanner reported exit >= 2 (never looked)
findings_in=()    # components scanned that reported findings (exit 1)
# Fetch the vulnerability DBs ONCE and pin every component and leg to that snapshot (R5):
# the children inherit SCAN_DB_PINNED and skip their own fetch. A failed fetch is COULD NOT
# SCAN (exit 1 here, like any scan that could not run), never a scan against an unknown DB.
if ! SCAN_SOURCE=local "$REPO_ROOT/scripts/security/security-scan.sh" pin-dbs; then
    echo -e "${RED}vulnerability DB fetch failed - nothing was scanned${NC}" >&2
    exit 1
fi
export TRIVY_SKIP_DB_UPDATE=true GRYPE_DB_AUTO_UPDATE=false SCAN_DB_PINNED=1
# Trivy's cache is a bbolt file with an exclusive lock; scan_trivy (lib/scan-trivy.sh) gives
# every scan its own cache dir holding the DB pinned above, so parallel scans never contend.

# Components run as background jobs, at most SCAN_JOBS at a time, each with its own log that
# is replayed in component order. Every exit code is collected exactly as the serial loop did.
SCAN_JOBS="${SCAN_JOBS:-3}"
[[ "$SCAN_JOBS" =~ ^[1-9][0-9]*$ ]] || SCAN_JOBS=3
scan_log_dir="$(mktemp -d -t ot-scan-stage.XXXXXX)"
components=("${!REPO_FOR_COMPONENT[@]}")
declare -A job_pid=()
pending=()
reap() { # reap <component>: collect its exit code
    local c="$1" comp_rc=0
    wait "${job_pid[$c]}" || comp_rc=$?
    echo "$comp_rc" >"$scan_log_dir/$c.rc"
}
for component in "${components[@]}"; do
    while ((${#pending[@]} >= SCAN_JOBS)); do
        reap "${pending[0]}"
        pending=("${pending[@]:1}")
    done
    (
        SCAN_SOURCE=local \
            FAIL_ON_FIXABLE_HIGH="${FAIL_ON_FIXABLE_HIGH:-true}" \
            OUTPUT_DIR="$OUT_DIR" \
            IMAGE_TAG="$VERSION" \
            exec env "${SCAN_LEG_ENV[@]}" ./scripts/security/security-scan.sh "$component"
    ) >"$scan_log_dir/$component.log" 2>&1 &
    job_pid[$component]=$!
    pending+=("$component")
done
for c in "${pending[@]}"; do reap "$c"; done

for component in "${components[@]}"; do
    echo "=== scan output: ${component} ===" >&2
    cat "$scan_log_dir/$component.log" >&2
    comp_rc=$(cat "$scan_log_dir/$component.rc" 2>/dev/null || echo 2) # no rc file = never reported = could not scan
    components_attempted=$((components_attempted + 1))
    if ((comp_rc >= 2)); then
        could_not_scan+=("$component")
    elif ((comp_rc == 1)); then
        findings_in+=("$component")
    fi
    ((comp_rc > rc)) && rc=$comp_rc
done
rm -rf "$scan_log_dir"

# Recorded BEFORE the flattening below, which is the only place the two outcomes are still
# distinguishable. `could-not-scan` and `findings-present` become the same exit code here on
# purpose (both are gate failures, and 2/3 mean something else to the release runner), so
# without capturing it now the criteria could not tell a release that found CVEs from a
# release that never looked — which is the whole of issue #681.
if ((${#could_not_scan[@]} > 0)); then
    record could-not-scan-is-not-a-pass fail \
        "never scanned: ${could_not_scan[*]}" \
        "build the missing image/leg, then re-run: ./scripts/release/release.sh scan $VERSION"
else
    record could-not-scan-is-not-a-pass pass \
        "every component was examined; ${#findings_in[@]} reported findings"
fi

if ((components_attempted > 0 && ${#could_not_scan[@]} == 0)); then
    record every-published-repo-scanned pass
elif ((components_attempted == 0)); then
    record every-published-repo-scanned not-measured \
        "no components derived from security-scan.sh list-repos" \
        "./scripts/security/security-scan.sh list-repos"
else
    record every-published-repo-scanned fail "unscanned: ${could_not_scan[*]}"
fi

# Developer-machine artifacts (v0.6.0 shipped /app/mutants, test.db, celerybeat-schedule*):
# check every per-leg local tag, iterated exactly like the report loop below. Never :latest.
# check-image-hygiene.sh exits 0 clean, 1 found, 2 could not check; 2 is not-measured, which
# blocks like a failure but is never reported as one.
hygiene_dirty=()
hygiene_unchecked=()
hygiene_clean=0
hygiene_not_built=() # non-host legs a host-arch-only build never made: nothing to inspect
while IFS=$'\t' read -r comp capability platforms; do
    [[ -n "${REPO_FOR_COMPONENT[$comp]:-}" ]] || continue
    IFS=',' read -r -a plats <<<"$platforms"
    for platform in "${plats[@]}"; do
        [[ -n "$platform" ]] || continue
        leg="${REPO_FOR_COMPONENT[$comp]}:${VERSION}-${capability}-${platform#linux/}"
        if [[ "$HOST_ONLY" == "true" && "$platform" != "$HOST_PLATFORM" ]]; then
            hygiene_not_built+=("$leg")
            continue
        fi
        h_rc=0
        h_out=$(./scripts/guards/check-image-hygiene.sh "$leg" 2>&1) || h_rc=$?
        case "$h_rc" in
            0) hygiene_clean=$((hygiene_clean + 1)) ;;
            1)
                echo "$h_out" >&2
                hygiene_dirty+=("$leg: $(awk '/^  \//{ if (++n <= 5) printf "%s ", $1 }' <<<"$h_out")")
                ;;
            *)
                echo "$h_out" >&2
                hygiene_unchecked+=("$leg")
                ;;
        esac
    done
done < <(./scripts/build/docker-build-push.sh list-platforms)

if ((${#hygiene_dirty[@]} > 0)); then
    record images-carry-no-dev-artifacts fail "${hygiene_dirty[*]}" \
        "exclude the paths in the component's .dockerignore, rebuild, re-run: ./scripts/release/release.sh scan $VERSION"
    rc=1
elif ((${#hygiene_unchecked[@]} > 0 || hygiene_clean == 0)); then
    record images-carry-no-dev-artifacts not-measured \
        "could not inspect: ${hygiene_unchecked[*]:-no legs derived}" \
        "./scripts/guards/check-image-hygiene.sh <leg tag>"
    rc=1
elif ((${#hygiene_not_built[@]} > 0)); then
    # Same exception as every-arch-leg-scanned below: legs that were never built cannot be
    # inspected. Every BUILT leg was inspected and is clean; waived (warn), never a pass, and
    # publish refuses a host-arch-only build.
    record images-carry-no-dev-artifacts not-measured \
        "host-arch-only: ${hygiene_clean} built leg(s) clean, ${#hygiene_not_built[@]} non-host legs not built, not inspected (${hygiene_not_built[*]})" \
        "build without --host-arch-only before publishing" waived
else
    record images-carry-no-dev-artifacts pass "${hygiene_clean} leg(s) clean"
fi

if ((rc >= 2)); then
    echo -e "${RED}scan could NOT RUN (security-scan.sh exit ${rc}) — this is not 'no findings'${NC}" >&2
    rc=1
fi

# Assert the reports describe the image we meant to scan — ONE REPORT PER ARCHITECTURE LEG.
# Reading the tag back out of the artifact is the only thing that would have caught the
# wrong-release bug above; requiring a report per leg is what stops a missing architecture
# from looking like a passing one (issue #667).
#
# ⚠️ A MISSING report is now a FAILURE. This loop used to read
#
#     report="$OUT_DIR/${comp}-trivy.json"
#     [[ -f "$report" ]] || continue
#
# which is fail-OPEN: if the scan never produced a report the verification silently skipped
# itself and the stage passed. Per-arch naming would have made that `continue` fire for every
# component at once — the entire assertion quietly deleted, with a green stage.
legs_verified=0
legs_expected=0
legs_missing=()
legs_not_built=()
legs_wrong_version=()
while IFS=$'\t' read -r comp _capability platforms; do
    [[ -n "${REPO_FOR_COMPONENT[$comp]:-}" ]] || continue
    IFS=',' read -r -a plats <<<"$platforms"
    for platform in "${plats[@]}"; do
        [[ -n "$platform" ]] || continue
        if [[ "$HOST_ONLY" == "true" && "$platform" != "$HOST_PLATFORM" ]]; then
            echo -e "${BLUE}  ${comp}-${platform#linux/}: not built (host-arch-only), not scanned${NC}" >&2
            legs_not_built+=("${comp}-${platform#linux/}")
            continue
        fi
        legs_expected=$((legs_expected + 1))
        label="${comp}-${platform#linux/}"
        report="$OUT_DIR/${label}-trivy.json"
        if [[ ! -f "$report" ]]; then
            echo -e "${RED}no scan report for ${label} (${report}) — that leg was NOT SCANNED${NC}" >&2
            legs_missing+=("$label")
            rc=1
            continue
        fi
        scanned=$(python3 -c "
import json
try: print(json.load(open('$report')).get('ArtifactName',''))
except Exception: print('')
" 2>/dev/null)
        # The scanner scans an arch-qualified local re-tag (repo:VERSION-scanleg-<arch>), so
        # match the version prefix rather than requiring the bare tag to be the suffix.
        if [[ "$scanned" != *":${VERSION}"* ]]; then
            echo -e "${RED}report mismatch: ${label}-trivy.json describes '${scanned}', not :${VERSION}${NC}" >&2
            legs_wrong_version+=("$label")
            rc=1
        else
            echo -e "${GREEN}  ${label}: scanned ${scanned}${NC}" >&2
            legs_verified=$((legs_verified + 1))
        fi
    done
done < <(./scripts/build/docker-build-push.sh list-platforms)

# Zero verified legs is COULD NOT CHECK, never "nothing to check" — the same rule the
# scanner's own empty-platform-list branch applies.
if ((legs_verified == 0)); then
    echo -e "${RED}verified 0 architecture legs — refusing to report a clean scan${NC}" >&2
    rc=1
    record every-arch-leg-scanned not-measured \
        "no leg reports found at all (expected ${legs_expected})" \
        "./scripts/release/release.sh build $VERSION   # builds every declared leg"
elif ((${#legs_missing[@]} > 0)); then
    record every-arch-leg-scanned fail "unscanned legs: ${legs_missing[*]}"
elif ((${#legs_not_built[@]} > 0)); then
    # Explicit exception: these legs were never built, so they were never scanned. Waived
    # (warn), never a pass; publish refuses a host-arch-only build.
    echo -e "${GREEN}verified ${legs_verified} host-arch leg report(s)${NC}" >&2
    record every-arch-leg-scanned not-measured \
        "host-arch-only: ${#legs_not_built[@]} non-host legs not built, not scanned (${legs_not_built[*]})" \
        "build without --host-arch-only before publishing" waived
else
    echo -e "${GREEN}verified ${legs_verified} architecture leg report(s)${NC}" >&2
    record every-arch-leg-scanned pass
fi

if ((legs_verified == 0)); then
    record reports-describe-this-version not-measured "no reports to read a version out of"
elif ((${#legs_wrong_version[@]} > 0)); then
    record reports-describe-this-version fail \
        "reports describing another version: ${legs_wrong_version[*]}"
else
    record reports-describe-this-version pass
fi

# The licence report names the image tags it describes; the committed one sat at v0.6.1 for a
# v0.7.0 release. Regeneration (README.md of the folder) is opt-in because it rewrites tracked
# files; the check always runs and is what blocks.
regenerate_license_report() {
    local backend="${REPO_FOR_COMPONENT[backend]:-}" frontend="${REPO_FOR_COMPONENT[frontend]:-}"
    local tmp="${TMPDIR:-/tmp}" py="${PY:-backend/venv/bin/python}" site="${TMPDIR:-/tmp}/frontend-sbom-install"
    [[ -n "$backend" && -n "$frontend" ]] || return 1
    trivy image --scanners license --format json --skip-version-check \
        "${backend}:${VERSION}" >"${tmp}/trivy-backend.json" || return 1
    trivy image --scanners license --format json --skip-version-check \
        "${frontend}:${VERSION}" >"${tmp}/trivy-frontend.json" || return 1
    rm -rf "$site" && mkdir -p "$site" || return 1
    cp frontend/package.json frontend/package-lock.json "$site/" || return 1
    (cd "$site" && npm ci --ignore-scripts --no-audit --no-fund --omit=dev &&
        npx --yes license-checker --json --out "${tmp}/license-checker-frontend-prod.json" &&
        npm install --ignore-scripts --no-audit --no-fund --include=dev --package-lock=false &&
        npx --yes license-checker --json --out "${tmp}/license-checker-frontend-all.json") || return 1
    "$py" scripts/security/generate-sbom-report.py
}

license_detail=""
if [[ "${OT_REGENERATE_LICENSE_REPORT:-}" == "1" ]]; then
    regenerate_license_report >&2 || license_detail="regeneration failed (see above); "
fi
license_py="${PY:-backend/venv/bin/python}"
[[ -x "$license_py" ]] || license_py=python3
license_rc=0
license_out="$("$license_py" scripts/security/check-licenses.py --verify-report-version 2>&1)" || license_rc=$?
if [[ -z "$license_detail" && "$license_rc" -eq 0 ]]; then
    record license-report-matches-version pass
else
    rc=1
    record license-report-matches-version fail "${license_detail}${license_out##*$'\n'}" \
        "OT_REGENERATE_LICENSE_REPORT=1 ./scripts/release/release.sh scan $VERSION, then commit security/reports/license-compliance/"
fi

# Both halves of the contract.
criteria_assert_all_checked

if [[ "$JSON_OUT" == "true" ]]; then
    printf '{"stage":"scan","version":"%s","status":"%s","reports":"%s","criteria":[%s],"next":%s}\n' \
        "$VERSION" "$([[ $rc -eq 0 ]] && echo pass || echo fail)" "$OUT_DIR" "$(criteria_json)" \
        "$([[ $rc -eq 0 ]] && echo '["rehearse"]' || echo '["review the findings, or --force-scan with a recorded reason"]')"
fi
exit $rc
