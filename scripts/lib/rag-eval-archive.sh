#!/bin/bash
# Sourced by scripts/bench/fetch-rag-eval-data.sh: archive checksum, download and extract helpers.
# Needs the caller's colours, DATA_DIR and option flags; defines functions only.

sha_of() { sha256sum "$1" | cut -d' ' -f1; }

verify_archive() {
    # verify_archive <path> <expected-sha> -> 0 match, 1 mismatch, 2 missing
    local path="$1" want="$2"
    [[ -f "$path" ]] || return 2
    [[ "$(sha_of "$path")" == "$want" ]]
}

download_archive() {
    # download_archive <url> <dest> <referer>
    local url="$1" dest="$2" referer="$3"
    local tmp="${dest}.part"
    local -a curl_args=(-fL --retry 4 --retry-delay 3 --retry-all-errors
        --connect-timeout 30 --max-time 3600
        -A "$UA" --progress-bar -o "$tmp")
    [[ -n "$referer" ]] && curl_args+=(-e "$referer")
    curl "${curl_args[@]}" "$url"
    mv "$tmp" "$dest"
}

extract_archive() {
    # extract_archive <archive> <target-dir> [key]
    #
    # The optional key selects per-dataset exclusions. These are not cosmetic:
    # meetingbank ships a byte-identical duplicate tree (~180 MB) and the rev
    # tarball carries ~590 MB of audio and unrelated corpora. Both are pure waste
    # on disk and both mislead anyone who later greps the extract for "the data".
    local archive="$1" target="$2" key="${3:-}"
    local -a zip_excl=() tar_excl=()
    case "$key" in
        meetingbank) zip_excl=(-x 'uploaded/*' '__MACOSX/*' '.DS_Store') ;;
        earnings) tar_excl=(--exclude='*/media' --exclude='*/media/*'
            --exclude='*/longform_reconstitution*'
            --exclude='*/coraal-multi*') ;;
    esac
    case "$archive" in
        *.zip)
            mkdir -p "$target"
            unzip -q -o "$archive" -d "$target" "${zip_excl[@]}"
            ;;
        *.tar.gz | *.tgz)
            # The QMSum tarball already contains its own top-level QMSum-<sha>/ dir,
            # so it extracts into the dataset dir, not into $target. Same for the
            # pinned rev speech-datasets tarball.
            tar -xzf "$archive" -C "$(dirname "$target")" "${tar_excl[@]}"
            ;;
        *)
            echo -e "${RED}Don't know how to extract ${archive}${NC}"
            return 1
            ;;
    esac
}

human() { du -sh "$1" 2>/dev/null | cut -f1; }
