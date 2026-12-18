#!/bin/bash
# Sourced by scripts/security/security-scan.sh: the grype leg of a scan, with the OpenVEX documents it
# applies. Needs print_header/print_info/print_success/print_error, OUTPUT_DIR and FAIL_ON_FIXABLE_HIGH
# from the caller, EXIT_COULD_NOT_SCAN and scan_report_count (lib/scan-verdict.sh), and SCRIPT_DIR set to scripts/.

# OpenVEX documents grype applies with `--vex` (every *.openvex.json here). Each one records a
# finding that a scanner's version range cannot see is fixed, with its evidence, e.g. FFmpeg CVEs
# backported to the release we build. grype moves a matched `fixed`/`not_affected` finding to
# `ignoredMatches`, so the JSON report still shows it. Trivy reads no VEX here.
VEX_DIR="${SCRIPT_DIR}/../security/vex"

# Comma-joined paths of the OpenVEX documents (grype's `--vex` list form); fails if there are none,
# so a moved or deleted directory cannot silently turn the VEX off, and fails if a statement
# accepts a finding without a justification (lib/scan_vex.py: OpenVEX `justification` + a written
# impact_statement), so an unexplained entry cannot hide a finding.
grype_vex_documents() {
    local docs=("${VEX_DIR}"/*.openvex.json)
    [ -f "${docs[0]}" ] || return 1
    python3 -I "${SCRIPT_DIR}/lib/scan_vex.py" "${docs[@]}" >&2 || return 1
    local IFS=,
    echo "${docs[*]}"
}

scan_grype() {
    local image=$1
    local component=$2
    local sbom_file=$3

    print_header "Scanning with Grype"

    local json_output="${OUTPUT_DIR}/${component}-grype.json"
    local txt_output="${OUTPUT_DIR}/${component}-grype.txt"
    local vex
    if ! vex="$(grype_vex_documents)"; then
        print_error "No OpenVEX documents in ${VEX_DIR} - refusing to scan without them"
        return "${EXIT_COULD_NOT_SCAN}"
    fi

    # The report is deleted first and a failed grype returns COULD NOT SCAN: this runs as the left
    # side of `|| rc=$?`, where `set -e` is inert, so an unchecked failure read the PREVIOUS run's
    # report and passed an image grype never examined (E-6).
    rm -f "${json_output}" "${txt_output}"
    local target="${image}"
    if [ -n "${sbom_file}" ] && [ -f "${sbom_file}" ]; then
        print_info "Scanning from SBOM for faster results..."
        target="sbom:${sbom_file}"
    fi
    if ! grype "${target}" --vex "${vex}" --output json --file "${json_output}"; then
        print_error "grype failed on ${image} - NOT SCANNED, not a pass"
        return "${EXIT_COULD_NOT_SCAN}"
    fi
    # The table is a convenience copy of the same scan; the verdict is read from the JSON.
    grype "${target}" --vex "${vex}" --output table | tee "${txt_output}" ||
        print_warning "Could not write the grype table report ${txt_output}; the JSON report stands"

    print_success "Grype reports generated:"
    print_info "  - JSON: ${json_output}"
    print_info "  - Text: ${txt_output}"

    # The gate (ruling R2): HIGH and CRITICAL findings that have a published fix, the set
    # `grype --only-fixed` keeps (fix.state "fixed"). The report keeps every finding.
    local gate_count total_count
    local shape='type == "object" and (.matches | type == "array")'
    gate_count=$(scan_report_count "${json_output}" "${shape}" \
        '[.matches[]? | select(.vulnerability.severity == "Critical" or .vulnerability.severity == "High") | select(.vulnerability.fix.state == "fixed")] | length') ||
        return "${EXIT_COULD_NOT_SCAN}"
    total_count=$(scan_report_count "${json_output}" "${shape}" \
        '[.matches[]? | select(.vulnerability.severity == "Critical" or .vulnerability.severity == "High")] | length') ||
        return "${EXIT_COULD_NOT_SCAN}"

    print_info "Found ${total_count} High/Critical vulnerabilities, ${gate_count} of them with a published fix"

    if [ "${FAIL_ON_FIXABLE_HIGH}" = "true" ] && [ "${gate_count}" -gt 0 ]; then
        print_error "High/Critical vulnerabilities with a published fix found - scan failed"
        return 1
    fi

    return 0
}
