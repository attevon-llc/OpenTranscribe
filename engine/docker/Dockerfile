# syntax=docker/dockerfile:1
# The engine image: the `ot-engine` binary, FFmpeg's shared libraries for the decoder child,
# and nothing else. Build from the REPOSITORY ROOT (the context carries backend/docker/ffmpeg.sh
# and engine/; engine/docker/Dockerfile.dockerignore keeps everything else out):
#
#   docker build -f engine/docker/Dockerfile -t opentranscribe-engine:dev .
#   docker build -f engine/docker/Dockerfile --target runtime-cpu --build-arg ENGINE_FEATURES=cpu .   # CPU image
#
# The default features build the driver-only CUDA backend (speakrs `cuda-rtx30`, exact sm_86
# cubins) beside the CPU one: no CUDA toolkit or cuDNN is installed in any stage, only the one
# cuBLASLt library cudakit opens (stage 1b); the driver comes from the NVIDIA container runtime
# at run time. The portable `cuda` flavour and
# the CTranslate2 flavour are later lanes.
#
# Patched upstream crates (owner decision 2026-12-05: no published fork) are built from the
# crates.io package plus the patch files committed under engine/upstream/patches/, applied in the
# build stage below, so a plain `docker build` (and compose's build) needs no host path. A named
# build context, `--build-context scriptrs-src=<clone>`, replaces that for a crate whose patch is
# being developed (scripts/engine/engine-image-build.sh with ENGINE_PATCH_SCRIPTRS=<clone>).
#
# Every FROM (except `scratch`) is pinned by digest; the rust tag must equal engine/rust-toolchain.toml
# (backend/tests/unit/test_engine_gates_wired.py checks both). To bump a base, resolve the tag
# to its digest in the registry and change tag and digest together.

# -----------------------------------------------------------------------------
# Stage 1: FFmpeg. backend/docker/ffmpeg.sh is the one home of the version, the sha256 it
# verifies, the configure flags and the package lists; all backend images call it too. The
# `engine` profile has no network protocols, no OpenSSL and no libavdevice.
# -----------------------------------------------------------------------------
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS ffmpeg-deps
COPY backend/docker/ffmpeg.sh /usr/local/bin/ot-ffmpeg
RUN apt-get update \
    && ot-ffmpeg install-build-packages engine \
    && rm -rf /var/lib/apt/lists/*

FROM ffmpeg-deps AS ffmpeg
# Parallel make jobs of the FFmpeg build; empty = every core. A shared host caps it.
ARG FFMPEG_MAKE_JOBS=""
RUN ot-ffmpeg build engine

# The `test` profile (never part of the image): the engine's build plus the lavfi device and the
# fixture components the engine's tests make their media with. `engine`'s package list is the
# test profile's too, so the apt layer above is shared. Built only on request:
# scripts/engine/engine-test-ffmpeg.sh runs `docker build --target ffmpeg-test-export` and unpacks the
# result for OT_ENGINE_TEST_FFMPEG (engine-cargo-hook.sh test, CI).
FROM ffmpeg-deps AS ffmpeg-test
ARG FFMPEG_MAKE_JOBS=""
RUN ot-ffmpeg build test && ot-ffmpeg register && ot-ffmpeg verify test

FROM scratch AS ffmpeg-test-export
COPY --from=ffmpeg-test /opt/ffmpeg /

# -----------------------------------------------------------------------------
# Stage 1b: cuBLAS. Native Whisper and the encoders (gender, text) run their GEMMs through
# cudakit, which opens BOTH libraries at run time through the ldconfig cache: libcublas.so.12 or
# .13 (the classic handle API: every device text role, embeddings, rerank, toxicity and PII, fails
# to load without it: "could not load the cuBLAS shared library") and libcublasLt.so.12 or .13
# (the planner; libcublas.so.13 itself needs it); speakrs and scriptrs need neither. The image
# installs no CUDA toolkit, so both come from NVIDIA's own redistributable wheel
# (pypi.org/project/nvidia-cublas, the CUDA 13 build the host toolkit's parity runs used,
# 13.10.0.20), pinned by sha256. They need nothing beyond glibc (readelf NEEDED: librt, libpthread,
# libdl, libm, libc, plus each other; RPATH $ORIGIN). Licence: NVIDIA CUDA EULA, which lists cuBLAS
# among the redistributable runtime files; its text travels with it. The runtime stage fails the
# build unless both resolve.
# -----------------------------------------------------------------------------
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS cublas
ARG CUBLAS_WHEEL_URL=https://files.pythonhosted.org/packages/b4/12/16628161ed8c109c8c73b38167df50cbc630a8a6e6548e2534d461526c3c/nvidia_cublas-13.10.0.20-py3-none-manylinux1_x86_64.manylinux_2_5_x86_64.whl
ARG CUBLAS_WHEEL_SHA256=dcc6d63884c53d07e267ce7e6feac17b2538cebaafec5db865736c3e28e4dc84
# A failed download or checksum inside a pipe must fail the build (hadolint DL4006).
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL --retry 3 -o /tmp/cublas.whl "${CUBLAS_WHEEL_URL}" \
    && echo "${CUBLAS_WHEEL_SHA256}  /tmp/cublas.whl" | sha256sum -c - \
    && mkdir -p /opt/cublas/lib /opt/cublas/share/doc \
    && unzip -q -j -d /opt/cublas/lib /tmp/cublas.whl \
        'nvidia/cu13/lib/libcublas.so.13' 'nvidia/cu13/lib/libcublasLt.so.13' \
    && unzip -q -j -d /opt/cublas/share/doc /tmp/cublas.whl '*/licenses/License.txt' \
    && rm /tmp/cublas.whl

# -----------------------------------------------------------------------------
# Stage 2: build the binary.
# -----------------------------------------------------------------------------
# One empty default stage per patchable crate. A build context named like a stage replaces it
# (Docker docs, "Named contexts"), so an omitted context mounts an empty directory instead of
# failing, and the build below falls back to crates.io.
FROM scratch AS scriptrs-src
FROM scratch AS speakrs-src
FROM scratch AS cudakit-src

FROM rust:1.97.1-slim-trixie@sha256:8e8cf8f7fd54a2d23d5a743b3a03f56e26b6c774276c33fa0595111704ebb15c AS build
ARG ENGINE_FEATURES=cuda-rtx30,cpu
# Parallel rustc jobs of the engine build; empty = cargo's default (every core). A shared host
# caps it (`ENGINE_BUILD_JOBS=8 ./opentr.sh start dev --with-engine`).
ARG ENGINE_BUILD_JOBS=""
# The target cache is keyed per source tree. A cache mount's `id` defaults to its `target` (Docker
# docs, "RUN --mount=type=cache"), so without one every checkout and worktree shared a single
# /src/engine/target, and cargo's mtime fingerprints of path crates then trusted another tree's
# artifacts: a crate whose content changed but whose files were not newer than the cached output
# shipped STALE (two engine stack starts failed on it). ENGINE_TARGET_CACHE_ID names the tree
# (scripts/engine/engine-image-build.sh and docker-compose.yml pass the checkout's path); an empty one is
# refused rather than falling back to the shared cache. `sharing=locked` makes two builds of one
# tree take turns instead of writing the same target dir at once. The registry and git caches hold
# content-addressed downloads, so they stay shared.
ARG ENGINE_TARGET_CACHE_ID=""
RUN test -n "${ENGINE_TARGET_CACHE_ID}" \
    || { echo "ENGINE_TARGET_CACHE_ID is empty: build with scripts/engine/engine-image-build.sh or compose" >&2; exit 1; }
# git: `cargo xtask upstream vendor` applies the committed upstream patches with `git apply`.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY engine/ engine/
# ot-engine-audio's build script reads the pinned FFmpeg version from here.
COPY backend/docker/ffmpeg.sh backend/docker/ffmpeg.sh
WORKDIR /src/engine
# The registry and git caches are BuildKit cache mounts: they speed a rebuild and never enter
# an image layer. The target dir is a cache mount too, so the binary is copied out in the same
# RUN. rust-toolchain.toml is honoured, so the compiler is the pinned one.
#
# Patched upstream crates (engine/upstream/pins.toml): `cargo fetch --locked` takes every crate at
# the version and checksum Cargo.lock pins, then `cargo xtask upstream vendor` copies each patched
# crate's crates.io package to /work/patched/<crate> and applies the ledger's patch files in order,
# each checked against its sha256 first. No host path and no clone is involved. A named build
# context of the same crate (a local clone, while a patch is being developed) replaces the vendored
# copy (cudakit's crate sits at crates/cudakit of its clone, its `package_dir` in pins.toml).
# Either reaches Cargo as a command-line [patch], so engine/Cargo.toml never names a path.
#
# A path patch drops that crate's registry source from Cargo.lock, so a patched build runs
# --offline instead of --locked (nothing can be fetched or re-resolved), and afterwards every lock
# entry other than the patched crates' must be what was committed, or the build fails.
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/usr/local/cargo/git \
    --mount=type=cache,id=${ENGINE_TARGET_CACHE_ID},target=/src/engine/target,sharing=locked \
    --mount=type=bind,from=scriptrs-src,target=/patched/scriptrs \
    --mount=type=bind,from=speakrs-src,target=/patched/speakrs \
    --mount=type=bind,from=cudakit-src,target=/patched/cudakit \
    set -eu; \
    cargo fetch --locked; \
    cargo run --locked --offline -q -p xtask -- upstream vendor \
      --registry-src /usr/local/cargo/registry/src --out /work/patched; \
    cp Cargo.lock /work/Cargo.lock.committed; \
    set --; patched=""; \
    for entry in scriptrs: speakrs: cudakit:crates/cudakit; do \
      crate="${entry%%:*}"; sub="${entry#*:}"; clone="/patched/${crate}${sub:+/${sub}}"; \
      if [ -f "${clone}/Cargo.toml" ]; then src="${clone}"; \
      elif [ -f "/work/patched/${crate}/Cargo.toml" ]; then src="/work/patched/${crate}"; \
      else continue; fi; \
      set -- "$@" --config "patch.crates-io.${crate}.path=\"${src}\""; patched="${patched} ${crate}"; \
    done; \
    if [ -z "${patched}" ]; then mode="--locked"; else mode="--offline"; fi; \
    cargo build --release "${mode}" ${ENGINE_BUILD_JOBS:+--jobs "${ENGINE_BUILD_JOBS}"} "$@" \
      -p ot-engine-server --features "${ENGINE_FEATURES}"; \
    others() { awk -v drop="${patched} " 'BEGIN { RS = ""; ORS = "\n\n" } \
      { split($0, line, "\n"); name = line[2]; sub(/^name = "/, "", name); sub(/"$/, "", name); \
        if (index(drop, " " name " ") == 0) print }' "$1"; }; \
    others /work/Cargo.lock.committed > /work/lock.committed; \
    others Cargo.lock > /work/lock.built; \
    if ! cmp -s /work/lock.committed /work/lock.built; then \
      echo "the patched crates moved other Cargo.lock entries:" >&2; \
      diff /work/lock.committed /work/lock.built >&2 || true; exit 1; \
    fi; \
    install -D target/release/ot-engine /out/ot-engine

# -----------------------------------------------------------------------------
# Stage 3: runtime. No shell tools beyond what the base ships; the engine is its own
# health check. `runtime-base` is everything both images share; `runtime-cpu` is the CPU image
# (no cuBLAS, no CUDA library of any kind; build with --target runtime-cpu and ENGINE_FEATURES=cpu)
# and `runtime`, the last stage and so the default target, adds cuBLAS for the CUDA images.
# -----------------------------------------------------------------------------
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS runtime-base

# OCI annotations for container metadata and compliance: the same block, and the same SPDX
# identifier, as the other production Dockerfiles (issue #886; the licence label is the only
# way a scan of the image learns its licence).
LABEL org.opencontainers.image.title="OpenTranscribe Engine" \
      org.opencontainers.image.description="Native media, transcription and diarization engine for OpenTranscribe" \
      org.opencontainers.image.vendor="OpenTranscribe" \
      org.opencontainers.image.authors="OpenTranscribe" \
      org.opencontainers.image.licenses="AGPL-3.0-only" \
      org.opencontainers.image.source="https://github.com/attevon-llc/OpenTranscribe" \
      org.opencontainers.image.documentation="https://github.com/attevon-llc/OpenTranscribe/blob/master/README.md"

COPY backend/docker/ffmpeg.sh /usr/local/bin/ot-ffmpeg
# ca-certificates: `ot-engine models pull` runs in this image, and reqwest's rustls verifier
# (rustls-platform-verifier) reads the system roots; with none it refuses to build the client.
# `apt-get upgrade -y` takes Debian's security fixes that landed after the pinned base digest
# (the first v0.7.0 scan found fixed libc6/libzstd1 HIGHs here). APT_SECURITY_REFRESH is the
# cache key, as in backend/Dockerfile.prod: Docker caches a RUN by its text, so without a
# changing ARG this layer would be built once and reused forever. engine-image-build.sh passes
# the build date; the default keeps a bare `docker build` reproducible.
ARG APT_SECURITY_REFRESH=unset
RUN echo "apt security refresh: ${APT_SECURITY_REFRESH}" \
    && apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates \
    && ot-ffmpeg install-runtime-packages engine \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean
# `verify` fails the build on a wrong version, an unresolved library, a missing encoder, muxer,
# filter or protocol, a protocol beyond file and pipe, or a distro FFmpeg package. Licence texts and the source record travel with the libraries.
COPY --from=ffmpeg /opt/ffmpeg/bin /opt/ffmpeg/bin
COPY --from=ffmpeg /opt/ffmpeg/lib /opt/ffmpeg/lib
COPY --from=ffmpeg /opt/ffmpeg/share/doc/ffmpeg /opt/ffmpeg/share/doc/ffmpeg
RUN ot-ffmpeg register && ot-ffmpeg verify engine

# 1000:999, the same non-root identity as the backend image, so a shared volume is writable by
# both (root CLAUDE.md, "Model Caching").
RUN groupadd -r appuser \
    && useradd -r -g appuser -G video -u 1000 -M -s /usr/sbin/nologin appuser

COPY --from=build /out/ot-engine /usr/local/bin/ot-engine

# The decoded-PCM spool (scratch.spool_dir). The compose named volume mounted here takes this
# owner when it is first created; without it the volume is root-owned and the non-root engine
# cannot write it (docker-compose.engine.yml).
RUN install -d -o 1000 -g 999 -m 0700 /var/lib/ot-engine/spool
# The playback cache (playback.cache_dir, the `playback_cache` volume): the same reason.
RUN install -d -o 1000 -g 999 -m 0700 /scratch/playback

# Which local clone, branch and commit replaced a crate's committed patches ("" = every patched
# crate from crates.io plus engine/upstream/patches, as engine/upstream/pins.toml lists them).
ARG ENGINE_PATCHED_CRATES=""
LABEL org.opentranscribe.engine.patched-crates="${ENGINE_PATCHED_CRATES}"

# HTTP (health, metrics) and gRPC; neither is published on the host.
EXPOSE 8710 8711
# `serve` and `healthcheck` arrive with the engine core; until then the binary prints its version.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["ot-engine", "healthcheck"]
ENTRYPOINT ["ot-engine"]
CMD ["serve"]

FROM runtime-base AS runtime-cpu
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# The CPU image carries no CUDA library: a build with a cuda feature (or a stray link) fails here.
RUN ! ldd /usr/local/bin/ot-engine | grep -Eiq 'cuda|cublas|cudnn|nvidia' \
    && ! ldconfig -p | grep -Eiq 'libcuda|libcublas|libcudnn'
USER 1000:999

FROM runtime-base AS runtime
COPY --from=cublas /opt/cublas /opt/cublas
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
RUN echo /opt/cublas/lib > /etc/ld.so.conf.d/ot-cublas.conf \
    && ldconfig \
    && for lib in libcublas.so.13 libcublasLt.so.13; do \
         ldconfig -p | grep -q "${lib} " || { echo "${lib} is not in the ldconfig cache" >&2; exit 1; }; \
       done \
    && ! ldd /opt/cublas/lib/libcublas.so.13 | grep -q 'not found'
USER 1000:999
