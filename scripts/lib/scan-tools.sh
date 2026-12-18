#!/bin/bash
# Sourced by scripts/security/security-scan.sh: install the scanners at the versions pinned in
# scripts/lib/scan-tools.pin, each checked against its SHA-256 before it is installed. Needs
# print_info/print_warning/print_error/print_success and command_exists from the caller and
# SCRIPT_DIR set to scripts/.
#
# Nothing here pipes an installer from a branch into a shell, and nothing asks for "latest": a tool
# found on PATH at another version is refused, not trusted (SCAN_TOOLS_ALLOW_OTHER_VERSION=true
# lets a developer scan with it anyway, and says so).

SCAN_TOOLS_PIN="${SCAN_TOOLS_PIN:-${SCRIPT_DIR}/lib/scan-tools.pin}"
SCAN_TOOLS_BIN="${SCAN_TOOLS_BIN:-/usr/local/bin}"

scan_tool_pin() { sed -n "s/^$1=//p" "${SCAN_TOOLS_PIN}" | head -n 1; }

# scan_tool_arch -> amd64 | arm64, or return 1
scan_tool_arch() {
    case "$(uname -m)" in
        x86_64 | amd64) echo amd64 ;;
        aarch64 | arm64) echo arm64 ;;
        *) return 1 ;;
    esac
}

# scan_tool_installed_version TOOL -> the bare version the installed tool reports
scan_tool_installed_version() {
    case "$1" in
        trivy) trivy --version | sed -n '1s/^Version: *//p' ;;
        grype) grype version | sed -n 's/^Version: *//p' | head -n 1 ;;
        syft) syft version | sed -n 's/^Version: *//p' | head -n 1 ;;
        hadolint) hadolint --version | sed -E 's/.* v?([0-9]+\.[0-9]+\.[0-9]+).*/\1/' ;;
    esac
}

# scan_tool_url TOOL VERSION ARCH -> the release asset URL
scan_tool_url() {
    local tool=$1 version=$2 arch=$3
    case "${tool}" in
        trivy)
            local t_arch=64bit
            [ "${arch}" = arm64 ] && t_arch=ARM64
            echo "https://github.com/aquasecurity/trivy/releases/download/v${version}/trivy_${version}_Linux-${t_arch}.tar.gz"
            ;;
        grype | syft)
            echo "https://github.com/anchore/${tool}/releases/download/v${version}/${tool}_${version}_linux_${arch}.tar.gz"
            ;;
        hadolint)
            local h_arch=x86_64
            [ "${arch}" = arm64 ] && h_arch=arm64
            echo "https://github.com/hadolint/hadolint/releases/download/v${version}/hadolint-linux-${h_arch}"
            ;;
    esac
}

# scan_tool_install TOOL: present at the pinned version -> done; present at another version ->
# refused; absent -> downloaded, SHA-256 checked, installed into SCAN_TOOLS_BIN (Linux only).
scan_tool_install() {
    local tool=$1 version expected arch url tmp actual have
    version="$(scan_tool_pin "${tool}_version")"
    [ -n "${version}" ] || {
        print_error "no ${tool}_version in ${SCAN_TOOLS_PIN}"
        return 1
    }
    if command_exists "${tool}"; then
        have="$(scan_tool_installed_version "${tool}")"
        if [ "${have}" = "${version}" ]; then
            print_info "${tool} ${version} already installed (pinned)"
            return 0
        fi
        if [ "${SCAN_TOOLS_ALLOW_OTHER_VERSION:-false}" = "true" ]; then
            print_warning "${tool} is ${have}, the pin is ${version}: scanning with it anyway (SCAN_TOOLS_ALLOW_OTHER_VERSION)"
            return 0
        fi
        print_error "${tool} is ${have} but ${SCAN_TOOLS_PIN} pins ${version}: a scan by another version is not comparable evidence. Install the pinned one or bump the pin."
        return 1
    fi
    if [ "$(uname -s)" != Linux ] || ! arch="$(scan_tool_arch)"; then
        print_error "${tool} ${version} is not installed and can be installed only on Linux amd64/arm64: install ${version} yourself"
        return 1
    fi
    expected="$(scan_tool_pin "${tool}_sha256_linux_${arch}")"
    [ -n "${expected}" ] || {
        print_error "no ${tool}_sha256_linux_${arch} in ${SCAN_TOOLS_PIN}"
        return 1
    }
    url="$(scan_tool_url "${tool}" "${version}" "${arch}")"
    tmp="$(mktemp -d)"
    print_warning "${tool} not found. Installing ${version} from ${url}"
    if ! curl -sSfL --retry 3 --max-time 600 -o "${tmp}/asset" "${url}"; then
        print_error "download failed: ${url}"
        rm -rf "${tmp}"
        return 1
    fi
    actual="$(sha256sum "${tmp}/asset")"
    actual="${actual%% *}"
    if [ "${actual}" != "${expected}" ]; then
        print_error "checksum mismatch for ${tool} ${version}: expected ${expected}, got ${actual}; refusing to install"
        rm -rf "${tmp}"
        return 1
    fi
    if [ "${tool}" = hadolint ]; then
        install -m 0755 "${tmp}/asset" "${SCAN_TOOLS_BIN}/hadolint"
    else
        tar -xzf "${tmp}/asset" -C "${tmp}" "${tool}" &&
            install -m 0755 "${tmp}/${tool}" "${SCAN_TOOLS_BIN}/${tool}"
    fi
    local rc=$?
    rm -rf "${tmp}"
    [ "${rc}" -eq 0 ] && print_success "${tool} ${version} installed (sha256 verified)"
    return "${rc}"
}

install_trivy() { scan_tool_install trivy; }
install_grype() { scan_tool_install grype; }
install_syft() { scan_tool_install syft; }
install_hadolint() { scan_tool_install hadolint; }
