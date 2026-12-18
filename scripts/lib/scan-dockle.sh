#!/bin/bash
# Sourced by scripts/security/security-scan.sh: the dockle (CIS Docker Benchmark) leg of a scan. Needs
# print_header/print_info/print_success/print_warning, command_exists and OUTPUT_DIR from the caller.

# The dockle image: version and multi-arch index digest, from scripts/lib/scan-tools.pin.
# a moving tag moved under a scan before; a digest cannot.
DOCKLE_IMAGE="$(sed -n 's/^dockle_image=//p' "${SCRIPT_DIR}/lib/scan-tools.pin" | head -n 1)"

# Function to check and install Dockle
check_dockle() {
    if ! command_exists docker; then
        print_warning "Docker not found. Dockle requires Docker to run."
        return 1
    fi

    print_info "Dockle will run via Docker image (no installation needed)"
    return 0
}

# Function to run Dockle on image with all CIS Docker Benchmark checks (optimized - single run)
run_dockle() {
    local image=$1
    local component=$2

    print_header "Running Dockle (CIS Docker Benchmark) on ${image}"

    local output_file="${OUTPUT_DIR}/${component}-dockle.json"
    local abs_output_dir
    abs_output_dir=$(cd "${OUTPUT_DIR}" && pwd)

    # Run Dockle ONCE with JSON output only (faster)
    local dockle_args=(
        --timeout 300s
        --exit-code 1
        --exit-level WARN
        # CIS-DI-0010 (credentials in files or environment variables) false positives, each accepted
        # by name: settings.py is a scipy configuration file, not a credential; KEY_SHA512 is the
        # NGINX package signing key's public fingerprint, not a secret.
        --accept-file settings.py
        --accept-key KEY_SHA512
        # CIS-DI-0005 (enable Docker Content Trust) is a property of how an operator pulls an image,
        # not of the image, and does not apply to every deployment; dockle reports it at INFO level.
        --ignore CIS-DI-0005
        # DKL-DI-0006 (avoid the latest tag) is ignored because the scan runs against the :latest
        # tag of a local build on purpose; production deployments pin a version tag.
        --ignore DKL-DI-0006
        # DKL-DI-0005 ("clear apt-get caches") fails on the python:3.13-slim-trixie base
        # layer, which clears the lists with apt 3's `apt-get dist-clean`; dockle v0.4.15
        # only recognises `rm -rf /var/lib/apt/lists` (goodwithtech/dockle#282, fixed by
        # #293 but unreleased). Our own layers are still checked: hadolint DL3009 is NOT
        # ignored in .hadolint.yaml and fails the pre-commit hook on any of our RUN lines.
        --ignore DKL-DI-0005
        --format json
        --output "/output/${component}-dockle.json"
    )

    if docker run --rm \
        -v /var/run/docker.sock:/var/run/docker.sock \
        -v "${abs_output_dir}:/output" \
        "${DOCKLE_IMAGE}" \
        "${dockle_args[@]}" \
        "${image}"; then
        print_success "Dockle scan completed (see ${output_file})"
        return 0
    else
        print_warning "Dockle found issues (see ${output_file})"
        return 1
    fi
}
