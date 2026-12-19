#!/bin/bash
# Sourced by scripts/security/security-scan.sh: the trivy leg of a scan. Needs print_header/print_info/
# print_success/print_warning/print_error, OUTPUT_DIR, SEVERITY_THRESHOLD, FAIL_ON_FIXABLE_HIGH and
# EXIT_COULD_NOT_SCAN from the caller, and scan_report_count (lib/scan-verdict.sh).

# Each (component, trivy version) scans on its own long-lived cache dir holding the pinned DB
# (lib/scan-db.sh), so parallel scans never contend for trivy's exclusive cache lock and a rescan
# of a rebuilt image re-analyses only the changed layers. A dir whose lock is already held (the
# same key scanned twice at once) falls back to a throwaway dir removed after the scan. The dirs
# are removed by release-tidy.sh --yes.
scan_trivy() {
    local cache keep=false lockfd rc=0 key
    key="$(trivy_cache_key "${2:-image}")"
    if cache="$(trivy_keyed_cache "${key}")" &&
        exec {lockfd}>"${cache}.lock" && flock -n "${lockfd}"; then
        keep=true
    else
        [ -n "${lockfd:-}" ] && exec {lockfd}>&-
        cache="$(trivy_private_cache)" || {
            print_error "no private trivy cache with the pinned DB for $1 - NOT SCANNED, not a pass (run pin-dbs first)"
            return "${EXIT_COULD_NOT_SCAN}"
        }
    fi
    # The Java DB is only linked when the host already holds one; otherwise trivy fetches it into
    # this scan's own cache if (and only if) the image has jars.
    local skip_java=false
    [ -d "${cache}/java-db" ] && skip_java=true
    TRIVY_CACHE_DIR="${cache}" TRIVY_SKIP_DB_UPDATE=true TRIVY_SKIP_JAVA_DB_UPDATE="${skip_java}" \
        scan_trivy_in_cache "$@" || rc=$?
    if ${keep}; then
        exec {lockfd}>&-
    else
        rm -rf "${cache}"
    fi
    return "${rc}"
}

# Function to scan vulnerabilities with Trivy (optimized - single scan, multiple outputs)
scan_trivy_in_cache() {
    local image=$1
    local component=$2

    print_header "Scanning ${image} with Trivy"

    local json_output="${OUTPUT_DIR}/${component}-trivy.json"
    local txt_output="${OUTPUT_DIR}/${component}-trivy.txt"

    # Run Trivy scan ONCE with JSON output, then convert to table.
    #
    # --timeout: Trivy's own default (5m) is comfortably enough for frontend/docs but not
    # for the backend image (~13.8 GB, a large torch/CUDA dependency tree) -- measured
    # "context deadline exceeded" at 5m22s against davidamacey/opentranscribe-backend:v0.5.0,
    # and a from-cold re-run still hadn't finished at 23+ minutes. That failure is SILENT to
    # this function: the JSON write fails, the `trivy convert` fallback below then does its
    # own fresh (and slower, uncached) table-only scan of the same image, which happens to
    # fit under ITS OWN 5m default often enough that the overall scan_trivy() call looks like
    # it succeeded -- while json_output silently keeps whatever it held from the last time
    # the JSON step actually finished (a stale prior release's report, in the case that
    # surfaced this). 45m is deliberately generous: it costs nothing when a scan finishes in
    # seconds (frontend/docs), and a failed release-gate re-run from an insufficient ceiling
    # costs far more wall-clock than a longer wait on the one image that needs it.
    # --skip-dirs: yt-dlp bundles ~10 site extractors (adultswim, aenetworks,
    # blackboardcollaborate, cloudflarestream, espn, go, nbc, shahid, tbs, vice) that embed
    # public, site-issued API credentials/JWTs/example URLs as class constants and `_TESTS`
    # fixtures -- required for the extractor to authenticate exactly as that site's own
    # official web/mobile client does, not a leaked secret of ours. Confirmed by inspecting
    # several: JWT/API-key constants used as documented client credentials, plus
    # `'only_matching': True` test-fixture URLs that are asserted against a regex, never
    # fetched. This does not affect vulnerability detection for the yt-dlp package itself,
    # which Trivy resolves from installed-package metadata, not by walking this directory.
    #
    # Both reports are deleted first and a failed scan returns COULD NOT SCAN: this function runs
    # as the left side of `|| rc=$?`, where `set -e` is inert, so an unchecked failure here fell
    # through to read the PREVIOUS run's report and passed an image trivy never examined (E-6).
    rm -f "${json_output}" "${txt_output}"
    if ! trivy image \
        --severity "${SEVERITY_THRESHOLD},HIGH,CRITICAL" \
        --format json \
        --output "${json_output}" \
        --timeout 45m \
        --skip-dirs '**/yt_dlp/extractor' \
        --quiet \
        "${image}"; then
        print_error "trivy failed on ${image} - NOT SCANNED, not a pass"
        return "${EXIT_COULD_NOT_SCAN}"
    fi

    # Generate table format from JSON (faster than re-scanning). The table is a convenience
    # copy; the verdict below is read from the JSON, so its absence does not void the scan.
    trivy convert --format table --output "${txt_output}" "${json_output}" 2>/dev/null ||
        trivy image --severity "${SEVERITY_THRESHOLD},HIGH,CRITICAL" --format table --timeout 45m \
            --skip-dirs '**/yt_dlp/extractor' --output "${txt_output}" "${image}" ||
        print_warning "Could not write the trivy table report ${txt_output}; the JSON report stands"

    print_success "Trivy reports generated:"
    print_info "  - JSON: ${json_output}"
    print_info "  - Text: ${txt_output}"

    # The gate (ruling R2): HIGH and CRITICAL findings that have a published fix. The report keeps
    # every finding; only the verdict ignores the unfixed ones, the same cut as
    # `trivy --ignore-unfixed` (a finding with no FixedVersion).
    # https://trivy.dev/docs/latest/guide/configuration/filtering/
    local gate_count total_count
    local shape='type == "object" and has("SchemaVersion") and has("ArtifactName")'
    gate_count=$(scan_report_count "${json_output}" "${shape}" \
        '[.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL" or .Severity == "HIGH") | select((.FixedVersion // "") != "")] | length') ||
        return "${EXIT_COULD_NOT_SCAN}"
    total_count=$(scan_report_count "${json_output}" "${shape}" \
        '[.Results[]?.Vulnerabilities[]? | select(.Severity == "CRITICAL" or .Severity == "HIGH")] | length') ||
        return "${EXIT_COULD_NOT_SCAN}"

    print_info "Found ${total_count} HIGH/CRITICAL vulnerabilities, ${gate_count} of them with a published fix"

    if [ "${FAIL_ON_FIXABLE_HIGH}" = "true" ] && [ "${gate_count}" -gt 0 ]; then
        print_error "HIGH/CRITICAL vulnerabilities with a published fix found - scan failed"
        return 1
    fi

    return 0
}
