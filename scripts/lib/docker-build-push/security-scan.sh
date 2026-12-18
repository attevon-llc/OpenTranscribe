#!/usr/bin/env bash
# Security scanning of built images: tool updates, per-component scan, parallel scan driver, scan-only mode.
# Sourced by scripts/build/docker-build-push.sh, never run on its own.

# Function to update security scanning tool databases
update_security_tools() {
    print_info "Updating security scanning tool databases..."

    # Update Trivy vulnerability database
    if command -v trivy &>/dev/null; then
        print_info "Updating Trivy vulnerability database..."
        trivy image --download-db-only --quiet 2>/dev/null || true
        trivy image --download-java-db-only --quiet 2>/dev/null || true
        print_success "Trivy database updated"
    else
        print_warning "Trivy not found, skipping database update"
    fi

    # Update Grype vulnerability database
    if command -v grype &>/dev/null; then
        print_info "Updating Grype vulnerability database..."
        grype db update --quiet 2>/dev/null || true
        print_success "Grype database updated"
    else
        print_warning "Grype not found, skipping database update"
    fi

    # Update Syft (no database, but check for updates)
    if command -v syft &>/dev/null; then
        print_info "Syft is available (no database update needed)"
    else
        print_warning "Syft not found"
    fi

    # Hadolint and Dockle are rule-based, no database updates needed
    print_info "Hadolint and Dockle are rule-based (no database updates needed)"

    print_success "Security tool updates complete!"
}

# security-scan.sh's exit codes. Kept in sync with the block at the top of that
# script; 2 means "could not scan", which is NOT a kind of finding.
SCAN_EXIT_FINDINGS=1
SCAN_EXIT_COULD_NOT_SCAN=2

# Ask security-scan.sh what it can actually scan, and refuse anything else.
#
# Issue #681: the component list lived in three places that were free to
# disagree. `docs` was in BUILT_COMPONENTS and had a security-scan.sh arm but no
# registry-pull branch here, so in the default (registry) mode it was scanned
# against an image that was never fetched — and any resulting failure was then
# downgraded to a pass. A future `lite` target would have inherited exactly the
# same hole. So the list is DERIVED from the scanner, once, up front.
assert_components_scannable() {
    local requested=("$@")

    if [ ! -f "./scripts/security/security-scan.sh" ]; then
        print_error "scripts/security/security-scan.sh is missing — nothing can establish these images were scanned"
        return 1
    fi

    local known=()
    mapfile -t known < <(./scripts/security/security-scan.sh list-components 2>/dev/null)
    if [ ${#known[@]} -eq 0 ]; then
        print_error "security-scan.sh reported no scannable components"
        return 1
    fi

    local component candidate found rc=0
    for component in "${requested[@]}"; do
        found=false
        for candidate in "${known[@]}"; do
            if [ "${candidate}" = "${component}" ]; then
                found=true
                break
            fi
        done
        if [ "${found}" != true ]; then
            print_error "Component '${component}' has no security-scan.sh arm — it CANNOT be scanned"
            print_error "  scannable components: ${known[*]}"
            rc=1
        fi
    done
    return "${rc}"
}

# Function to run security scan if enabled.
#
# Returns 0 (proceed), 1 (findings the caller's policy refuses to tolerate), or
# SCAN_EXIT_COULD_NOT_SCAN (this component was never scanned).
run_security_scan() {
    local component=$1

    if [ "${SKIP_SECURITY_SCAN}" = "true" ]; then
        print_warning "Security scanning skipped (SKIP_SECURITY_SCAN=true)"
        return 0
    fi

    if [ ! -f "./scripts/security/security-scan.sh" ]; then
        # Deliberately fatal, and deliberately NOT gated on
        # FAIL_ON_SECURITY_ISSUES. There is already an explicit, named opt-out
        # for "I do not want a scan" — SKIP_SECURITY_SCAN — and an absent
        # scanner is not somebody choosing it.
        print_error "Security scan script not found — refusing to claim ${component} was scanned"
        print_error "Set SKIP_SECURITY_SCAN=true if you genuinely intend to build without scanning"
        return "${SCAN_EXIT_COULD_NOT_SCAN}"
    fi

    # Which TAG gets scanned has to match what this run actually produced, or the scan
    # examines a different artifact than the one just built.
    #
    # security-scan.sh defaults IMAGE_TAG to `latest`, and this call never overrode it —
    # so under BUILD_MODE=local, which tags `repo:vX.Y.Z` and deliberately creates no
    # `:latest`, the scanner looked for an image that does not exist and reported
    # COULD-NOT-SCAN for every component. Measured on the first lite build for #667:
    # "Image not found locally: …-backend-lite:latest → Attempting to pull from registry
    # → not found". That is the correct refusal (#681's 1-vs-2 split doing its job) over
    # the wrong target — the image WAS there, as :v0.5.0.
    #
    # Registry mode is deliberately left on `latest`: that branch above literally runs
    # `docker pull ${repo}:latest`, so scanning :vX.Y.Z there would examine an image it
    # never fetched — the same class of mistake in the opposite direction.
    #
    # scripts/release/50-scan.sh already passes IMAGE_TAG="$VERSION" explicitly, which is
    # why the release pipeline was unaffected and this stayed hidden.
    # ⚠️ PUSH MODE MUST SCAN THE TAG IT JUST PUSHED, not `latest` (issue #414's family).
    # `scripts/release/80-publish.sh` runs this with `PUSH_LATEST=false`, because `:latest`
    # is moved later by the promote stage — so in push mode `:latest` is NOT this release.
    # It is either the PREVIOUS release (backend/frontend/docs, which carry a `:latest`
    # from v0.4.1) or absent entirely (lite, published here for the first time).
    #
    # Both outcomes are wrong and they fail differently, which is why this hid for so long:
    # the absent tag is loud ("could not scan", refused correctly), while the stale tag is
    # SILENT — it scans the previous release and files the report under this version.
    # Observed on the v0.5.0 publish 2026-09-14: lite's arm64 leg reported
    # `manifest for ...-lite:latest not found`, which is the only reason anyone looked.
    local scan_tag="latest"
    if [ "${SCAN_SOURCE:-registry}" = "local" ] || [ "${BUILD_MODE}" = "push" ]; then
        scan_tag="${VERSION_FULL}"
    fi

    print_info "Running security scan for ${component} (tag: ${scan_tag}, output: $(scan_report_dir))..."
    local scan_rc=0
    OUTPUT_DIR="$(scan_report_dir)" FAIL_ON_FIXABLE_HIGH="${FAIL_ON_FIXABLE_HIGH:-false}" \
        IMAGE_TAG="${scan_tag}" \
        ./scripts/security/security-scan.sh "${component}" || scan_rc=$?

    if [ "${scan_rc}" -eq 0 ]; then
        print_success "Security scan passed for ${component}"
        return 0
    fi

    if [ "${scan_rc}" -ge "${SCAN_EXIT_COULD_NOT_SCAN}" ]; then
        # NOT the findings branch. FAIL_ON_SECURITY_ISSUES is a statement about
        # which findings are acceptable to ship; it says nothing about shipping
        # an image nobody looked at, so it does not apply here and must not be
        # consulted. Folding this into the branch below is the whole of #681.
        print_error "Security scan could NOT RUN for ${component} (exit ${scan_rc})"
        print_error "This is not a tolerable-findings result — the image was never scanned"
        print_error "FAIL_ON_SECURITY_ISSUES does not apply: it tolerates findings, not the absence of a scan"
        return "${SCAN_EXIT_COULD_NOT_SCAN}"
    fi

    print_warning "Security scan found issues for ${component}"
    if [ "${FAIL_ON_SECURITY_ISSUES}" = "true" ]; then
        print_error "Failing build due to security issues (FAIL_ON_SECURITY_ISSUES=true)"
        return "${SCAN_EXIT_FINDINGS}"
    fi
    print_warning "Continuing despite security issues (set FAIL_ON_SECURITY_ISSUES=true to fail)"
    return 0
}

# Turn the per-component status files into ONE verdict.
#
# Three outcomes, because there are three things that can happen (issue #681):
#   0   every component was scanned and came back acceptable
#   1   every component was SCANNED; at least one failed the caller's policy
#   2   at least one component was NOT SCANNED — no status file at all (the
#       subshell died before recording anything), or a could-not-scan status
#
# Split out of run_parallel_scans so it can be exercised directly: the
# missing-status-file path is otherwise only reachable by killing a subshell
# mid-run, and a branch that cannot be tested is a branch that quietly rots.
evaluate_scan_statuses() {
    local status_dir="$1"
    shift

    local verdict=0 component status
    for component in "$@"; do
        if [ ! -f "${status_dir}/${component}.status" ]; then
            print_error "${component}: no scan status recorded — NOT SCANNED"
            verdict="${SCAN_EXIT_COULD_NOT_SCAN}"
            continue
        fi
        status=$(cat "${status_dir}/${component}.status")
        case "${status}" in
            0)
                ;;
            "${SCAN_EXIT_FINDINGS}")
                if [ "${verdict}" -eq 0 ]; then
                    verdict="${SCAN_EXIT_FINDINGS}"
                fi
                ;;
            *)
                print_error "${component}: security scan could not run (status '${status}') — NOT SCANNED"
                verdict="${SCAN_EXIT_COULD_NOT_SCAN}"
                ;;
        esac
    done
    return "${verdict}"
}

# Function to run parallel security scans on the built images
run_parallel_scans() {
    local components=("$@")

    if [ "${SKIP_SECURITY_SCAN}" = "true" ]; then
        print_warning "Security scanning skipped (SKIP_SECURITY_SCAN=true)"
        return 0
    fi

    # Fail before pulling or scanning anything: a component the scanner has no
    # arm for can never produce a meaningful result, so there is no point
    # spending a registry pull to find that out per-component later.
    if ! assert_components_scannable "${components[@]}"; then
        print_error "Refusing to report a security result for a component that cannot be scanned"
        return 1
    fi

    print_info ""
    print_info "=========================================="
    print_info "Running security scans in parallel..."
    print_info "=========================================="

    # Update security tool databases first
    update_security_tools

    # SCAN_SOURCE=registry — discard the local image and pull :latest from Docker
    #   Hub, then scan that. The historical behaviour. Only meaningful AFTER a
    #   push, and only correct because the push happened first.
    # SCAN_SOURCE=local    — scan the image that was just built, without touching
    #   the registry. Required for a pre-push gate: registry mode would `docker
    #   rmi` the candidate and pull the PREVIOUS release in its place, so the
    #   scan would pass or fail on the wrong bytes entirely.
    local scan_source="${SCAN_SOURCE:-registry}"
    if [ "${BUILD_MODE}" = "local" ]; then
        scan_source="local"
    fi

    local pids=()

    if [ "${scan_source}" = "local" ]; then
        print_info "Scanning locally built images (no registry pull)"
        return_early_if_missing() {
            local image="$1"
            if ! docker image inspect "$image" >/dev/null 2>&1; then
                print_error "Image not present locally: $image"
                print_error "Build it first (BUILD_MODE=local) or use SCAN_SOURCE=registry"
                return 1
            fi
        }
        # A `*)` arm is mandatory here: an unhandled component would otherwise
        # skip the existence check entirely and be "scanned" against whatever
        # local image happens to carry that tag.
        for component in "${components[@]}"; do
            case "$component" in
                backend | lite | frontend | docs | engine | engine-*)
                    return_early_if_missing "$(component_repo "${component}"):${VERSION_FULL}" || return 1
                    ;;
                *)
                    print_error "No local-image rule for component '${component}' — cannot confirm an image exists to scan"
                    return 1
                    ;;
            esac
        done
    else
        # Pull images in parallel.
        #
        # This was an `if backend / elif frontend` with no default, so `docs`
        # was never pulled and the scan below ran against whatever local image
        # carried that tag — or nothing (issue #681). A `case` with a failing
        # `*)` makes the next component that forgets a branch loud.
        # Registry mode: security-scan.sh does the pulling now, ONE PULL PER ARCHITECTURE,
        # verifying each one is the platform it asked for.
        #
        # This block used to `docker pull --platform linux/amd64 "${pull_repo}:latest"` for
        # every component. For a multi-arch repo that is not a pre-fetch, it is a decision:
        # it primes the local tag with the amd64 leg, and the scan that followed examined
        # that leg no matter which architecture it claimed to cover. `opentranscribe-backend-lite`
        # publishes amd64 AND arm64, and arm64 hosts run the lite image exclusively — so the
        # arm64 leg would have shipped having never been scanned once, with an amd64 report
        # beside it looking like coverage (issue #667).
        #
        # The component list is still validated here (a component with no rule must be loud,
        # #681) — only the fetching moved, to the one place that knows the platform set.
        print_info "Registry mode — security-scan.sh will pull and verify each architecture leg"

        for component in "${components[@]}"; do
            case "$component" in
                backend | lite | frontend | docs | engine | engine-*) ;;
                *)
                    print_error "No registry-pull rule for component '${component}' — it would be scanned against a stale or absent local image"
                    return 1
                    ;;
            esac
        done
    fi

    # Wait for all pulls (no-op in local mode — nothing was pulled)
    if [ ${#pids[@]} -gt 0 ]; then
        for pid in "${pids[@]}"; do
            wait "$pid"
        done
        print_success "Images pulled for scanning"
    fi

    # Run scans in parallel
    print_info "Starting parallel security scans..."

    # Create temp files for status tracking
    local status_dir
    status_dir=$(mktemp -d)

    for component in "${components[@]}"; do
        (
            print_info "[${component^}] Starting security scan..."
            # `|| rc=$?` rather than `if ...; then`: the exact return code is
            # what distinguishes "scanned, findings" from "never scanned", and
            # collapsing it to a boolean here is what threw that away.
            rc=0
            run_security_scan "$component" || rc=$?
            echo "${rc}" >"${status_dir}/${component}.status"
            if [ "${rc}" -eq 0 ]; then
                print_success "[${component^}] Security scan completed"
            elif [ "${rc}" -ge "${SCAN_EXIT_COULD_NOT_SCAN}" ]; then
                print_error "[${component^}] Security scan could NOT RUN"
            else
                print_warning "[${component^}] Security scan had issues"
            fi
        ) 2>&1 | sed "s/^/[${component^}] /" &
    done

    # Wait for all scans to complete
    wait

    local verdict=0
    evaluate_scan_statuses "${status_dir}" "${components[@]}" || verdict=$?

    # Cleanup
    rm -rf "${status_dir}"

    if [ "${verdict}" -eq 0 ]; then
        print_success "All security scans completed successfully!"
        return 0
    fi

    if [ "${verdict}" -ge "${SCAN_EXIT_COULD_NOT_SCAN}" ]; then
        # The summary must never be able to describe an unscanned component as a
        # success, and "carry on quietly" is a form of describing it as one:
        # main() would print "All builds completed successfully!" right after.
        print_error "One or more components were NOT SCANNED — refusing to report success"
        print_error "Nothing in this run establishes those images are clean"
        return 1
    fi

    # Every component was scanned; at least one failed the caller's policy.
    # A status of 1 is only ever written when FAIL_ON_SECURITY_ISSUES=true, so
    # reaching here means the operator explicitly asked for this to be fatal.
    print_error "Security findings were not tolerated (FAIL_ON_SECURITY_ISSUES=true)"
    return 1
}

# Function to scan only (no build, pull latest and scan)
scan_only() {
    print_info "Running security scan only (no build)..."

    # Derived, not hardcoded. This used to read `backend frontend`, which meant
    # `$0 scan` silently never looked at the docs image even though `$0 all`
    # builds and publishes it (issue #681).
    local components=()
    if [ -f "./scripts/security/security-scan.sh" ]; then
        mapfile -t components < <(./scripts/security/security-scan.sh list-components 2>/dev/null)
    fi
    if [ ${#components[@]} -eq 0 ]; then
        print_error "Could not determine the scannable component list from security-scan.sh"
        return 1
    fi

    # Reuse run_parallel_scans which handles DB updates, parallel pulls, and parallel scans
    run_parallel_scans "${components[@]}"
}
