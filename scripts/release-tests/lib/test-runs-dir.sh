#!/bin/bash
# The ONE definition of where release-test runs live. Sourced by guardrails.sh and by every
# scenario script before it derives TEST_ROOT, so the default and the cleanup allowlist can
# never disagree.
#
# OT_TEST_RUNS_DIR   root of all scenario roots and the shared model cache (absolute path).
#                    Default: ${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-runs. Run data
#                    and downloaded model weights are regenerable, which is what the XDG Base
#                    Directory spec's $XDG_CACHE_HOME is for (state dir is for data worth
#                    keeping); test media already defaults beside it.
# OT_SHARED_MODEL_CACHE  warm model cache shared between scenarios (default: under the root).

OT_TEST_RUNS_DIR="${OT_TEST_RUNS_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/opentranscribe/test-runs}"
OT_SHARED_MODEL_CACHE="${OT_SHARED_MODEL_CACHE:-$OT_TEST_RUNS_DIR/.shared-model-cache}"

# The cleanup allowlist is this directory plus "/*": an empty, relative or root value would turn
# it into a pattern that matches everything, so refuse those here rather than downstream.
case "$OT_TEST_RUNS_DIR" in
    /?*) ;;
    *)
        echo "OT_TEST_RUNS_DIR must be an absolute path other than /, got '$OT_TEST_RUNS_DIR'" >&2
        return 1 2>/dev/null || exit 1
        ;;
esac
OT_TEST_RUNS_DIR="${OT_TEST_RUNS_DIR%/}"
export OT_TEST_RUNS_DIR OT_SHARED_MODEL_CACHE
