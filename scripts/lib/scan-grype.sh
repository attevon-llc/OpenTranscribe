#!/bin/bash
# Sourced by scripts/security-scan.sh: the grype leg of a scan, with the OpenVEX documents it
# applies. Needs print_header/print_info/print_success/print_error, OUTPUT_DIR and FAIL_ON_CRITICAL
# from the caller, and SCRIPT_DIR set to scripts/.

# OpenVEX documents grype applies with `--vex` (every *.openvex.json here). Each one records a
# finding that a scanner's version range cannot see is fixed, with its evidence, e.g. FFmpeg CVEs
# backported to the release we build. grype moves a matched `fixed`/`not_affected` finding to
# `ignoredMatches`, so the JSON report still shows it. Trivy reads no VEX here.
VEX_DIR="${SCRIPT_DIR}/../security/vex"

# Comma-joined paths of the OpenVEX documents (grype's `--vex` list form); fails if there are none,
# so a moved or deleted directory cannot silently turn the VEX off.
grype_vex_documents() {
    local docs=("${VEX_DIR}"/*.openvex.json)
    [ -f "${docs[0]}" ] || return 1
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
        return 1
    fi

    # Scan from SBOM for speed
    if [ -n "${sbom_file}" ] && [ -f "${sbom_file}" ]; then
        print_info "Scanning from SBOM for faster results..."
        grype "sbom:${sbom_file}" \
            --vex "${vex}" \
            --output json \
            --file "${json_output}"

        grype "sbom:${sbom_file}" \
            --vex "${vex}" \
            --output table \
            | tee "${txt_output}"
    else
        # Scan image directly
        grype "${image}" \
            --vex "${vex}" \
            --output json \
            --file "${json_output}"

        grype "${image}" \
            --vex "${vex}" \
            --output table \
            | tee "${txt_output}"
    fi

    print_success "Grype reports generated:"
    print_info "  - JSON: ${json_output}"
    print_info "  - Text: ${txt_output}"

    # Check for CRITICAL vulnerabilities
    local critical_count
    local high_count
    critical_count=$(jq '[.matches[]? | select(.vulnerability.severity == "Critical")] | length' "${json_output}")
    high_count=$(jq '[.matches[]? | select(.vulnerability.severity == "High")] | length' "${json_output}")

    print_info "Found ${critical_count} Critical and ${high_count} High severity vulnerabilities"

    if [ "${FAIL_ON_CRITICAL}" = "true" ] && [ "${critical_count}" -gt 0 ]; then
        print_error "CRITICAL vulnerabilities found - scan failed"
        return 1
    fi

    return 0
}
