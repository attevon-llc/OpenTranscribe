#!/bin/bash
# Sourced by scripts/bench/fetch-rag-eval-data.sh: the multi-file manifest writers and the BEIR extract pass.
# Needs the caller's colours, DATA_DIR and option flags; defines functions only.

ml_manifest_path() { echo "$MANIFEST_DIR/$1.tsv"; }

# Rebuild a pinned manifest from upstream metadata. Opt-in (--refresh-manifest)
# because a moved checksum is a finding to investigate, not a file to regenerate.
ml_build_manifest() {
    local key="$1" src repo rev inc exc base out url hdr body f
    src="$(mlfield "$key" SOURCE)"
    out="$(ml_manifest_path "$key")"
    mkdir -p "$MANIFEST_DIR"
    : >"$out.new"
    case "$src" in
        hf:*)
            repo="${src#hf:}"
            rev="${repo##*@}"
            repo="${repo%@*}"
            inc="$(mlfield "$key" INCLUDE)"
            exc="$(mlfield "$key" EXCLUDE)"
            url="https://huggingface.co/api/datasets/${repo}/tree/${rev}?recursive=true&limit=1000"
            hdr="$(mktemp)"
            body="$(mktemp)"
            # The listing is paginated; without following Link: rel="next" a big repo
            # silently yields a short manifest, which then "verifies" against a
            # partial download.
            while [[ -n "$url" ]]; do
                if ! curl -sfL -A "$UA" -D "$hdr" -o "$body" "$url"; then
                    rm -f "$hdr" "$body" "$out.new"; return 1
                fi
                jq -r --arg inc "$inc" --arg exc "$exc" --arg repo "$repo" --arg rev "$rev" '
                    .[] | select(.type=="file")
                        | select(.path|test($inc)) | select(.path|test($exc)|not)
                        | "\(.lfs.oid // "-")\t\(.path)\thttps://huggingface.co/datasets/\($repo)/resolve/\($rev)/\(.path)"' \
                    "$body" >>"$out.new"
                url="$(grep -i '^link:' "$hdr" | sed -n 's/.*<\([^>]*\)>; rel="next".*/\1/p' | tr -d '\r')"
            done
            rm -f "$hdr" "$body"
            ;;
        url:*)
            base="${src#url:}"
            for f in $(mlfield "$key" FILES); do
                printf -- "-\t%s\t%s%s\n" "$f" "$base" "$f" >>"$out.new"
            done
            ;;
        *)
            echo -e "${RED}${key}: unrecognised SOURCE '${src}'${NC}"
            rm -f "$out.new"; return 1
            ;;
    esac
    sort -k2,2 "$out.new" >"$out"
    rm -f "$out.new"
    echo -e "  ${GREEN}✓ manifest rebuilt${NC} ($(wc -l <"$out") files) → $out"
}

# Replace every unresolved "-" hash with the SHA256 of the file actually on disk.
# Hub-hosted LFS objects advertise their SHA256; small non-LFS files and plain HTTP
# sources do not, so they are pinned the first time they are fetched.
ml_seal_manifest() {
    local key="$1" sub out tmp want rel url
    sub="$DATA_DIR/$(mlfield "$key" SUBDIR)"
    out="$(ml_manifest_path "$key")"
    tmp="$(mktemp)"
    while IFS=$'\t' read -r want rel url; do
        if [[ "$want" == "-" && -f "$sub/$rel" ]]; then
            want="$(sha_of "$sub/$rel")"
        fi
        printf '%s\t%s\t%s\n' "$want" "$rel" "$url" >>"$tmp"
    done <"$out"
    mv "$tmp" "$out"
}

# A BEIR zip already contains its own <task>/ top level (verified: scifact.zip unpacks to scifact/corpus.jsonl, scifact/queries.jsonl,
# scifact/qrels/{train,test}.tsv), so unzipping into SUBDIR would give
# beir/scifact/scifact/corpus.jsonl. Unzipping into SUBDIR's PARENT makes the zip's
# own directory land exactly on SUBDIR, next to the archive it came from.
# The marker is corpus.jsonl rather than a directory, for the same reason: the
# directory always exists (it holds the zip), so it can never signal "extracted".
beir_extract() {
    local key="$1" sub spec archive marker
    sub="$DATA_DIR/$(mlfield "$key" SUBDIR)"
    for spec in $(mlfield "$key" EXTRACTS); do
        archive="$sub/${spec%%:*}"
        marker="$sub/${spec#*:}"
        [[ -f "$archive" ]] || continue
        if [[ -e "$marker" ]] && ! $FORCE; then
            echo -e "  ${GREEN}✓ already extracted${NC} → ${marker#"$DATA_DIR"/}"
            continue
        fi
        echo -e "  ${YELLOW}⇱ extracting${NC} ${spec%%:*}"
        unzip -q -o "$archive" -d "$(dirname "$sub")" ||
            {
                FAILURES+=("$key: extract failed"); continue
            }
        [[ -e "$marker" ]] || {
            echo -e "  ${RED}✗ ${spec%%:*} did not produce ${marker#"$DATA_DIR"/}${NC}"
            echo -e "    Upstream may have changed the zip's internal layout."
            FAILURES+=("$key: extract produced no ${spec#*:}")
        }
    done
}
