#!/bin/bash
# Sourced by scripts/security/security-scan.sh and scripts/lib/scan-grype.sh: read a vulnerability count
# out of a scanner's JSON report, or say that the report cannot be trusted.
#
# Needs the print_* helpers and EXIT_COULD_NOT_SCAN from the caller.
#
# Why a helper and not an inline `jq`: every scanner call site used to read
# `count=$(jq ... "${report}")` and then `[ "${count}" -gt 0 ]`. With a report that is missing,
# empty or left over from an earlier run, jq printed nothing (or the OLD count), the test read
# false, and the function returned 0 -- an image the scanner never examined passed (E-6,
# issue #795). A count is only a verdict when the file is a report of the shape the scanner
# writes, so that is checked before the number is believed.

# scan_report_count REPORT SHAPE_FILTER COUNT_FILTER
#   REPORT         the scanner's JSON output
#   SHAPE_FILTER   a jq predicate that is true only for a report this scanner wrote
#   COUNT_FILTER   a jq expression that yields the integer to read
# Echoes the integer. Returns EXIT_COULD_NOT_SCAN, printing why on stderr, when the report is
# absent, empty, of the wrong shape, or the count is not a non-negative integer.
scan_report_count() {
    local report=$1 shape=$2 filter=$3 count
    if [ ! -s "${report}" ]; then
        print_error "${report} is missing or empty - the scanner wrote no report" >&2
        return "${EXIT_COULD_NOT_SCAN}"
    fi
    if ! jq -e "${shape}" "${report}" >/dev/null 2>&1; then
        print_error "${report} is not a report this scanner writes" >&2
        return "${EXIT_COULD_NOT_SCAN}"
    fi
    if ! count=$(jq "${filter}" "${report}" 2>/dev/null) || [[ ! "${count}" =~ ^[0-9]+$ ]]; then
        print_error "${report}: could not read a vulnerability count" >&2
        return "${EXIT_COULD_NOT_SCAN}"
    fi
    printf '%s\n' "${count}"
}
