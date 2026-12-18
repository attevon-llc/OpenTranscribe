#!/bin/bash
# Sourced by scripts/bench/fetch-rag-eval-data.sh: dataset selection (--only), the tier gate and the licence listing.
# Needs the caller's colours, DATA_DIR and option flags; defines functions only.

selected() { [[ -z "$ONLY" || "$ONLY" == "$1" ]]; }
field() { echo "${META["$1.$2"]}"; }
# A missing metadata field used to abort under `set -u` with only
# "MLMETA[$1.$2]: unbound variable" — no key, no field name, printed mid-run from
# whichever of the four manifest writers touched it. Name the gap instead: the
# writers legitimately probe optional fields, so an absent one is empty, not fatal.
mlfield() {
    if [[ -v "MLMETA[$1.$2]" ]]; then
        echo "${MLMETA["$1.$2"]}"
    else
        [[ -n "${RAG_EVAL_DEBUG_META:-}" ]] && echo "meta: $1 has no $2" >&2
        echo ""
    fi
}

# True when --only names a multilingual key. Used to leave the shared top-level
# MANIFEST.tsv alone when this run only touched multilingual/ — that file is
# generated from the DATASETS table and is not this block's to rewrite.
ml_only() {
    [[ -z "$ONLY" ]] && return 1
    for k in "${ML_DATASETS[@]}"; do [[ "$k" == "$ONLY" ]] && return 0; done
    return 1
}
ml_any_selected() {
    for k in "${ML_DATASETS[@]}"; do selected "$k" && return 0; done
    return 1
}

# Same idea for the retrieval-benchmark group: --only locov1 must not rewrite the
# top-level MANIFEST.tsv, which describes the archive corpora.
rb_only() {
    [[ -z "$ONLY" ]] && return 1
    for k in "${RB_DATASETS[@]}"; do [[ "$k" == "$ONLY" ]] && return 0; done
    return 1
}
rb_any_selected() {
    for k in "${RB_DATASETS[@]}"; do selected "$k" && return 0; done
    return 1
}

# ...and for the BEIR general-IR slice (issue #403). Fourth time, same reason:
# --only beir-scifact must not rewrite a manifest it did not touch.
beir_only() {
    [[ -z "$ONLY" ]] && return 1
    for k in "${BEIR_DATASETS[@]}"; do [[ "$k" == "$ONLY" ]] && return 0; done
    return 1
}
beir_any_selected() {
    for k in "${BEIR_DATASETS[@]}"; do selected "$k" && return 0; done
    return 1
}

# Tier gate shared by both tables. Tier B is fetchable, but only deliberately.
tier_blocked() {
    # tier_blocked <tier> -> 0 when this run must NOT fetch it
    [[ "$1" != "A" ]] && ! $ACCEPT_NC && ! $VERIFY_ONLY
}

# --- Licence guard -----------------------------------------------------------
print_licenses() {
    echo -e "${BLUE}================================================================${NC}"
    echo -e "${BLUE}  RAG eval corpora — licences you are accepting${NC}"
    echo -e "${BLUE}================================================================${NC}"
    for key in "${DATASETS[@]}"; do
        selected "$key" || continue
        tier="$(field "$key" TIER)"
        if [[ "$tier" == "A" ]]; then
            tcol="${GREEN}Tier A — publishable${NC}"
        else tcol="${RED}Tier B — LOCAL USE ONLY, never publish a derived metric${NC}"; fi
        echo -e "${YELLOW}[$key]${NC} $(field "$key" NAME)"
        echo -e "    Tier    : $tcol"
        echo -e "    Licence : $(field "$key" LICENSE)"
        echo -e "    Terms   : $(field "$key" LICENSE_URL)"
        echo -e "    Source  : $(field "$key" URL)"
        echo -e "    Note    : $(field "$key" NOTE)"
        echo ""
    done
    for key in "${ML_DATASETS[@]}" "${RB_DATASETS[@]}" "${BEIR_DATASETS[@]}" "${MP_DATASETS[@]}"; do
        selected "$key" || continue
        tier="$(mlfield "$key" TIER)"
        if [[ "$tier" == "A" ]]; then
            tcol="${GREEN}Tier A — publishable${NC}"
        else tcol="${RED}Tier B — LOCAL USE ONLY, never publish a derived metric${NC}"; fi
        echo -e "${YELLOW}[$key]${NC} $(mlfield "$key" NAME)"
        echo -e "    Tier    : $tcol"
        echo -e "    Licence : $(mlfield "$key" LICENSE)"
        echo -e "    Terms   : $(mlfield "$key" LICENSE_URL)"
        echo -e "    Source  : $(mlfield "$key" SOURCE)"
        echo -e "    Note    : $(mlfield "$key" NOTE)"
        echo ""
    done
    echo -e "${YELLOW}All of these are third-party data. They live under ${DATA_DIR}"
    echo -e "and must NEVER be committed to this repository.${NC}"
    echo ""
}
