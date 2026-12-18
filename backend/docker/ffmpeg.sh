#!/bin/bash
# Build, install and check the FFmpeg the engine image and every backend image ship
# (engine/Dockerfile.prod, backend/Dockerfile.prod and .lite all call this; it is the
# only place the version, checksums, configure flags and component lists live).
#
# Why from source: Debian's ffmpeg carries CVEs Debian will not fix, and its dependency chain
# (libxml2, libbluray, librsvg, ...) carries more. This builds the signed upstream release with
# only what the application uses:
#   - every decoder, demuxer, parser and bitstream filter stays enabled: users upload arbitrary
#     media, and a muxer inserts whatever bitstream filter its input codec needs during a remux;
#   - encoders, muxers, filters and protocols are the REQUIRED_* lists below and nothing else.
#     backend/tests/unit/utils/test_ffmpeg_required_components.py keeps each list in step with what
#     the code names, and `verify` fails the image build if the binary lacks an entry;
#   - no device library, no ffplay, no docs. The engine profile has no network at all: the
#     decoder child runs with network syscalls denied and reads a pipe or a local file.
#
# Three profiles, one source release (`./configure --help` of the release lists every switch):
#   engine   the engine image. --disable-network, file and pipe only, no OpenSSL, no libavdevice.
#   backend  the backend images while their Python media code lives. It opens MinIO presigned
#            URLs (thumbnails, ffprobe, preprocessing, segment seeks) and yt-dlp may hand it
#            HLS, so it keeps the network protocols and OpenSSL for TLS, and libavdevice because
#            PyAV 18 links it (its setup.py FFMPEG_LIBRARIES), with no device compiled in.
#   test     NEVER shipped. The engine profile plus what the engine's test fixtures need and
#            the engine itself must not have: the lavfi input device (the tests make their media
#            with `-f lavfi -i sine=...` / `testsrc=...`) and the few extra encoders, muxers and
#            filters that fixture commands name (TEST_FIXTURE_* below). Same version, same
#            sources, same configure flags otherwise, so a test sees the codecs, muxers and
#            protocols the engine image has. scripts/engine/engine-test-ffmpeg.sh builds it (through the
#            image's `ffmpeg-test-export` stage) for `engine-cargo-hook.sh test` and CI; tests find
#            it through OT_ENGINE_TEST_FFMPEG. Why not checked-in fixtures: the tests need ~50
#            differently shaped sources, and a generated fixture can be made to fail by design
#            where a committed binary cannot be told from its intent.
#
# NVENC (h264_nvenc) is built into both: FFmpeg loads libnvidia-encode at run time through the
# nv-codec-headers loader, so a host without an NVIDIA GPU runs the same binary and only that
# encoder fails to open. The headers need driver >= NV_CODEC_HEADERS_MIN_DRIVER (their README).
#
# GPU playback (NVDEC decode, scale_cuda, NVENC) is built in the same way: --enable-nvdec adds the
# per-codec NVDEC hwaccels (libnvcuvid is loaded at run time too), and --enable-cuda-llvm compiles
# the CUDA filters' kernels (scale_cuda, hwupload_cuda) to PTX with clang, which the driver
# JIT-compiles for the card. clang is a build-stage package only. --enable-cuda-nvcc (the CUDA
# toolkit's compiler) and libnpp are nonfree and stay off: the build remains GPL.
#
# Source verification: FFMPEG_SHA256 is checked on every build. It was taken once from a tarball
# whose detached signature (ffmpeg-<v>.tar.xz.asc) verified with the FFmpeg release signing key,
# fingerprint FFMPEG_SIGNING_KEY_FPR, cross-checked against ffmpeg.org/download.html and
# keys.openpgp.org. nv-codec-headers publishes no signature; its tarball is pinned by sha256 and
# `check-signature` proves the tarball is exactly the tree of the upstream tag at the pinned
# commit on FFmpeg's own git server. To bump either: change the version, run
# `ffmpeg.sh check-signature` on a host with gpg and git, pin what it prints.
#
# Licence: --enable-gpl (libx264, the blackframe filter) and --enable-version3 (FFmpeg's configure
# requires it for OpenSSL 3 in a GPL build), so the result is GPL-3.0-or-later; never nonfree.
#
# Usage: ffmpeg.sh <command> [profile]      (run with --help for the list)
set -euo pipefail

FFMPEG_VERSION="9.1"
FFMPEG_SHA256="1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433"
# The fingerprint exactly as ffmpeg.org/download.html prints it, so it can be compared by eye.
FFMPEG_SIGNING_KEY_FPR="FCF9 86EA 15E6 E293 A564  4F10 B432 2F04 D676 58D8"
FFMPEG_PREFIX="/opt/ffmpeg"
FFMPEG_URL="https://ffmpeg.org/releases/ffmpeg-${FFMPEG_VERSION}.tar.xz"

# Video Codec SDK 13.0 headers: the newest line whose driver floor (570) is below the CUDA 13
# floor (580) the engine image already needs. FFmpeg 9 accepts >= 11.1 (configure, ffnvcodec).
NV_CODEC_HEADERS_VERSION="13.0.19.1"
NV_CODEC_HEADERS_SHA256="eab9d02d461035a4baded23d4f2e2834e5b17934820b79cea45baaf0c85383eb"
NV_CODEC_HEADERS_COMMIT="88fee5c37318c991a8762d423530f91681e32e3a"
NV_CODEC_HEADERS_MIN_DRIVER="570.0"
NV_CODEC_HEADERS_URL="https://github.com/FFmpeg/nv-codec-headers/releases/download/n${NV_CODEC_HEADERS_VERSION}/nv-codec-headers-${NV_CODEC_HEADERS_VERSION}.tar.gz"
NV_CODEC_HEADERS_GIT="https://git.videolan.org/git/ffmpeg/nv-codec-headers.git"

# Encoders the application asks for by name (where each comes from: the guard test). libwebp is
# the only WebP encoder FFmpeg has and thumbnails are WebP by default; the first source build left
# it out and every thumbnail failed while the build and the scans passed.
REQUIRED_ENCODERS=(
    pcm_s16le pcm_f32le aac libmp3lame
    libx264 h264_nvenc
    libwebp mjpeg png
    mov_text srt
    flac
)
# Muxers: the formats the code writes with -f, the containers its output names imply
# (.wav, .mp3, .m4a, .mp4, .mkv, the "original" audio download), HLS and segment for playback,
# and one muxer per upload extension, because a stitched multipart recording keeps its parts'
# extension. The engine refuses to serve media unless every encoder and muxer its recipes name is
# present (ot-engine-audio ffmpeg/verify.rs): libmp3lame, mov_text, srt, mp3, matroska, segment.
REQUIRED_MUXERS=(
    s16le f32le wav mp3 ipod mp4 mov matroska webm hls segment webp mjpeg
    3gp 3g2 f4v ogg oga ogv opus spx avi mp2 adts flac aiff asf mpegts mpeg vob ac3 eac3 flv amr
)
# Filters the code names, plus the ones the ffmpeg CLI and libavfilter insert by themselves
# (fftools/ffmpeg_filter.c: trim/atrim for -t, crop, transpose/hflip/vflip/rotate for a display
# matrix, format/aformat/scale for output formats, null/anull, apad; libavfilter/formats.c:
# scale, aresample and premultiply_dynamic as conversion filters). buffer/abuffer and their sinks
# are always built. aeval is Media.Redact's gain filter (mute or tone over the redacted spans,
# ot-engine-audio ffmpeg/redact.rs; https://ffmpeg.org/ffmpeg-filters.html#aeval).
REQUIRED_FILTERS=(
    fps blackframe metadata thumbnail scale aeval
    null anull format aformat aresample trim atrim crop transpose hflip vflip rotate apad
    premultiply_dynamic
    scale_cuda hwupload_cuda
)
REQUIRED_PROTOCOLS_ENGINE=(file pipe)

# The `test` profile's additions (names are the run-time ones; backend/tests/unit/
# test_engine_test_ffmpeg.py keeps them equal to what the engine's tests name, no more, no less).
# Encoders and filters for fixtures the engine's recipes never write; muxers for the checks that
# hash or discard a decode (-f md5, -f null) and the raw video probe. The two muxers that carry
# video need an encoder of their own: `-f null` wraps frames in wrapped_avframe and `-f rawvideo`
# writes them with rawvideo (ffmpeg: "Default encoder for format null ... is probably disabled").
TEST_FIXTURE_ENCODERS=(alac ac3 mp2 wmav2 pcm_s16be adpcm_ms mpeg4 wrapped_avframe rawvideo)
TEST_FIXTURE_MUXERS=(null md5 rawvideo)
TEST_FIXTURE_FILTERS=(sine testsrc testsrc2 color aevalsrc pan concat astats)
TEST_FIXTURE_INDEVS=(lavfi)
REQUIRED_PROTOCOLS_BACKEND=(file pipe http https tcp tls crypto httpproxy)

# The ./configure name of a component whose run-time name (the one `ffmpeg -muxers` prints and
# the code passes) differs: the source defines ff_<configure name>_muxer with .p.name "<name>".
declare -A CONFIGURE_NAME=(
    ["encoder:mov_text"]=movtext
    ["muxer:s16le"]=pcm_s16le
    ["muxer:f32le"]=pcm_f32le
    ["muxer:3gp"]=tgp
    ["muxer:3g2"]=tg2
    ["muxer:mpeg"]=mpeg1system
    ["muxer:vob"]=mpeg2vob
)

# Prints the given names of one kind as a comma-separated ./configure list.
configure_list() {
    local kind="$1" name key names=()
    shift
    for name in "$@"; do
        key="${kind}:${name}"
        names+=("${CONFIGURE_NAME[$key]:-$name}")
    done
    local IFS=,
    echo "${names[*]}"
}

COMMON_FLAGS=(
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
    --disable-indevs
    --disable-outdevs
    --disable-encoders
    "--enable-encoder=$(configure_list encoder "${REQUIRED_ENCODERS[@]}")"
    --disable-muxers
    "--enable-muxer=$(configure_list muxer "${REQUIRED_MUXERS[@]}")"
    --disable-filters
    "--enable-filter=$(configure_list filter "${REQUIRED_FILTERS[@]}")"
    --disable-protocols
    --enable-libx264
    --enable-libmp3lame
    --enable-libdav1d
    --enable-libwebp
    --enable-zlib
    --enable-bzlib
    --enable-lzma
    --enable-iconv
    --enable-ffnvcodec
    --enable-nvenc
    --enable-nvdec
    --enable-cuda-llvm
)
ENGINE_FLAGS=(
    --disable-network
    --disable-avdevice
    "--enable-protocol=$(configure_list protocol "${REQUIRED_PROTOCOLS_ENGINE[@]}")"
)
# The engine's flags with libavdevice back, the lavfi device compiled in and the fixture
# components added. `--enable-X=a,b` is additive in ./configure, so the REQUIRED_* lists of
# COMMON_FLAGS stay in force.
TEST_FLAGS=(
    --disable-network
    --enable-avdevice
    "--enable-indev=$(configure_list indev "${TEST_FIXTURE_INDEVS[@]}")"
    "--enable-encoder=$(configure_list encoder "${TEST_FIXTURE_ENCODERS[@]}")"
    "--enable-muxer=$(configure_list muxer "${TEST_FIXTURE_MUXERS[@]}")"
    "--enable-filter=$(configure_list filter "${TEST_FIXTURE_FILTERS[@]}")"
    "--enable-protocol=$(configure_list protocol "${REQUIRED_PROTOCOLS_ENGINE[@]}")"
)
BACKEND_FLAGS=(
    --enable-openssl
    "--enable-protocol=$(configure_list protocol "${REQUIRED_PROTOCOLS_BACKEND[@]}")"
)

# Package names are Debian trixie's.
COMMON_BUILD_PACKAGES=(
    build-essential ca-certificates clang curl nasm pkg-config xz-utils
    libx264-dev libmp3lame-dev libdav1d-dev libwebp-dev zlib1g-dev libbz2-dev liblzma-dev
)
COMMON_RUNTIME_PACKAGES=(
    libx264-164 libmp3lame0 libdav1d7 libwebp7 libwebpmux3 zlib1g libbz2-1.0 liblzma5
)

usage() {
    cat <<EOF
Usage: $(basename "$0") <command> [engine|backend|test]

Commands taking a profile (engine: no network, no OpenSSL, no libavdevice; backend: adds them;
test: the engine's build plus the lavfi device and the fixture components, never shipped):
  build-packages    print the apt packages the build needs
  runtime-packages  print the apt packages the built libraries link against
  install-build-packages, install-runtime-packages
                    apt-get install those lists (the caller runs apt-get update and cleans
                    the lists, as every other apt line in the Dockerfiles does)
  configure-flags   print the ./configure flags, one per line
  build             download FFmpeg ${FFMPEG_VERSION} and nv-codec-headers ${NV_CODEC_HEADERS_VERSION}, verify both
                    sha256s, build with FFMPEG_MAKE_JOBS parallel jobs (default: every core),
                    install to ${FFMPEG_PREFIX}
  verify            fail unless the installed tree is ${FFMPEG_VERSION}, every NEEDED library
                    resolves, every REQUIRED_* encoder, muxer, filter and protocol is built in
                    (the engine profile: no other protocol), no distro ffmpeg/libav* package is
                    installed, and every PyAV in the image links this tree, not a bundled copy

Commands without a profile:
  register          add ${FFMPEG_PREFIX}/lib to the loader cache and put ffmpeg/ffprobe on PATH
  required <kind>   print a REQUIRED_* list: encoders, muxers, filters, protocols-engine,
                    protocols-backend; or a TEST_FIXTURE_* list: test-encoders, test-muxers,
                    test-filters, test-indevs
  check-signature   (host-side, needs gpg and git) download the release, verify its detached
                    signature against the pinned signing-key fingerprint, compare the sha256 with
                    the pin; prove the nv-codec-headers tarball is the pinned upstream tag's tree
  version           print the pinned FFmpeg version
EOF
}

die() {
    echo "ffmpeg.sh: $*" >&2
    exit 1
}

# Sets the global PROFILE from the command's argument; no default, so a caller cannot get the
# wrong build silently.
take_profile() {
    case "${1:-}" in
        engine | backend | test) PROFILE="$1" ;;
        *) die "the command needs a profile: engine, backend or test" ;;
    esac
}

configure_flags() {
    printf '%s\n' "${COMMON_FLAGS[@]}"
    case "$PROFILE" in
        engine) printf '%s\n' "${ENGINE_FLAGS[@]}" ;;
        test) printf '%s\n' "${TEST_FLAGS[@]}" ;;
        backend) printf '%s\n' "${BACKEND_FLAGS[@]}" ;;
    esac
}

build_packages() {
    printf '%s\n' "${COMMON_BUILD_PACKAGES[@]}"
    [[ "$PROFILE" != backend ]] || echo libssl-dev
}

runtime_packages() {
    printf '%s\n' "${COMMON_RUNTIME_PACKAGES[@]}"
    [[ "$PROFILE" != backend ]] || echo libssl3t64
}

required_protocols() {
    if [[ "$PROFILE" == backend ]]; then
        printf '%s\n' "${REQUIRED_PROTOCOLS_BACKEND[@]}"
    else
        printf '%s\n' "${REQUIRED_PROTOCOLS_ENGINE[@]}"
    fi
}

cmd_required() {
    case "${1:-}" in
        encoders) printf '%s\n' "${REQUIRED_ENCODERS[@]}" ;;
        muxers) printf '%s\n' "${REQUIRED_MUXERS[@]}" ;;
        filters) printf '%s\n' "${REQUIRED_FILTERS[@]}" ;;
        protocols-engine) printf '%s\n' "${REQUIRED_PROTOCOLS_ENGINE[@]}" ;;
        protocols-backend) printf '%s\n' "${REQUIRED_PROTOCOLS_BACKEND[@]}" ;;
        test-encoders) printf '%s\n' "${TEST_FIXTURE_ENCODERS[@]}" ;;
        test-muxers) printf '%s\n' "${TEST_FIXTURE_MUXERS[@]}" ;;
        test-filters) printf '%s\n' "${TEST_FIXTURE_FILTERS[@]}" ;;
        test-indevs) printf '%s\n' "${TEST_FIXTURE_INDEVS[@]}" ;;
        *) die "required: unknown kind '${1:-}'" ;;
    esac
}

fetch_verified() {
    local url="$1" sha="$2" out="$3"
    curl -fsSL --retry 3 -o "$out" "$url"
    echo "${sha}  ${out}" | sha256sum -c -
}

cmd_build() {
    local work flags nvh
    work="$(mktemp -d)"
    fetch_verified "$FFMPEG_URL" "$FFMPEG_SHA256" "${work}/ffmpeg.tar.xz"
    fetch_verified "$NV_CODEC_HEADERS_URL" "$NV_CODEC_HEADERS_SHA256" "${work}/nvh.tar.gz"
    tar -C "$work" -xJf "${work}/ffmpeg.tar.xz"
    tar -C "$work" -xzf "${work}/nvh.tar.gz"
    nvh="${work}/nv-codec-headers-${NV_CODEC_HEADERS_VERSION}"
    # Headers and a .pc file only, into the scratch dir: nothing of them is installed in the image.
    make -C "$nvh" PREFIX="${work}/ffnvcodec" install
    mapfile -t flags < <(configure_flags)
    (
        cd "${work}/ffmpeg-${FFMPEG_VERSION}"
        PKG_CONFIG_PATH="${work}/ffnvcodec/lib/pkgconfig" ./configure "${flags[@]}"
        make -j"${FFMPEG_MAKE_JOBS:-$(nproc)}"
        make install
        # The GPL travels with the binaries: the licence texts plus where the unmodified
        # corresponding source is and how it was configured. The NVIDIA loader headers are
        # compiled in, so their MIT notices travel too.
        local doc="${FFMPEG_PREFIX}/share/doc/ffmpeg"
        mkdir -p "$doc"
        cp LICENSE.md COPYING.GPLv2 COPYING.GPLv3 COPYING.LGPLv2.1 COPYING.LGPLv3 "$doc/"
        local header
        for header in nvEncodeAPI.h dynlink_loader.h; do
            echo "== nv-codec-headers ${NV_CODEC_HEADERS_VERSION}: include/ffnvcodec/${header} =="
            sed -n '1,/\*\//p' "${nvh}/include/ffnvcodec/${header}"
        done >"${doc}/nv-codec-headers.LICENSE"
        {
            echo "FFmpeg ${FFMPEG_VERSION}, unmodified upstream release, profile ${PROFILE}"
            echo "source: ${FFMPEG_URL}"
            echo "sha256: ${FFMPEG_SHA256}"
            echo "signed by: ${FFMPEG_SIGNING_KEY_FPR}"
            echo "nv-codec-headers: ${NV_CODEC_HEADERS_URL} sha256 ${NV_CODEC_HEADERS_SHA256}"
            echo "NVENC needs NVIDIA driver >= ${NV_CODEC_HEADERS_MIN_DRIVER}"
            echo "configure: ${flags[*]}"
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

cmd_verify() {
    local first missing distro protocols
    # Captured whole and cut in the shell: `| head -n 1` under pipefail can SIGPIPE ffmpeg.
    first="$(ffmpeg -hide_banner -version)"
    first="${first%%$'\n'*}"
    [[ "$first" == "ffmpeg version ${FFMPEG_VERSION} "* ]] || die "ffmpeg on PATH reports: ${first}"

    missing="$(unresolved_libs "${FFMPEG_PREFIX}"/bin/* "${FFMPEG_PREFIX}"/lib/*.so.*)"
    [[ -z "$missing" ]] || die "unresolved libraries:"$'\n'"${missing}"

    # NVDEC: the decoder lists the cuda device type once its hwaccel is built in.
    grep -q '^ *Supported hardware devices:.* cuda' <<<"$(ffmpeg -hide_banner -h decoder=h264)" ||
        die "the h264 decoder has no NVDEC hwaccel (--enable-nvdec)"

    printf '%s\n' "${REQUIRED_ENCODERS[@]}" | require_built encoders
    printf '%s\n' "${REQUIRED_MUXERS[@]}" | require_built muxers
    printf '%s\n' "${REQUIRED_FILTERS[@]}" | require_built filters
    required_protocols | require_built protocols
    if [[ "$PROFILE" == test ]]; then
        printf '%s\n' "${TEST_FIXTURE_ENCODERS[@]}" | require_built encoders
        printf '%s\n' "${TEST_FIXTURE_MUXERS[@]}" | require_built muxers
        printf '%s\n' "${TEST_FIXTURE_FILTERS[@]}" | require_built filters
        printf '%s\n' "${TEST_FIXTURE_INDEVS[@]}" | require_built devices
    fi
    if [[ "$PROFILE" != backend ]]; then
        protocols="$(built_components protocols)"
        [[ "$protocols" == "$(required_protocols | sort -u)" ]] ||
            die "the ${PROFILE} build has protocols beyond file and pipe:"$'\n'"${protocols}"
    fi

    distro="$(dpkg-query -W -f '${Package}\n' 2>/dev/null | awk '/^(ffmpeg|libav(codec|format|filter|device|util)[0-9]+|libsw(scale|resample)[0-9]+|libpostproc[0-9]+)$/')"
    [[ -z "$distro" ]] || die "distro FFmpeg packages are installed:"$'\n'"${distro}"

    verify_pyav
    echo "ffmpeg.sh: verified FFmpeg ${FFMPEG_VERSION} (${PROFILE}) at ${FFMPEG_PREFIX}"
}

# Proves the pinned nv-codec-headers tarball is exactly the tree of the upstream tag, and that the
# tag points at the pinned commit, on FFmpeg's own git server (GitHub hosts only the tarball).
check_nv_codec_headers() {
    local work="$1" tag="n${NV_CODEC_HEADERS_VERSION}" commit actual
    curl -fsSL --retry 3 -o "${work}/nvh.tar.gz" "$NV_CODEC_HEADERS_URL"
    actual="$(sha256sum "${work}/nvh.tar.gz")"
    actual="${actual%% *}"
    [[ "$actual" == "$NV_CODEC_HEADERS_SHA256" ]] ||
        die "nv-codec-headers sha256 ${actual} differs from the pin ${NV_CODEC_HEADERS_SHA256}"
    git init -q --bare "${work}/nvh.git"
    git -C "${work}/nvh.git" fetch -q --depth 1 "$NV_CODEC_HEADERS_GIT" tag "$tag"
    commit="$(git -C "${work}/nvh.git" rev-parse "${tag}^{commit}")"
    [[ "$commit" == "$NV_CODEC_HEADERS_COMMIT" ]] ||
        die "tag ${tag} is commit ${commit}, not the pinned ${NV_CODEC_HEADERS_COMMIT}"
    mkdir "${work}/tag" "${work}/tarball"
    git -C "${work}/nvh.git" archive "$tag" | tar -x -C "${work}/tag"
    tar -x -C "${work}/tarball" --strip-components=1 -zf "${work}/nvh.tar.gz"
    diff -r "${work}/tag" "${work}/tarball" >/dev/null ||
        die "the nv-codec-headers tarball differs from the tree of tag ${tag}"
    echo "nv-codec-headers ${NV_CODEC_HEADERS_VERSION}: sha256 matches the pin, tree equals tag ${tag} (${commit})"
}

# A subshell body, so the EXIT trap cleans up on every path without leaking into main.
cmd_check_signature() (
    local work signer actual
    command -v gpg >/dev/null || die "gpg is required"
    command -v git >/dev/null || die "git is required"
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
    check_nv_codec_headers "$work"
)

main() {
    local command="${1:-}"
    case "$command" in
        build-packages | runtime-packages | install-build-packages | install-runtime-packages | \
            configure-flags | build | verify) take_profile "${2:-}" ;;
    esac
    case "$command" in
        build-packages) build_packages ;;
        runtime-packages) runtime_packages ;;
        install-build-packages) mapfile -t pkgs < <(build_packages) && apt-get install -y --no-install-recommends "${pkgs[@]}" ;;
        install-runtime-packages) mapfile -t pkgs < <(runtime_packages) && apt-get install -y --no-install-recommends "${pkgs[@]}" ;;
        configure-flags) configure_flags ;;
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
