#!/bin/bash
# The ONE definition of where release-test runs live. Sourced by guardrails.sh and by every
# scenario script before it derives TEST_ROOT, so the default and the cleanup allowlist can
# never disagree.
#
# OT_TEST_RUNS_DIR   root of all scenario roots and the shared model cache (absolute path).
#                    Default: <main checkout>/.test-runs (git-ignored). It lives INSIDE the repo
#                    folder, not at the top of a drive, and so on the same filesystem as the
#                    checkout's `models/`: the shared model cache hard-links the pinned weights
#                    from there (lib/model-cache.sh), which only works within one filesystem.
# OT_SHARED_MODEL_CACHE  warm model cache shared between scenarios (default: under the root).

if [[ -z "${OT_TEST_RUNS_DIR:-}" ]]; then
    # shellcheck source=main-checkout.sh
    source "$(dirname "${BASH_SOURCE[0]}")/main-checkout.sh"
    OT_TEST_RUNS_DIR="$(ot_main_checkout_root "$(dirname "${BASH_SOURCE[0]}")")/.test-runs"
fi
OT_SHARED_MODEL_CACHE="${OT_SHARED_MODEL_CACHE:-$OT_TEST_RUNS_DIR/.shared-model-cache}"

# The cleanup allowlist is this directory plus "/*": an empty, relative or root value would turn
# it into a pattern that matches everything, so refuse those here rather than downstream.
case "$OT_TEST_RUNS_DIR" in
    /?*) ;;
    *)
        echo "OT_TEST_RUNS_DIR must be an absolute path other than /, got '$OT_TEST_RUNS_DIR'" >&2
        # shellcheck disable=SC2317 # the sourced-or-run idiom: `return` works when sourced, `exit` when run, and ShellCheck reads the `exit` as unreachable
        return 1 2>/dev/null || exit 1
        ;;
esac
OT_TEST_RUNS_DIR="${OT_TEST_RUNS_DIR%/}"
export OT_TEST_RUNS_DIR OT_SHARED_MODEL_CACHE
