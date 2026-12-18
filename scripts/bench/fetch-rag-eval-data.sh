#!/bin/bash
# shellcheck disable=SC2329 # ml_fetch_one is run by `export -f` and `bash -c`, which ShellCheck cannot follow
# OpenTranscribe — Tier 2 corpus fetcher for the RAG evaluation harness (issue #403)
#
# Downloads the PUBLIC meeting/speech corpora the harness scores retrieval against:
#
#   qmsum  QMSum (Yale-LILY), MIT — 232 meeting transcripts with speaker labels,
#          1,810 human queries, each specific query carrying gold relevant turn
#          spans. This is what nDCG@k / recall@k are computed from.
#   ami    AMI Meeting Corpus manual (NXT) annotations v1.6.2, CC BY 4.0 —
#          word-level transcripts WITH TIMESTAMPS + speaker/role metadata for
#          171 meetings. TRANSCRIPTS AND ANNOTATIONS ONLY: the ~100 h of audio
#          and video is NOT fetched (it is hundreds of GB and the harness never
#          runs ASR — it ingests reference transcripts).
#   icsi   ICSI Meeting Corpus NXT annotations, CC BY 4.0 — the OTHER half of
#          icsi-orig  QMSum. All 59 QMSum `Academic` meetings are ICSI meetings, so
#          this does for the Academic domain exactly what ami does for Product:
#          supplies real word-level timings and per-speaker channels for meetings
#          that already have queries and gold spans. 75 meetings, 5–11 speakers.
#   earnings  Rev.com Earnings-21 + Earnings-22 TRANSCRIPTS, CC BY-SA 4.0 — 169
#          real corporate earnings calls (~158 h), per-token speaker ids, real
#          speaker names, sector metadata, entity tags, RTTM diarization refs.
#          The only BUSINESS-domain speech here and the only Tier A haystack that
#          is neither academic nor governmental.
#   meetingbank  MeetingBank (Hu et al., ACL 2023) — TIER B, CC BY-NC-ND 4.0.
#          1,366 US city-council meetings, ~31.7 M words: an order of magnitude
#          more haystack than everything else combined, with real timestamps and
#          diarized speakers. Local use only — see the tiering note below.
#   elitr  ELITR Minuting Corpus, TIER B, CC BY-NC-SA 4.0 — 179 meetings with 403
#          human-written minutes AND manual transcript↔minute span alignments.
#          Already pseudonymised ([PERSON5]), which also exercises redaction.
#
# Data lands OUTSIDE the repo (default /mnt/nas/opentranscribe-benchmarks) and
# must never be committed: these are large third-party corpora and this repo is
# public. Keep them on the NAS.
#
# RETRIEVAL BENCHMARK SUITES (land under <root>/retrieval-benchmarks/):
#
#   locov1     LoCoV1 (HazyResearch), Apache-2.0 — the qmsum and summ_screen_fd
#              subsets. LoCo PUBLISHES nDCG@10 on QMSum, so this is what lets the
#              paper situate its number against a published one.
#   longembed  LongEmbed (EMNLP 2024) qmsum subset — a SECOND published nDCG@10 on
#              QMSum, in clean BEIR corpus/queries/qrels form. TIER B: the packaging
#              carries NO licence grant of any kind (neither the HF card nor the
#              GitHub repo states one), so treat it as local-validation only and
#              rebuild the task from QMSum (MIT) for anything published.
#
# MULTILINGUAL / CROSS-LINGUAL ARMS (issue #403, land under <root>/multilingual/):
#
#   miracl miracl-corpus   MIRACL, Apache-2.0 — 18 languages, human graded qrels.
#                          The anchor: everything the paper says about non-English
#                          retrieval is scored off this.
#   ciral ciral-corpus     CIRAL, Apache-2.0 — English queries → Hausa/Somali/
#                          Swahili/Yoruba passages, human qrels (African CLIR).
#   mrtydi mrtydi-corpus   Mr. TyDi, Apache-2.0 — 11 languages, a SECOND independent
#                          human-judged benchmark over MIRACL's languages.
#   mldr                   MLDR, MIT — 13 languages of LONG documents. Queries are
#                          GPT-3.5-generated, so its judgements are synthetic.
#   lareqa                 XQuAD-R, CC BY-SA 4.0 — 11-way parallel sentence retrieval.
#   multi-eup              Multi-EuP, Apache-2.0 — 24 EU languages, structural qrels.
#   voxpopuli-asr fleurs   CC0 / CC BY 4.0 speech TRANSCRIPTS (no audio) — no qrels,
#                          multilingual ingest realism only.
#   qrecc                  QReCC, CC BY 3.0 — English conversational retrieval.
#   xlsum                  XL-Sum, CC BY-NC-SA 4.0 — TIER B. 45 languages of
#                          summarisation. Usable locally; NEVER publish a number
#                          derived from it. Needs --accept-noncommercial.
#
# MODEL-PARITY SETS (v0.8.0 Rust models, land under <root>/model-parity/; metadata in
# scripts/lib/rag-eval-model-parity.sh):
#
#   civil-comments  civil_comments test split, CC0 — TOX-1k, toxicity parity.
#   nemotron-pii    NVIDIA Nemotron-PII test split, CC BY 4.0 — NEMO-500, Presidio parity.
#   textdetox       TextDetox ru/es/it/fr files, openrail++, TIER B (local use only) — TOX-ML.
#
# GENERAL-IR SLICE (BEIR, issue #403, land under <root>/beir/):
#
#   Exactly TWO tasks, both Tier A, both verified against the ORIGINAL corpus's own
#   terms rather than BEIR's packaging label. A retrieval paper reporting zero BEIR
#   numbers reads as parochial; the whole suite is neither needed nor licensable.
#
#   beir-hotpotqa  HotpotQA, CC BY-SA 4.0 — 5,233,329 Wikipedia paragraphs, 7,405 test
#                  queries, multi-hop (2.0 gold docs/query). The SCALE arm: it is the
#                  only Tier A task here that proves the hybrid BM25+kNN+RRF stack
#                  survives a five-million-document index.
#   beir-scifact   SciFact, CC BY 4.0 (claims) + ODC-By 1.0 (abstracts) — 5,183
#                  abstracts, 300 test queries. The LONG-DOCUMENT arm: 213.6 words per
#                  document is the third-longest in BEIR's public set and the closest
#                  of any Tier A task to our transcript chunk size. 2.7 MB.
#
#   ⚠️ EVERY `BeIR/*` HuggingFace repo is tagged `cc-by-sa-4.0` and that tag is
#   WORTHLESS as evidence — it is BEIR's packaging label. BEIR's own README says so:
#   "we do not vouch for their quality or fairness, or claim that you have license to
#   use the dataset". Proof it lies: `BeIR/msmarco` is tagged `cc-by-sa-4.0` while MS
#   MARCO's own terms say "intended for non-commercial research purposes only".
#   Twelve more BEIR tasks were assessed and REJECTED — TREC-COVID's CORD-19 corpus is
#   a non-transferable "text and data mining only" EULA, NFCorpus is "free to use for
#   academic purposes", ArguAna/Touché sit on idebate.org content. The full
#   considered/rejected table with quoted licence text is .rag-403/beir-slice.md.
#   Do not add a third arm without repeating that provenance work.
#
# Tiering (see .rag-403/multilingual-corpus-plan.md and
# .rag-403/document-corpus-plan.md): Tier A = publishable
# (MIT/Apache/CC-BY/CC0/PD/ODC-BY/CDLA-Permissive), Tier B = local use only, no
# published metric. Tier B arms refuse to download without --accept-noncommercial.
#
# The multilingual arms are pinned by a per-dataset manifest under
# scripts/bench/rag-eval-manifests/<key>.tsv (sha256 · relative path · pinned URL). That
# file, not this script, is the authority: fetching needs no dataset-hub API call,
# and --verify is entirely offline. Re-pin with --refresh-manifest after bumping a
# revision, never by editing a hash by hand.
#
# Usage:
#   ./scripts/bench/fetch-rag-eval-data.sh --licenses          # print licences, download nothing
#   ./scripts/bench/fetch-rag-eval-data.sh --accept-licenses   # fetch everything missing
#   ./scripts/bench/fetch-rag-eval-data.sh --accept-licenses --only qmsum
#   ./scripts/bench/fetch-rag-eval-data.sh --accept-licenses --only miracl
#   ./scripts/bench/fetch-rag-eval-data.sh --accept-licenses --accept-noncommercial --only xlsum
#   ./scripts/bench/fetch-rag-eval-data.sh --verify            # re-check checksums only
#   ./scripts/bench/fetch-rag-eval-data.sh --verify --only miracl
#   ./scripts/bench/fetch-rag-eval-data.sh --accept-licenses --force   # re-download + re-extract
#   ./scripts/bench/fetch-rag-eval-data.sh --refresh-manifest --only mldr   # re-pin from upstream
#
# Environment:
#   RAG_EVAL_DATA_DIR         target root (default /mnt/nas/opentranscribe-benchmarks)
#   RAG_EVAL_ACCEPT_LICENSES  set to 1/true for non-interactive equivalent of --accept-licenses
#   RAG_EVAL_PARALLEL         concurrent downloads per multilingual arm (default 4)
#
# Exit codes: 0 ok · 1 download/checksum failure · 2 misuse · 3 licences not accepted
#
# Idempotent: an archive whose SHA256 already matches is never re-downloaded, and
# a populated extract directory is never re-extracted (use --force to override).

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

DATA_DIR="${RAG_EVAL_DATA_DIR:-/mnt/nas/opentranscribe-benchmarks}"

# --- Dataset manifest --------------------------------------------------------
#
# Checksums recorded 2026-08-12 from the fetch that produced the corpus described
# in $DATA_DIR/README.md. A mismatch is a REAL finding — upstream re-cut the file
# (or the transfer was truncated); do not "fix" it by editing the hash without
# re-reading the source page.
#
# The QMSum entry pins a git COMMIT, not a branch. GitHub's codeload tarball for a
# fixed commit has been byte-stable in practice but is not contractually so; if the
# hash ever moves, confirm the commit is unchanged before touching this value.

# TIER is enforced, not decorative (same rule as the multilingual table below):
#   A = permissive, a metric derived from it MAY be published.
#   B = non-commercial / no-licence-granted. Fetch needs --accept-noncommercial,
#       and NO number derived from it may appear in a published artefact.
DATASETS=(qmsum ami icsi icsi-orig earnings meetingbank elitr elitr-bench)

declare -A META=()

# --- Multilingual / cross-lingual manifest (issue #403) -----------------------
#
# A second dataset table with a different shape: these are multi-file corpora, not
# single archives, so each has a PINNED MANIFEST at scripts/bench/rag-eval-manifests/<key>.tsv
# listing every file as "<sha256>\t<relative path>\t<pinned URL>". SOURCE below records
# where that manifest came from and is only consulted by --refresh-manifest.
#
# SOURCE forms:
#   hf:<repo>@<revision>   dataset repo at a pinned commit; INCLUDE/EXCLUDE are
#                          ERE filters over the repo-relative path. The revision is
#                          pinned for the same reason QMSum pins a commit: "main"
#                          moves, and a corpus that changes underneath a published
#                          nDCG number invalidates it.
#   url:<base>             plain HTTP; FILES is a whitespace-separated list appended
#                          to <base>. No API, no hub.
#
# TIER is enforced, not decorative: tier B needs --accept-noncommercial.

ML_DATASETS=(miracl miracl-corpus ciral ciral-corpus mrtydi mrtydi-corpus
    mldr lareqa multi-eup voxpopuli-asr fleurs qrecc xlsum)

declare -A MLMETA=()

# Registered in MLMETA above and fetched by the same multi-file loop, but kept in a
# separate array so each agent's generated MANIFEST.tsv stays its own file.
RB_DATASETS=(locov1 longembed)

# META and MLMETA are filled from rag-eval-datasets.tsv (format documented in its header), before
# the sourced files below extend MLMETA.
load_dataset_tables() {
    local table key value
    while IFS=$'\t' read -r table key value; do
        if [[ -z "$table" || "$table" == "#"* ]]; then
            continue
        fi
        printf -v value '%b' "$value"
        case "$table" in
            META) META["$key"]="$value" ;;
            MLMETA) MLMETA["$key"]="$value" ;;
        esac
    done <"$(dirname "${BASH_SOURCE[0]}")/rag-eval-datasets.tsv"
}
load_dataset_tables

source "$(dirname "${BASH_SOURCE[0]}")/../lib/rag-eval-beir-meta.sh"
source "$(dirname "${BASH_SOURCE[0]}")/../lib/rag-eval-model-parity.sh"
source "$(dirname "${BASH_SOURCE[0]}")/../lib/rag-eval-selection.sh"
source "$(dirname "${BASH_SOURCE[0]}")/../lib/rag-eval-archive.sh"
source "$(dirname "${BASH_SOURCE[0]}")/../lib/rag-eval-multi-file.sh"

# curl needs a browser-ish UA for the Edinburgh host; the default curl UA is refused.
UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36'

# --- Arguments ---------------------------------------------------------------
ACCEPT=false
VERIFY_ONLY=false
LICENSES_ONLY=false
FORCE=false
ONLY=""
ACCEPT_NC=false
REFRESH_MANIFEST=false
MANIFEST_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/rag-eval-manifests"
PARALLEL="${RAG_EVAL_PARALLEL:-4}"

case "${RAG_EVAL_ACCEPT_LICENSES:-}" in
    1 | true | TRUE | yes) ACCEPT=true ;;
esac

while [[ $# -gt 0 ]]; do
    case "$1" in
        --accept-licenses) ACCEPT=true ;;
        --verify) VERIFY_ONLY=true ;;
        --licenses) LICENSES_ONLY=true ;;
        --force) FORCE=true ;;
        # Separate from --accept-licenses on purpose: accepting a permissive licence
        # and accepting "no published number may come from this" are different
        # decisions, and conflating them is how a Tier B figure reaches a paper.
        --accept-noncommercial) ACCEPT_NC=true ;;
        --refresh-manifest) REFRESH_MANIFEST=true ;;
        --only)
            [[ $# -ge 2 ]] || {
                echo -e "${RED}--only needs a dataset key${NC}"; exit 2
            }
            ONLY="$2"; shift
            ;;
        # Header block only — stop at the first non-comment line, so the
        # in-body comments don't end up in --help.
        -h | --help)
            awk 'NR>1 && /^#/ {sub(/^# ?/, ""); print; next} NR>1 {exit}' "$0"; exit 0
            ;;
        *)
            echo -e "${RED}Unknown option: $1${NC}"; exit 2
            ;;
    esac
    shift
done

if [[ -n "$ONLY" ]]; then
    known=false
    for k in "${DATASETS[@]}" "${ML_DATASETS[@]}" "${RB_DATASETS[@]}" "${BEIR_DATASETS[@]}" "${MP_DATASETS[@]}"; do
        [[ "$k" == "$ONLY" ]] && known=true
    done
    if ! $known; then
        echo -e "${RED}Unknown dataset '${ONLY}' — known keys: ${DATASETS[*]} ${ML_DATASETS[*]} ${RB_DATASETS[*]} ${BEIR_DATASETS[*]} ${MP_DATASETS[*]}${NC}"
        exit 2
    fi
fi

if $LICENSES_ONLY; then
    print_licenses
    exit 0
fi

if ! $VERIFY_ONLY && ! $ACCEPT; then
    print_licenses
    echo -e "${RED}Refusing to download: licences not accepted.${NC}"
    echo -e "Re-run with ${YELLOW}--accept-licenses${NC} (or export"
    echo -e "${YELLOW}RAG_EVAL_ACCEPT_LICENSES=1${NC}) to confirm you accept the terms above."
    exit 3
fi

# --- Preconditions -----------------------------------------------------------
for tool in curl sha256sum unzip tar; do
    command -v "$tool" >/dev/null 2>&1 || {
        echo -e "${RED}Required tool not found: ${tool}${NC}"; exit 1
    }
done

if [[ ! -d "$DATA_DIR" ]]; then
    if $VERIFY_ONLY; then
        echo -e "${RED}Data dir does not exist: ${DATA_DIR}${NC}"
        exit 1
    fi
    echo -e "${BLUE}Creating ${DATA_DIR}${NC}"
    mkdir -p "$DATA_DIR"
fi

# --- Helpers -----------------------------------------------------------------
FAILURES=()

# --- Main loop ---------------------------------------------------------------
if $VERIFY_ONLY; then
    echo -e "${BLUE}Verifying corpora under ${DATA_DIR}${NC}\n"
else
    print_licenses
    echo -e "${GREEN}Licences accepted.${NC} Target: ${DATA_DIR}\n"
fi

for key in "${DATASETS[@]}"; do
    selected "$key" || continue

    sub="$DATA_DIR/$(field "$key" SUBDIR)"
    archive="$sub/$(field "$key" ARCHIVE)"
    want="$(field "$key" SHA256)"
    extract="$sub/$(field "$key" EXTRACT)"
    tier="$(field "$key" TIER)"

    echo -e "${BLUE}--- ${key} [Tier ${tier}]: $(field "$key" NAME) ---${NC}"

    if tier_blocked "$tier"; then
        echo -e "  ${YELLOW}– skipped: Tier ${tier} (non-commercial / restricted).${NC}"
        echo -e "    Re-run with ${YELLOW}--accept-noncommercial${NC} to fetch it. It may be used"
        echo -e "    locally but NO metric derived from it may ever be published."
        echo ""
        continue
    fi

    if $VERIFY_ONLY; then
        if verify_archive "$archive" "$want"; then
            echo -e "  archive  ${GREEN}✓ sha256 ok${NC} ($(human "$archive"))"
        else
            case $? in
                2)
                    echo -e "  archive  ${RED}✗ missing${NC} — $archive"
                    FAILURES+=("$key: archive missing")
                    ;;
                *)
                    echo -e "  archive  ${RED}✗ SHA256 MISMATCH${NC}"
                    echo -e "           expected $want"
                    echo -e "           actual   $(sha_of "$archive")"
                    FAILURES+=("$key: checksum mismatch")
                    ;;
            esac
        fi
        if [[ -d "$extract" ]]; then
            echo -e "  extract  ${GREEN}✓ present${NC} ($(human "$extract"))"
        else
            echo -e "  extract  ${YELLOW}– not extracted${NC}"
        fi
        echo ""
        continue
    fi

    # 1. Archive
    if ! $FORCE && verify_archive "$archive" "$want"; then
        echo -e "  ${GREEN}✓ archive already present with matching checksum — skipping download${NC}"
    else
        mkdir -p "$sub"
        echo -e "  ${YELLOW}↓ downloading${NC} $(field "$key" URL)"
        if ! download_archive "$(field "$key" URL)" "$archive" "$(field "$key" REFERER)"; then
            echo -e "  ${RED}✗ download failed${NC}"
            FAILURES+=("$key: download failed")
            echo ""
            continue
        fi
        got="$(sha_of "$archive")"
        if [[ "$got" != "$want" ]]; then
            echo -e "  ${RED}✗ SHA256 MISMATCH after download${NC}"
            echo -e "    expected $want"
            echo -e "    actual   $got"
            echo -e "    Upstream may have re-cut the file. Verify at $(field "$key" HOMEPAGE)"
            echo -e "    before changing the pinned hash in this script."
            FAILURES+=("$key: checksum mismatch after download")
            echo ""
            continue
        fi
        echo -e "  ${GREEN}✓ downloaded and verified${NC} ($(human "$archive"))"
    fi

    # 2. Extract
    if [[ -d "$extract" ]] && ! $FORCE; then
        echo -e "  ${GREEN}✓ already extracted${NC} → $extract ($(human "$extract"))"
    else
        echo -e "  ${YELLOW}⇱ extracting${NC} → $extract"
        if extract_archive "$archive" "$extract" "$key"; then
            echo -e "  ${GREEN}✓ extracted${NC} ($(human "$extract"))"
        else
            FAILURES+=("$key: extract failed")
        fi
    fi
    echo ""
done

# --- Multilingual arms (issue #403) ------------------------------------------
#
# Different shape from the two archive corpora above: multi-file, so the unit of
# pinning is a manifest file rather than a single SHA256 constant.

ml_fetch_one() {
    # ml_fetch_one <sha|-> <relpath> <url> <dest-root> <force>
    local want="$1" rel="$2" url="$3" root="$4" force="$5" out got
    out="$root/$rel"
    mkdir -p "$(dirname "$out")"
    if [[ "$force" != "true" && -f "$out" ]]; then
        if [[ "$want" == "-" ]]; then
            [[ -s "$out" ]] && return 0
        elif [[ "$(sha256sum "$out" | cut -d' ' -f1)" == "$want" ]]; then
            return 0
        fi
    fi
    curl -sfL --retry 5 --retry-delay 3 --retry-all-errors --connect-timeout 30 \
        --max-time 7200 -A "$MLUA" -o "$out.part" "$url" || {
            echo "DOWNLOAD-FAILED $rel"
            rm -f "$out.part"; return 1
        }
    got="$(sha256sum "$out.part" | cut -d' ' -f1)"
    if [[ "$want" != "-" && "$got" != "$want" ]]; then
        echo "SHA-MISMATCH $rel expected=$want actual=$got"
        rm -f "$out.part"; return 1
    fi
    mv "$out.part" "$out"
}
MLUA="$UA"
export MLUA
export -f ml_fetch_one

if ml_any_selected || rb_any_selected || beir_any_selected || mp_any_selected; then
    echo -e "${BLUE}================================================================${NC}"
    echo -e "${BLUE}  Multi-file corpora: multilingual + retrieval + BEIR (#403)${NC}"
    echo -e "${BLUE}================================================================${NC}\n"
fi

# One loop, three groups: identical fetch mechanics, separate generated manifests.
for key in "${ML_DATASETS[@]}" "${RB_DATASETS[@]}" "${BEIR_DATASETS[@]}" "${MP_DATASETS[@]}"; do
    selected "$key" || continue

    tier="$(mlfield "$key" TIER)"
    sub="$DATA_DIR/$(mlfield "$key" SUBDIR)"
    man="$(ml_manifest_path "$key")"

    echo -e "${BLUE}--- ${key} [Tier ${tier}]: $(mlfield "$key" NAME) ---${NC}"

    if tier_blocked "$tier"; then
        echo -e "  ${YELLOW}– skipped: Tier ${tier} (non-commercial / restricted).${NC}"
        echo -e "    Re-run with ${YELLOW}--accept-noncommercial${NC} to fetch it. It may be used"
        echo -e "    locally but NO metric derived from it may ever be published."
        echo ""
        continue
    fi

    if $REFRESH_MANIFEST; then
        command -v jq >/dev/null 2>&1 || {
            echo -e "  ${RED}✗ --refresh-manifest needs jq${NC}"
            FAILURES+=("$key: jq missing")
            echo ""; continue
        }
        echo -e "  ${YELLOW}↻ rebuilding pinned manifest from $(mlfield "$key" SOURCE)${NC}"
        ml_build_manifest "$key" || {
            FAILURES+=("$key: manifest rebuild failed")
            echo ""; continue
        }
    fi

    if [[ ! -f "$man" ]]; then
        echo -e "  ${RED}✗ no pinned manifest at ${man}${NC}"
        echo -e "    Create it with: $0 --refresh-manifest --accept-licenses --only $key"
        FAILURES+=("$key: manifest missing")
        echo ""
        continue
    fi

    total="$(wc -l <"$man")"

    if $VERIFY_ONLY; then
        missing=0
        bad=0
        ok=0
        while IFS=$'\t' read -r want rel url; do
            if [[ ! -f "$sub/$rel" ]]; then
                missing=$((missing + 1))
            elif [[ "$want" == "-" ]]; then
                ok=$((ok + 1))
            elif [[ "$(sha_of "$sub/$rel")" == "$want" ]]; then
                ok=$((ok + 1))
            else
                bad=$((bad + 1))
                echo -e "    ${RED}✗ ${rel}${NC}"
            fi
        done <"$man"
        if [[ $missing -eq 0 && $bad -eq 0 ]]; then
            echo -e "  ${GREEN}✓ ${ok}/${total} files, sha256 ok${NC} ($(human "$sub"))"
        else
            echo -e "  ${RED}✗ ${ok} ok · ${missing} missing · ${bad} mismatched${NC} (of ${total})"
            [[ $bad -gt 0 ]] && FAILURES+=("$key: ${bad} checksum mismatch")
            [[ $missing -gt 0 ]] && FAILURES+=("$key: ${missing} files missing")
        fi
        echo ""
        continue
    fi

    echo -e "  ${YELLOW}↓ ${total} files → ${sub}${NC}"
    mkdir -p "$sub"
    # xargs rather than a serial loop: these corpora are hundreds of files and the
    # transfer, not the disk, is the bottleneck.
    if awk -F'\t' -v r="$sub" -v f="$FORCE" \
        '{printf "%s\t%s\t%s\t%s\t%s\n", $1, $2, $3, r, f}' "$man" |
        xargs -d '\n' -P "$PARALLEL" -I{} bash -c \
            'IFS=$'"'"'\t'"'"' read -r a b c d e <<< "$1"; ml_fetch_one "$a" "$b" "$c" "$d" "$e"' _ {}
    then
        if $REFRESH_MANIFEST; then ml_seal_manifest "$key"; fi
        echo -e "  ${GREEN}✓ ${total} files present and verified${NC} ($(human "$sub"))"
    else
        echo -e "  ${RED}✗ one or more files failed — see DOWNLOAD-FAILED / SHA-MISMATCH above${NC}"
        echo -e "    A mismatch means upstream re-cut the file. Confirm at $(mlfield "$key" HOMEPAGE)"
        echo -e "    before re-pinning with --refresh-manifest."
        FAILURES+=("$key: download/checksum failure")
    fi
    echo ""
done

# --- Multilingual manifest ----------------------------------------------------
# Deliberately a SEPARATE file from the top-level MANIFEST.tsv: three agents fetch
# into this tree and a shared generated file is a merge conflict every time.
if ! $VERIFY_ONLY && ml_any_selected && [[ ${#FAILURES[@]} -eq 0 ]]; then
    mldir="$DATA_DIR/multilingual"
    if [[ -d "$mldir" ]]; then
        mlmanifest="$mldir/MANIFEST.tsv"
        # Same spirit as the top-level MANIFEST.tsv, one column wider. These corpora
        # are hundreds of files rather than one archive, so the per-dataset checksum
        # is the SHA256 OF THE PINNED MANIFEST — a single value that changes if any
        # member file's hash changes, and that folds into the top-level table as the
        # "sha256" column when the two are merged.
        {
            printf 'dataset\ttier\tfiles\tbytes\tmanifest_sha256\tlicense\tsource_url\tfetched_utc\n'
            for key in "${ML_DATASETS[@]}"; do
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
        } >"$mlmanifest"
        echo -e "${BLUE}Multilingual manifest written:${NC} $mlmanifest"
    fi
fi

# --- Retrieval-benchmark manifest ---------------------------------------------
# Its own file for the same reason the multilingual one is: separate agents, no
# shared generated file, no merge conflict.
if ! $VERIFY_ONLY && rb_any_selected && [[ ${#FAILURES[@]} -eq 0 ]]; then
    rbdir="$DATA_DIR/retrieval-benchmarks"
    if [[ -d "$rbdir" ]]; then
        rbmanifest="$rbdir/MANIFEST.tsv"
        {
            printf 'dataset\ttier\tfiles\tbytes\tmanifest_sha256\tlicense\tsource_url\tfetched_utc\n'
            for key in "${RB_DATASETS[@]}"; do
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
        } >"$rbmanifest"
        echo -e "${BLUE}Retrieval-benchmark manifest written:${NC} $rbmanifest"
    fi
fi

# --- BEIR: extract pass (issue #403) ------------------------------------------
if ! $VERIFY_ONLY && beir_any_selected && [[ ${#FAILURES[@]} -eq 0 ]]; then
    for key in "${BEIR_DATASETS[@]}"; do
        selected "$key" || continue
        [[ -n "$(mlfield "$key" EXTRACTS)" ]] || continue
        tier_blocked "$(mlfield "$key" TIER)" && continue
        echo -e "${BLUE}--- ${key}: extract ---${NC}"
        beir_extract "$key"
        echo ""
    done
fi

# --- BEIR manifest (issue #403) -----------------------------------------------
# Fourth generated table, fourth separate file, same reason as the other three.
if ! $VERIFY_ONLY && beir_any_selected && [[ ${#FAILURES[@]} -eq 0 ]]; then
    beirdir="$DATA_DIR/beir"
    if [[ -d "$beirdir" ]]; then
        beirmanifest="$beirdir/MANIFEST.tsv"
        {
            printf 'dataset\ttier\tfiles\tbytes\tmanifest_sha256\tlicense\tsource_url\tfetched_utc\n'
            for key in "${BEIR_DATASETS[@]}"; do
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
        } >"$beirmanifest"
        echo -e "${BLUE}BEIR manifest written:${NC} $beirmanifest"
    fi
fi

# --- Model-parity manifest -----------------------------------------------------
if ! $VERIFY_ONLY && mp_any_selected && [[ ${#FAILURES[@]} -eq 0 ]]; then
    mp_write_manifest
fi

# --- Manifest ----------------------------------------------------------------
# Written on every successful fetch so the on-disk state is self-describing even
# if README.md drifts. Not a substitute for the pinned hashes above.
# Skipped when --only named a multilingual, retrieval-benchmark, document or BEIR
# key: that run touched nothing this manifest describes, and it is shared with the
# other arms.
if ! $VERIFY_ONLY && ! ml_only && ! rb_only && ! beir_only && ! mp_only && [[ ${#FAILURES[@]} -eq 0 ]]; then
    manifest="$DATA_DIR/MANIFEST.tsv"
    {
        printf 'dataset\ttier\tarchive\tsha256\tbytes\tlicense\tsource_url\tfetched_utc\n'
        for key in "${DATASETS[@]}"; do
            sub="$DATA_DIR/$(field "$key" SUBDIR)"
            archive="$sub/$(field "$key" ARCHIVE)"
            [[ -f "$archive" ]] || continue
            printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
                "$key" "$(field "$key" TIER)" \
                "$(field "$key" ARCHIVE)" "$(sha_of "$archive")" \
                "$(stat -c%s "$archive")" "$(field "$key" LICENSE)" \
                "$(field "$key" URL)" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
        done
    } >"$manifest"
    echo -e "${BLUE}Manifest written:${NC} $manifest"
fi

# --- Summary -----------------------------------------------------------------
echo -e "${BLUE}================================================================${NC}"
if [[ ${#FAILURES[@]} -eq 0 ]]; then
    echo -e "${GREEN}All selected datasets present and verified.${NC}"
    echo -e "Root: ${DATA_DIR} ($(human "$DATA_DIR") total)"
    exit 0
fi
echo -e "${RED}Problems:${NC}"
for f in "${FAILURES[@]}"; do echo -e "  ${RED}✗ $f${NC}"; done
exit 1
