#!/bin/bash
# Sourced by scripts/fetch-rag-eval-data.sh: the model-parity group (plan
# docs/design/v080_rust_full_pipeline_plan.md section 5.2). Whole-document text datasets that
# score the text models (toxicity, PII) against their Python oracles; land under
# <root>/model-parity/. Fifth array, fifth generated manifest, same reason as the others.
#
# Each arm pins a dataset commit and only the files the parity sets read (test splits), so the
# pinned manifests (scripts/rag-eval-manifests/<key>.tsv, sha256 = the Hub's LFS oid) are a few
# files long. The licence statements below were read from the dataset cards on 2026-12-05:
#
#   civil-comments  google/civil_comments, CC0-1.0.
#   nemotron-pii    nvidia/Nemotron-PII, CC BY 4.0. The artefact ships no LICENSE file; its card's
#                   "License/Terms of Use" section states CC BY 4.0 and "ready for commercial use".
#   textdetox       textdetox/multilingual_toxicity_dataset, openrail++ (use-restricted, so Tier B:
#                   local validation only, no published number).
#
# It defines MP_DATASETS and extends MLMETA, and fetches nothing itself.

# shellcheck disable=SC2034  # read by scripts/fetch-rag-eval-data.sh, which sources this file
MP_DATASETS=(civil-comments nemotron-pii textdetox)

MLMETA+=(
    ["civil-comments.TIER"]="A"
    ["civil-comments.NAME"]="civil_comments test split (Jigsaw, 97,320 comments)"
    ["civil-comments.LICENSE"]="CC0 1.0 (dataset card google/civil_comments)"
    ["civil-comments.LICENSE_URL"]="https://huggingface.co/datasets/google/civil_comments"
    ["civil-comments.HOMEPAGE"]="https://huggingface.co/datasets/google/civil_comments"
    ["civil-comments.SOURCE"]="hf:google/civil_comments@f2970eb3a55777454c94069077cc8d9b5866312d"
    ["civil-comments.INCLUDE"]="^data/test-"
    ["civil-comments.EXCLUDE"]="^\$"
    ["civil-comments.SUBDIR"]="model-parity/civil-comments"
    ["civil-comments.NOTE"]="Source of the TOX-1k parity set: 1,000 seeded comments scored by toxic-bert
              and its Rust port. Only the test split (21 MB) is fetched."

    ["nemotron-pii.TIER"]="A"
    ["nemotron-pii.NAME"]="NVIDIA Nemotron-PII test split (synthetic, 50,000 documents)"
    ["nemotron-pii.LICENSE"]="CC BY 4.0 (stated on the dataset card; the artefact has no LICENSE file)"
    ["nemotron-pii.LICENSE_URL"]="https://huggingface.co/datasets/nvidia/Nemotron-PII"
    ["nemotron-pii.HOMEPAGE"]="https://huggingface.co/datasets/nvidia/Nemotron-PII"
    ["nemotron-pii.SOURCE"]="hf:nvidia/Nemotron-PII@b70ffaf5ff39e079776134c5bf4381f00a9fd1ed"
    ["nemotron-pii.INCLUDE"]="^data/test-"
    ["nemotron-pii.EXCLUDE"]="^\$"
    ["nemotron-pii.SUBDIR"]="model-parity/nemotron-pii"
    ["nemotron-pii.NOTE"]="Source of the NEMO-500 parity set (500 seeded documents with gold spans) for
              the Presidio port. Attribution required (CC BY 4.0): NVIDIA, Nemotron-PII."

    ["textdetox.TIER"]="B"
    ["textdetox.NAME"]="TextDetox multilingual toxicity dataset (ru, es, it, fr files)"
    ["textdetox.LICENSE"]="openrail++ (use-restricted) — LOCAL USE ONLY"
    ["textdetox.LICENSE_URL"]="https://huggingface.co/datasets/textdetox/multilingual_toxicity_dataset"
    ["textdetox.HOMEPAGE"]="https://huggingface.co/datasets/textdetox/multilingual_toxicity_dataset"
    ["textdetox.SOURCE"]="hf:textdetox/multilingual_toxicity_dataset@01907546324b0330d2d8b7669648cc18823323e5"
    ["textdetox.INCLUDE"]="^data/(ru|es|it|fr)-"
    ["textdetox.EXCLUDE"]="^\$"
    ["textdetox.SUBDIR"]="model-parity/textdetox"
    ["textdetox.NOTE"]="Source of TOX-ML (200 seeded texts per language) for the multilingual toxicity
              port. Tier B: nothing derived from it is committed or published; pt and tr are
              covered by in-house fixtures instead (owner decision O-12)."
)

# True when --only names a model-parity key (leave the other generated manifests alone).
mp_only() {
    [[ -z "$ONLY" ]] && return 1
    for k in "${MP_DATASETS[@]}"; do [[ "$k" == "$ONLY" ]] && return 0; done
    return 1
}
mp_any_selected() {
    for k in "${MP_DATASETS[@]}"; do selected "$k" && return 0; done
    return 1
}

# mp_write_manifest: <root>/model-parity/MANIFEST.tsv, one row per arm present on disk.
mp_write_manifest() {
    local dir="$DATA_DIR/model-parity" key sub man
    [[ -d "$dir" ]] || return 0
    {
        printf 'dataset\ttier\tfiles\tbytes\tmanifest_sha256\tlicense\tsource_url\tfetched_utc\n'
        for key in "${MP_DATASETS[@]}"; do
            sub="$DATA_DIR/$(mlfield "$key" SUBDIR)"
            [[ -d "$sub" ]] || continue
            man="$(ml_manifest_path "$key")"
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
                "$key" "$(mlfield "$key" TIER)" \
                "$(find "$sub" -type f | wc -l)" \
                "$(du -sb "$sub" | cut -f1)" \
                "$([[ -f "$man" ]] && sha_of "$man" || echo "-")" \
                "$(mlfield "$key" LICENSE)" \
                "$(mlfield "$key" HOMEPAGE)" \
                "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        done
    } >"$dir/MANIFEST.tsv"
    echo -e "${BLUE}Model-parity manifest written:${NC} $dir/MANIFEST.tsv"
}
