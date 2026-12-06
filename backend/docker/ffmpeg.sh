#!/bin/bash
# Build, install and check the FFmpeg every backend image ships (Dockerfile.prod, .lite and
# .blackwell all call this; it is the only place the version, checksum and configure flags live).
#
# Why from source: Debian's ffmpeg carries CVEs Debian will not fix, and its dependency chain
# (libxml2, libbluray, librsvg, ...) carries more. This builds the signed upstream release with
# only the external libraries the application uses; every native decoder, demuxer, encoder,
# muxer, filter and protocol stays enabled because users upload arbitrary media. The REQUIRED_*
# lists name what the code uses (backend/tests/unit/test_ffmpeg_required_components.py keeps
# them complete) and `verify` fails the image build if the binary lacks one.
#
# Source verification: FFMPEG_SHA256 below is checked on every build. It was taken once from a
# tarball whose detached signature (ffmpeg-<v>.tar.xz.asc) verified with the FFmpeg release
# signing key, fingerprint FFMPEG_SIGNING_KEY_FPR, cross-checked against ffmpeg.org/download.html
# and keys.openpgp.org. To bump: change FFMPEG_VERSION, run `ffmpeg.sh check-signature` on a host
# with gpg (it fails unless the signature verifies with that fingerprint and prints the tarball's
# sha256), then pin FFMPEG_SHA256 to what it printed.
#
# TLS is OpenSSL (already in every base image for Python's ssl module). FFmpeg's configure
# requires --enable-version3 for OpenSSL 3 in a GPL build, so the result is GPL-3.0-or-later.
#
# Usage: ffmpeg.sh <command>      (run with --help for the list)
set -euo pipefail

FFMPEG_VERSION="8.1.4"
FFMPEG_SHA256="8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac"
# The fingerprint exactly as ffmpeg.org/download.html prints it, so it can be compared by eye.
FFMPEG_SIGNING_KEY_FPR="FCF9 86EA 15E6 E293 A564  4F10 B432 2F04 D676 58D8"
FFMPEG_PREFIX="/opt/ffmpeg"
FFMPEG_URL="https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz"

CONFIGURE_FLAGS=(
    "--prefix=${FFMPEG_PREFIX}"
    --enable-gpl
    --enable-version3
    --enable-shared
    --disable-static
    # Nothing is picked up just because a header happens to be installed: every external
    # library below is named, so the build is the same on every base image.
    --disable-autodetect
    --toolchain=hardened
    --disable-debug
    --disable-doc
    --disable-ffplay
    --enable-openssl
    --enable-libx264
    --enable-libmp3lame
    --enable-libdav1d
    --enable-libwebp
    --enable-zlib
    --enable-bzlib
    --enable-lzma
    --enable-iconv
)

# Package names are identical on Debian trixie and Ubuntu 24.04 (the Blackwell base).
BUILD_PACKAGES=(
    build-essential ca-certificates curl nasm pkg-config xz-utils
    libx264-dev libmp3lame-dev libdav1d-dev libwebp-dev libssl-dev zlib1g-dev libbz2-dev liblzma-dev
)
RUNTIME_PACKAGES=(
    libx264-164 libmp3lame0 libdav1d7 libwebp7 libwebpmux3 libssl3t64 zlib1g libbz2-1.0 liblzma5
)

# Encoders the application asks for by name (where each comes from: the guard test). libwebp is
# the only WebP encoder FFmpeg has and thumbnails are WebP by default; the first source build left
# it out and every thumbnail failed while the build and the scans passed.
REQUIRED_ENCODERS=(
    pcm_s16le pcm_f32le aac libmp3lame
    libx264
    libwebp mjpeg png
    mov_text srt
)
# Muxers: the formats the code writes with -f, the containers its output names imply
# (.wav, .mp3, .m4a, .mp4, .mkv, the "original" audio download), HLS for playback, and one muxer
# per upload extension, because a stitched multipart recording keeps its parts' extension.
REQUIRED_MUXERS=(
    s16le f32le wav mp3 ipod mp4 mov matroska webm hls webp mjpeg
    3gp 3g2 f4v ogg oga ogv opus spx avi mp2 adts flac aiff asf mpegts mpeg vob ac3 eac3 flv amr
)
# Filters the code names, plus the ones the ffmpeg CLI and libavfilter insert by themselves
# (fftools/ffmpeg_filter.c: trim/atrim for -t, crop, transpose/hflip/vflip/rotate for a display
# matrix, format/aformat/scale for output formats, null/anull, apad; libavfilter/formats.c:
# scale, aresample and premultiply_dynamic as conversion filters). buffer/abuffer and their sinks
# are always built.
REQUIRED_FILTERS=(
    fps blackframe metadata thumbnail scale
    null anull format aformat aresample trim atrim crop transpose hflip vflip rotate apad
    premultiply_dynamic
)
# Protocols: local files, pipes, and the MinIO presigned URLs the backend hands ffmpeg/ffprobe.
REQUIRED_PROTOCOLS=(file pipe http https tcp tls)

usage() {
    cat <<EOF
Usage: $(basename "$0") <command>

Commands:
  build-packages    print the apt packages the build needs
  runtime-packages  print the apt packages the built libraries link against
  install-build-packages, install-runtime-packages
                    apt-get install those lists (the caller runs apt-get update and cleans
                    the lists, as every other apt line in the Dockerfiles does)
  build             download FFmpeg ${FFMPEG_VERSION}, verify its sha256, build, install to ${FFMPEG_PREFIX}
  register          add ${FFMPEG_PREFIX}/lib to the loader cache and put ffmpeg/ffprobe on PATH
  verify            fail unless the installed tree is ${FFMPEG_VERSION}, every NEEDED library
                    resolves, every REQUIRED_* encoder, muxer, filter and protocol is built in,
                    no distro ffmpeg/libav* package is installed, and every PyAV in the image
                    links this tree rather than a bundled copy
  required <kind>   print a REQUIRED_* list: encoders, muxers, filters, protocols
  check-signature   (host-side, needs gpg) download the release, verify its detached signature
                    against the pinned signing-key fingerprint, compare the sha256 with the pin
  version           print the pinned version
EOF
}

die() {
    echo "ffmpeg.sh: $*" >&2
    exit 1
}

cmd_build() {
    local work
    work="$(mktemp -d)"
    curl -fsSL --retry 3 -o "${work}/ffmpeg.tar.xz" "$FFMPEG_URL"
    echo "${FFMPEG_SHA256}  ${work}/ffmpeg.tar.xz" | sha256sum -c -
    tar -C "$work" -xJf "${work}/ffmpeg.tar.xz"
    (
        cd "${work}/ffmpeg-${FFMPEG_VERSION}"
        ./configure "${CONFIGURE_FLAGS[@]}"
        make -j"$(nproc)"
        make install
        # The GPL travels with the binaries: the licence texts plus where the unmodified
        # corresponding source is and how it was configured.
        local doc="${FFMPEG_PREFIX}/share/doc/ffmpeg"
        mkdir -p "$doc"
        cp LICENSE.md COPYING.GPLv2 COPYING.GPLv3 COPYING.LGPLv2.1 COPYING.LGPLv3 "$doc/"
        {
            echo "FFmpeg ${FFMPEG_VERSION}, unmodified upstream release"
            echo "source: ${FFMPEG_URL}"
            echo "sha256: ${FFMPEG_SHA256}"
            echo "signed by: ${FFMPEG_SIGNING_KEY_FPR}"
            echo "configure: ${CONFIGURE_FLAGS[*]}"
        } >"${doc}/SOURCE"
    )
    rm -rf "$work"
}

cmd_register() {
    [[ -x "${FFMPEG_PREFIX}/bin/ffmpeg" ]] || die "${FFMPEG_PREFIX}/bin/ffmpeg is missing"
    echo "${FFMPEG_PREFIX}/lib" >/etc/ld.so.conf.d/opentranscribe-ffmpeg.conf
    ldconfig
    ln -sf "${FFMPEG_PREFIX}/bin/ffmpeg" /usr/local/bin/ffmpeg
    ln -sf "${FFMPEG_PREFIX}/bin/ffprobe" /usr/local/bin/ffprobe
}

# Prints "<object>: <missing soname>" for every unresolved NEEDED entry under the given paths.
unresolved_libs() {
    local obj
    for obj in "$@"; do
        ldd "$obj" 2>/dev/null | awk -v o="$obj" '/not found/ {print o ": " $1}'
    done
}

# Every PyAV in the image must link this tree: no wheel-bundled av.libs/ copy, and every
# extension module that links libavcodec resolves it under FFMPEG_PREFIX.
verify_pyav() {
    local avlibs av_ext linked exts=0 ours=0
    avlibs="$(find / -xdev -type d -name av.libs -path '*-packages/*' 2>/dev/null || true)"
    [[ -z "$avlibs" ]] || die "PyAV ships its own FFmpeg in:"$'\n'"${avlibs}"
    while IFS= read -r av_ext; do
        [[ -n "$av_ext" ]] || continue
        exts=$((exts + 1))
        linked="$(ldd "$av_ext" | awk '/libavcodec/ {print $3}')"
        [[ -n "$linked" ]] || continue
        [[ "$linked" == "${FFMPEG_PREFIX}/lib/"* ]] || die "${av_ext} links ${linked}, not ${FFMPEG_PREFIX}"
        ours=$((ours + 1))
    done < <(find / -xdev -path '*-packages/av/*.so' -type f 2>/dev/null || true)
    if ((exts > 0 && ours == 0)); then
        die "found ${exts} PyAV extension modules and none links libavcodec"
    fi
    echo "ffmpeg.sh: ${ours} of ${exts} PyAV extension modules link ${FFMPEG_PREFIX}"
}

# Prints the component names `ffmpeg -<kind>` lists: the second column of the rows below the
# "--" separator (encoders, muxers, filters), or the indented rows (protocols).
built_components() {
    local listing
    listing="$(ffmpeg -hide_banner "-$1")"
    if [[ "$1" == protocols ]]; then
        awk '/^  [a-z]/ {print $1}' <<<"$listing" | sort -u
    else
        awk 'seen {print $2} /^ *-+$/ {seen = 1}' <<<"$listing" | sort -u
    fi
}

# Fails unless every name on stdin is in the built set of `ffmpeg -<kind>`.
require_built() {
    local kind="$1" built name
    built="$(built_components "$kind")"
    while IFS= read -r name; do
        grep -qxF "$name" <<<"$built" || die "required ${kind%s} ${name} is not built in"
    done
}

cmd_required() {
    case "${1:-}" in
        encoders) printf '%s\n' "${REQUIRED_ENCODERS[@]}" ;;
        muxers) printf '%s\n' "${REQUIRED_MUXERS[@]}" ;;
        filters) printf '%s\n' "${REQUIRED_FILTERS[@]}" ;;
        protocols) printf '%s\n' "${REQUIRED_PROTOCOLS[@]}" ;;
        *) die "required: unknown kind '${1:-}'" ;;
    esac
}

cmd_verify() {
    local first missing distro
    # Captured whole and cut in the shell: `| head -n 1` under pipefail can SIGPIPE ffmpeg.
    first="$(ffmpeg -hide_banner -version)"
    first="${first%%$'\n'*}"
    [[ "$first" == "ffmpeg version ${FFMPEG_VERSION} "* ]] || die "ffmpeg on PATH reports: ${first}"

    missing="$(unresolved_libs "${FFMPEG_PREFIX}"/bin/* "${FFMPEG_PREFIX}"/lib/*.so.*)"
    [[ -z "$missing" ]] || die "unresolved libraries:"$'\n'"${missing}"

    printf '%s\n' "${REQUIRED_ENCODERS[@]}" | require_built encoders
    printf '%s\n' "${REQUIRED_MUXERS[@]}" | require_built muxers
    printf '%s\n' "${REQUIRED_FILTERS[@]}" | require_built filters
    printf '%s\n' "${REQUIRED_PROTOCOLS[@]}" | require_built protocols

    distro="$(dpkg-query -W -f '${Package}\n' 2>/dev/null | awk '/^(ffmpeg|libav(codec|format|filter|device|util)[0-9]+|libsw(scale|resample)[0-9]+|libpostproc[0-9]+)$/')"
    [[ -z "$distro" ]] || die "distro FFmpeg packages are installed:"$'\n'"${distro}"

    verify_pyav
    echo "ffmpeg.sh: verified FFmpeg ${FFMPEG_VERSION} at ${FFMPEG_PREFIX}"
}

# A subshell body, so the EXIT trap cleans up on every path without leaking into main.
cmd_check_signature() (
    local work signer actual
    command -v gpg >/dev/null || die "gpg is required"
    work="$(mktemp -d)"
    trap 'rm -rf "$work"' EXIT
    mkdir -m 700 "${work}/gnupg"
    curl -fsSL --retry 3 -o "${work}/ffmpeg.tar.xz" "$FFMPEG_URL"
    curl -fsSL --retry 3 -o "${work}/ffmpeg.tar.xz.asc" "${FFMPEG_URL}.asc"
    curl -fsSL --retry 3 -o "${work}/ffmpeg-devel.asc" "https://ffmpeg.org/ffmpeg-devel.asc"
    GNUPGHOME="${work}/gnupg" gpg --batch --quiet --import "${work}/ffmpeg-devel.asc"
    signer="$(GNUPGHOME="${work}/gnupg" gpg --batch --status-fd 1 \
        --verify "${work}/ffmpeg.tar.xz.asc" "${work}/ffmpeg.tar.xz" 2>/dev/null |
        awk '$2 == "VALIDSIG" {print $3}')"
    [[ "$signer" == "${FFMPEG_SIGNING_KEY_FPR// /}" ]] ||
        die "signature not valid for ${FFMPEG_SIGNING_KEY_FPR} (signer: ${signer:-none})"
    actual="$(sha256sum "${work}/ffmpeg.tar.xz")"
    actual="${actual%% *}"
    echo "signature: valid, key ${signer}"
    echo "sha256:    ${actual}"
    [[ "$actual" == "$FFMPEG_SHA256" ]] || die "sha256 differs from the pin ${FFMPEG_SHA256}"
    echo "pin:       matches"
)

main() {
    case "${1:-}" in
        build-packages) printf '%s\n' "${BUILD_PACKAGES[@]}" ;;
        runtime-packages) printf '%s\n' "${RUNTIME_PACKAGES[@]}" ;;
        install-build-packages) apt-get install -y --no-install-recommends "${BUILD_PACKAGES[@]}" ;;
        install-runtime-packages) apt-get install -y --no-install-recommends "${RUNTIME_PACKAGES[@]}" ;;
        build) cmd_build ;;
        register) cmd_register ;;
        verify) cmd_verify ;;
        required) cmd_required "${2:-}" ;;
        check-signature) cmd_check_signature ;;
        version) echo "$FFMPEG_VERSION" ;;
        -h | --help) usage ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
}

main "$@"
