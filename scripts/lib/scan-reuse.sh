#!/bin/bash
# Sourced by scripts/security/security-scan.sh: when an earlier scan verdict may be reused instead of
# re-scanning, and the fingerprint of the scan policy that decides it. Needs SCRIPT_DIR set to
# scripts/, OUTPUT_DIR, SEVERITY_THRESHOLD, FAIL_ON_FIXABLE_HIGH and the print_* helpers.
#
# Before this, reuse compared only the image digest, SEVERITY_THRESHOLD and FAIL_ON_FIXABLE_HIGH.
# Changing a dockle --ignore, a VEX document or the hadolint config left digest-identical legs
# on their old verdict: the v0.7.0 scan reused a lite-arm64 dockle FATAL that the new ignore
# had already cleared on every re-scanned leg.

# Files whose content is scan policy: this script family, the dockle/grype legs, the VEX
# documents grype applies, and the hadolint config.
scan_policy_files() {
    local root="${SCRIPT_DIR}/.."
    local f
    for f in "${SCRIPT_DIR}/security/security-scan.sh" "${SCRIPT_DIR}"/lib/scan-*.sh \
        "${root}"/security/vex/*.openvex.json "${root}/.hadolint.yaml"; do
        [ -f "${f}" ] && printf '%s\n' "${f}"
    done
}

# sha256 over the policy files' names and contents, in a stable order. Prints nothing and
# fails if sha256sum is missing, so a caller compares against an empty string and re-scans.
scan_policy_sha() {
    command -v sha256sum >/dev/null 2>&1 || return 1
    local files
    files=$(scan_policy_files | LC_ALL=C sort) || return 1
    [ -n "${files}" ] || return 1
    local f
    while IFS= read -r f; do
        printf '%s\n' "${f#"${SCRIPT_DIR}"/}"
        sha256sum <"${f}"
    done <<<"${files}" | sha256sum | cut -d' ' -f1
}

# Digest-equality scan reuse (issue #937).
#
# THE PROBLEM: 50-scan.sh scans every declared leg BEFORE publish and writes
# ${label}-trivy.json. docker-build-push.sh's post-push run_security_scan then scans
# AGAIN, unconditionally, against the tag it just pushed -- roughly 25 minutes of the
# v0.5.0 publish spent re-measuring content already measured 07:10-07:18 the same
# morning.
#
# THE FIX IS NOT "skip if unchanged" as a heuristic -- it is a digest equality check,
# which is a STRONGER claim than a second scan, not a weaker one: nothing before this
# proved the image that got PUSHED is the image that got SCANNED (both stages merely
# said "v0.5.0"). Comparing Metadata.ImageID (Trivy already records the local image's
# config digest there) to the digest of the image about to be scanned now closes that
# gap.
#
# Reads two files:
#   ${label}-trivy.json         -- already written by every scan_component() run;
#                                   Metadata.ImageID is the digest to compare
#   ${label}-scan-verdict.json  -- written by scan_component() below; carries the
#                                   VERDICT (exit code) and the POLICY that produced it:
#                                   severity threshold, fail-on-fixable-high and policy_sha
#                                   (scan_policy_sha above: dockle/grype args, VEX, hadolint)
#
# Echoes the verdict's exit code and returns 0 when reuse is valid. Returns 1 (nothing
# echoed) whenever it is not -- missing report, missing verdict, unreadable JSON,
# unresolvable local digest, a digest MISMATCH (logged loudly: that means the build was
# not reproducible between stages, which is itself a finding), or a changed scan
# policy. Absence is never equality.
scan_try_reuse_report() {
    local label="$1" image="$2"
    local trivy_json="${OUTPUT_DIR}/${label}-trivy.json"
    local verdict_json="${OUTPUT_DIR}/${label}-scan-verdict.json"

    # Every print_* below is redirected to stderr, deliberately: the caller captures
    # this function's STDOUT via `$(...)` to get the echoed exit code on a reuse, and
    # print_info/print_warning/print_success all write to stdout by design (every other
    # call site in this file wants that). Without the redirect, a diagnostic message
    # would land IN the captured exit code string.
    if [ ! -f "${trivy_json}" ]; then
        print_info "${label}: no prior trivy report to compare against -- scanning" >&2
        return 1
    fi
    if [ ! -f "${verdict_json}" ]; then
        print_info "${label}: no prior scan verdict recorded -- scanning" >&2
        return 1
    fi

    local local_digest
    local_digest=$(docker image inspect "${image}" --format '{{.Id}}' 2>/dev/null) || true
    if [ -z "${local_digest}" ]; then
        print_warning "${label}: could not resolve the local image digest -- scanning" >&2
        return 1
    fi

    local report_digest verdict_severity verdict_fail_high verdict_exit
    report_digest=$(jq -r '.Metadata.ImageID // empty' "${trivy_json}" 2>/dev/null) || report_digest=""
    verdict_severity=$(jq -r '.severity_threshold // empty' "${verdict_json}" 2>/dev/null) || verdict_severity=""
    verdict_fail_high=$(jq -r '.fail_on_fixable_high // empty' "${verdict_json}" 2>/dev/null) || verdict_fail_high=""
    verdict_exit=$(jq -r '.exit_code // empty' "${verdict_json}" 2>/dev/null) || verdict_exit=""

    if [ -z "${report_digest}" ]; then
        print_warning "${label}: existing trivy report has no Metadata.ImageID -- scanning" >&2
        return 1
    fi
    if [ -z "${verdict_exit}" ]; then
        print_warning "${label}: existing verdict has no recorded exit_code -- scanning" >&2
        return 1
    fi
    if [ "${local_digest}" != "${report_digest}" ]; then
        print_warning "${label}: image digest changed since the last scan (${report_digest} -> ${local_digest}) -- the build was NOT reproducible between stages -- scanning" >&2
        return 1
    fi
    if [ "${verdict_severity}" != "${SEVERITY_THRESHOLD}" ] || [ "${verdict_fail_high}" != "${FAIL_ON_FIXABLE_HIGH}" ]; then
        print_warning "${label}: scan policy changed since the last scan (severity ${verdict_severity} -> ${SEVERITY_THRESHOLD}, fail-on-fixable-high ${verdict_fail_high} -> ${FAIL_ON_FIXABLE_HIGH}) -- scanning" >&2
        return 1
    fi
    local policy_sha verdict_policy
    policy_sha=$(scan_policy_sha) || policy_sha=""
    verdict_policy=$(jq -r '.policy_sha // empty' "${verdict_json}" 2>/dev/null) || verdict_policy=""
    if [ -z "${policy_sha}" ] || [ "${verdict_policy}" != "${policy_sha}" ]; then
        print_warning "${label}: scan policy changed since the last scan (policy_sha ${verdict_policy:-none} -> ${policy_sha:-none}) -- scanning" >&2
        return 1
    fi

    print_success "${label}: digest unchanged (${local_digest}) and scan policy unchanged -- reusing the existing report instead of re-scanning" >&2
    echo "${verdict_exit}"
    return 0
}
