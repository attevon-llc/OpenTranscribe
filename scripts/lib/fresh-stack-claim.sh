#!/bin/bash
# OpenTranscribe: which fresh stacks belong to one pipeline run.
#
# The release test refuses to start beside a stack it does not own (a rival would share its ports,
# cards and data). Every stack a pipeline leg starts therefore records a claim: a file holding the
# run id (OT_PIPELINE_RUN_ID, exported by the pipeline runner). Sourced by scripts/release/fresh-stack-lib.sh
# (the release test and its shards) and by scripts/test/smoke-on-built.sh (the smoke legs 2b to 2e, llm).
#
# Library only: sourcing it runs nothing. REPO_ROOT, when set by the caller, locates the claims dir.

# Sibling stacks of one pipeline run (OT_PIPELINE_RUN_ID, exported by the pipeline runner and by
# 60-test.sh for its shards). A stack is a sibling only when its claim file holds this run's id:
# identity, not a name pattern, so a stack of another run or a leftover is still a competitor.
#   FRESH_STACK_CLAIMS_DIR  default <repo>/.release/.fresh-claims (git-ignored)
fresh_stack_claims_dir() {
    echo "${FRESH_STACK_CLAIMS_DIR:-${REPO_ROOT:-.}/.release/.fresh-claims}"
}

# fresh_stack_claim <name>: record that this run owns otfresh-<name> (no-op without a run id).
fresh_stack_claim() {
    [[ -n "${OT_PIPELINE_RUN_ID:-}" ]] || return 0
    mkdir -p "$(fresh_stack_claims_dir)" &&
        printf '%s\n' "$OT_PIPELINE_RUN_ID" >"$(fresh_stack_claims_dir)/otfresh-$1.run-id"
}

fresh_stack_unclaim() {
    rm -f "$(fresh_stack_claims_dir)/otfresh-$1.run-id"
}

# fresh_stack_is_sibling <project>: 0 when <project>'s claim holds this run's OT_PIPELINE_RUN_ID.
fresh_stack_is_sibling() {
    local claim
    [[ -n "${OT_PIPELINE_RUN_ID:-}" ]] || return 1
    claim="$(fresh_stack_claims_dir)/$1.run-id"
    [[ -f "$claim" && "$(head -n1 "$claim")" == "$OT_PIPELINE_RUN_ID" ]]
}
