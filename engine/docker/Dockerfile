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
# Every FROM is pinned by digest; the rust tag must equal engine/rust-toolchain.toml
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
FROM rust:1.97.1-slim-trixie@sha256:8e8cf8f7fd54a2d23d5a743b3a03f56e26b6c774276c33fa0595111704ebb15c AS build
ARG ENGINE_FEATURES=cuda-rtx30,cpu
WORKDIR /src
COPY engine/ engine/
WORKDIR /src/engine
# The registry and git caches are BuildKit cache mounts: they speed a rebuild and never enter
# an image layer. The target dir is a cache mount too, so the binary is copied out in the same
# RUN. rust-toolchain.toml is honoured, so the compiler is the pinned one.
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/usr/local/cargo/git \
    --mount=type=cache,target=/src/engine/target \
    cargo build --release --locked -p ot-engine-server --features "${ENGINE_FEATURES}" \
    && install -D target/release/ot-engine /out/ot-engine

# -----------------------------------------------------------------------------
# Stage 3: runtime. No shell tools beyond what the base ships; the engine is its own
# health check.
# -----------------------------------------------------------------------------
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS runtime
COPY backend/docker/ffmpeg.sh /usr/local/bin/ot-ffmpeg
RUN apt-get update \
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

# HTTP (health, metrics) and gRPC; neither is published on the host (plan section 3.1).
EXPOSE 8710 8711
# `serve` and `healthcheck` arrive with the engine core; until then the binary prints its version.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["ot-engine", "healthcheck"]
ENTRYPOINT ["ot-engine"]
CMD ["serve"]
USER 1000:999
