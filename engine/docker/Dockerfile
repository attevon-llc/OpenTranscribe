# syntax=docker/dockerfile:1
# The engine image: the `ot-engine` binary, FFmpeg's shared libraries for the decoder child,
# and nothing else. Build from the REPOSITORY ROOT (the context carries backend/docker/ffmpeg.sh
# and engine/; engine/docker/Dockerfile.dockerignore keeps everything else out):
#
#   docker build -f engine/docker/Dockerfile -t opentranscribe-engine:dev .
#   docker build -f engine/docker/Dockerfile --build-arg ENGINE_FEATURES=cpu .   # CPU-only
#
# The default features build the driver-only CUDA backend (speakrs `cuda-rtx30`, exact sm_86
# cubins) beside the CPU one: no CUDA toolkit, cuDNN or cuBLAS is installed in any stage, the
# GPU comes from the NVIDIA container runtime at run time. The portable `cuda` flavour and
# the CTranslate2 flavour are later lanes (plan section 3.4).
#
# Patched upstream crates (owner decision 2026-12-05: local clones, no published fork) arrive as
# named build contexts, `--build-context scriptrs-src=/mnt/nvm/repos/scriptrs`, which
# scripts/engine-image-build.sh sets up (or compose `build.additional_contexts`). With none given,
# every crate comes from crates.io.
#
# Every FROM (except `scratch`) is pinned by digest; the rust tag must equal engine/rust-toolchain.toml
# (backend/tests/unit/test_engine_gates_wired.py checks both). To bump a base, resolve the tag
# to its digest in the registry and change tag and digest together.

# -----------------------------------------------------------------------------
# Stage 1: FFmpeg. backend/docker/ffmpeg.sh is the one home of the version, the sha256 it
# verifies, the configure flags and the package lists; all backend images call it too.
# -----------------------------------------------------------------------------
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS ffmpeg
COPY backend/docker/ffmpeg.sh /usr/local/bin/ot-ffmpeg
RUN apt-get update \
    && ot-ffmpeg install-build-packages \
    && rm -rf /var/lib/apt/lists/*
RUN ot-ffmpeg build

# -----------------------------------------------------------------------------
# Stage 2: build the binary.
# -----------------------------------------------------------------------------
# One empty default stage per patchable crate. A build context named like a stage replaces it
# (Docker docs, "Named contexts"), so an omitted context mounts an empty directory instead of
# failing, and the build below falls back to crates.io.
FROM scratch AS scriptrs-src
FROM scratch AS speakrs-src

FROM rust:1.97.1-slim-trixie@sha256:8e8cf8f7fd54a2d23d5a743b3a03f56e26b6c774276c33fa0595111704ebb15c AS build
ARG ENGINE_FEATURES=cuda-rtx30,cpu
WORKDIR /src
COPY engine/ engine/
WORKDIR /src/engine
# The registry and git caches are BuildKit cache mounts: they speed a rebuild and never enter
# an image layer. The target dir is a cache mount too, so the binary is copied out in the same
# RUN. rust-toolchain.toml is honoured, so the compiler is the pinned one.
#
# A patched crate is read through a read-only bind mount of its build context (not COPY: the
# clone's own target/ and .git would be copied into a layer) and handed to Cargo with a
# command-line [patch], so engine/Cargo.toml never names a host path. A path patch changes the
# lock file's source for that crate, so --locked is dropped exactly when a crate is patched.
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/usr/local/cargo/git \
    --mount=type=cache,target=/src/engine/target \
    --mount=type=bind,from=scriptrs-src,target=/patched/scriptrs \
    --mount=type=bind,from=speakrs-src,target=/patched/speakrs \
    set -eu; locked="--locked"; set --; \
    for crate in scriptrs speakrs; do \
      if [ -f "/patched/${crate}/Cargo.toml" ]; then \
        set -- "$@" --config "patch.crates-io.${crate}.path=\"/patched/${crate}\""; locked=""; \
      fi; \
    done; \
    cargo build --release ${locked} "$@" -p ot-engine-server --features "${ENGINE_FEATURES}" \
    && install -D target/release/ot-engine /out/ot-engine

# -----------------------------------------------------------------------------
# Stage 3: runtime. No shell tools beyond what the base ships; the engine is its own
# health check.
# -----------------------------------------------------------------------------
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS runtime
COPY backend/docker/ffmpeg.sh /usr/local/bin/ot-ffmpeg
# ca-certificates: `ot-engine models pull` runs in this image, and reqwest's rustls verifier
# (rustls-platform-verifier) reads the system roots; with none it refuses to build the client.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && ot-ffmpeg install-runtime-packages \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean
# `verify` fails the build on a wrong version, an unresolved library, a missing encoder or a
# distro FFmpeg package. Licence texts and the source record travel with the libraries.
COPY --from=ffmpeg /opt/ffmpeg/bin /opt/ffmpeg/bin
COPY --from=ffmpeg /opt/ffmpeg/lib /opt/ffmpeg/lib
COPY --from=ffmpeg /opt/ffmpeg/share/doc/ffmpeg /opt/ffmpeg/share/doc/ffmpeg
RUN ot-ffmpeg register && ot-ffmpeg verify

# 1000:999, the same non-root identity as the backend image, so a shared volume is writable by
# both (root CLAUDE.md, "Model Caching").
RUN groupadd -r appuser \
    && useradd -r -g appuser -G video -u 1000 -M -s /usr/sbin/nologin appuser

COPY --from=build /out/ot-engine /usr/local/bin/ot-engine

# The decoded-PCM spool (scratch.spool_dir). The compose named volume mounted here takes this
# owner when it is first created; without it the volume is root-owned and the non-root engine
# cannot write it (docker-compose.engine.yml).
RUN install -d -o 1000 -g 999 -m 0700 /var/lib/ot-engine/spool

# Which local branch and commit each patched crate was built from ("" = all from crates.io).
ARG ENGINE_PATCHED_CRATES=""
LABEL org.opentranscribe.engine.patched-crates="${ENGINE_PATCHED_CRATES}"

# HTTP (health, metrics) and gRPC; neither is published on the host (plan section 3.1).
EXPOSE 8710 8711
# `serve` and `healthcheck` arrive with the engine core; until then the binary prints its version.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["ot-engine", "healthcheck"]
ENTRYPOINT ["ot-engine"]
CMD ["serve"]
USER 1000:999
