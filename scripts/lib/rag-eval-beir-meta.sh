#!/bin/bash
# Sourced by scripts/bench/fetch-rag-eval-data.sh: the BEIR general-IR slice (issue #403) metadata,
# moved out of the main script only to bring it back under its size baseline. Defines
# BEIR_DATASETS and extends MLMETA; it fetches nothing itself.

# --- General-IR slice: BEIR (issue #403) --------------------------------------
#
# Land under <root>/beir/. Fourth array, fourth generated manifest, same reason as
# the previous three: separate agents, no shared generated file, no merge conflict.
# Mechanically these are `url:` single-zip arms,
# so they ride the shared multi-file loop; only the extract pass differs (see
# beir_extract below — a BEIR zip already contains its own <task>/ top level, so it
# unpacks into the PARENT of SUBDIR, not into SUBDIR).
#
# ⚠️ THE LICENCE HERE IS THE WHOLE POINT. Do not add a task on the strength of the
# `BeIR/*` HuggingFace tag (uniformly `cc-by-sa-4.0` across all 19 tasks) OR of the
# BEIR paper's Appendix E. Both are demonstrably wrong, in opposite directions:
#
#   • The HF tag INVENTS grants. `BeIR/climate-fever` is tagged cc-by-sa-4.0 while
#     Climate-FEVER's authors never granted any licence anywhere (its own HF card
#     reads `license: unknown`). `BeIR/msmarco` is tagged cc-by-sa-4.0 while
#     Microsoft says the data is provided "without extending any license or other
#     intellectual property rights".
#   • Appendix E goes STALE. It records SciFact as CC BY-NC 2.0 — true when the paper
#     was written, false since 2023-09-28, when AI2 relicensed it in commit
#     7e07702341 (see the scifact NOTE). Trusting the paper would have wrongly
#     rejected a Tier A task.
#
# Twelve other tasks were assessed and rejected. Quoted licence text, URLs, sizes,
# counts and the published nDCG@10 baselines we compare against: .rag-403/beir-slice.md.
# shellcheck disable=SC2034  # read by scripts/bench/fetch-rag-eval-data.sh, which sources this file
BEIR_DATASETS=(beir-hotpotqa beir-scifact)

MLMETA+=(
    ["beir-hotpotqa.TIER"]="A"
    ["beir-hotpotqa.NAME"]="BEIR / HotpotQA — multi-hop QA over 5.23 M Wikipedia paragraphs"
    ["beir-hotpotqa.LICENSE"]="Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)"
    ["beir-hotpotqa.LICENSE_URL"]="https://hotpotqa.github.io/"
    ["beir-hotpotqa.HOMEPAGE"]="https://hotpotqa.github.io/"
    ["beir-hotpotqa.SOURCE"]="url:https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/"
    ["beir-hotpotqa.FILES"]="hotpotqa.zip"
    ["beir-hotpotqa.SUBDIR"]="beir/hotpotqa"
    ["beir-hotpotqa.EXTRACTS"]="hotpotqa.zip:corpus.jsonl"
    ["beir-hotpotqa.NOTE"]="THE SCALE ARM. 5,233,329 documents / 7,405 test queries / 2.0 gold docs per
              query — the only Tier A task in this lane big enough to show the hybrid
              BM25+kNN+RRF stack still works at five million documents, and multi-hop
              queries are the closest public analogue of #403's multi-file class.
              Licence traced to the AUTHORS, not to BEIR: hotpotqa.github.io states
              'HotpotQA is distributed under a CC BY-SA 4.0 License' and, separately,
              that the processed Wikipedia BEIR uses as the corpus is released 'also
              under a CC BY-SA 4.0 License' — so both halves of what we download are
              covered. Trap: the github.com/hotpotqa/hotpot repo is Apache-2.0, which
              is the CODE licence; an earlier note in .rag-403/eval-corpus-plan.md
              recorded HotpotQA as Apache-2.0 for exactly that reason and was wrong.
              SHARE-ALIKE APPLIES: attribute Yang et al. (EMNLP 2018) and Wikipedia.
              Published BM25 nDCG@10 = 0.603 (BEIR Table 2). UKP-published MD5 for the
              zip is f412724f78b0d91183a0e86805e16114."

    ["beir-scifact.TIER"]="A"
    ["beir-scifact.NAME"]="BEIR / SciFact — scientific claim verification over 5,183 abstracts"
    ["beir-scifact.LICENSE"]="CC BY 4.0 (claims + evidence annotations) / ODC-By 1.0 (corpus abstracts, via S2ORC)"
    ["beir-scifact.LICENSE_URL"]="https://github.com/allenai/scifact/blob/master/LICENSE.md"
    ["beir-scifact.HOMEPAGE"]="https://github.com/allenai/scifact"
    ["beir-scifact.SOURCE"]="url:https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/"
    ["beir-scifact.FILES"]="scifact.zip"
    ["beir-scifact.SUBDIR"]="beir/scifact"
    ["beir-scifact.EXTRACTS"]="scifact.zip:corpus.jsonl"
    ["beir-scifact.NOTE"]="THE LONG-DOCUMENT ARM, and the cleanest licence in BEIR: allenai/scifact's
              LICENSE.md grants each component separately — claims and evidence
              annotations CC BY 4.0, corpus abstracts ODC-By 1.0 as part of S2ORC,
              code Apache-2.0. Both data grants are Tier A under this repo's tiering.
              ⚠️ BEIR's paper (Appendix E) says 'SciFact: Provided under the CC BY-NC
              2.0 license'. That was TRUE at publication and is now STALE: AI2
              relicensed on 2023-09-28 in commits 7e07702341 (CC BY-NC 2.0 → CC BY 4.0
              + ODC-By) and a5254a1bf1 (typo 'ODB-By' → 'ODC-By'). The current grant
              from the copyright holder governs; do not 'correct' this back to NC on
              the strength of the paper. At 213.63 avg words per document it is the
              third-longest public BEIR corpus and the closest of any Tier A task to
              our transcript chunk size. Only 300 test queries at 1.1 gold docs each,
              so the confidence interval is wide — report it as a sanity check, never
              as a precision claim. Published BM25 nDCG@10 = 0.665 (BEIR Table 2).
              UKP-published MD5 for the zip is 5f7d1de60b170fc8027bb7898e2efca1."
)
