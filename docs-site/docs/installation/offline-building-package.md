---
title: "Building the offline package"
description: "Build an OpenTranscribe offline package on an internet-connected machine: the builder script, its options, build time and size, the package layout, verification and transfer."
---

Part of [Offline / airgapped installation](./offline-installation.md). Installing the result is on [Installing and managing an offline installation](./offline-install-and-manage.md).

## Prerequisites

On the internet-connected build machine:

- A clone of the repository (`git clone https://github.com/attevon-llc/OpenTranscribe.git`)
- Docker (running) and Docker Compose v2+, plus `tar`, `xz` and `git`
- At least 80 GB free disk space (the script warns and asks to continue below that; plan for 100 GB)
- A fast connection for the image and model downloads
- An NVIDIA GPU is used for the model-download container by default (`--gpus all`, or `--gpus device=$GPU_DEVICE_ID` when that is set)

## Run the builder

```bash
./scripts/build/build-offline-package.sh [version] [--local]

# A version without the leading "v" (the script adds it); with none it uses the git short SHA
./scripts/build/build-offline-package.sh 2.0.1

# Package locally built images instead of pulling them from Docker Hub
./scripts/build/build-offline-package.sh 2.0.1 --local
```

The script:

1. Validates commands, Docker and disk space.
2. Pulls the images (or, with `--local`, uses yours): `davidamacey/opentranscribe-backend`, `-frontend` and `-docs` at `${OT_IMAGE_TAG:-latest}`, the engine image, and the infrastructure images read from `docker-compose.yml` (the pinned versions live there, not here).
3. Provisions the models with `scripts/ops/download-models.sh` against the build machine's model cache: the engine's pinned sets (verified, ungated, no account or token) and the NLTK corpora. There is no model to choose. The package also carries the [NVIDIA streaming models](../features/local-transcription-models.md#the-streaming-models-are-installed-by-default) (about 10 GB more on disk), so their licences' redistribution terms apply to a package you pass on; build with `OT_ENGINE_STREAMING_MODELS=false` to leave them out. Nothing else leaves them out: on a build machine whose environment or `.env` is lite or CPU-only (`DEPLOYMENT_MODE=lite`, `FORCE_CPU_MODE=true`, `DETECTED_DEVICE=cpu`, `DETECTED_DEVICE=mps`) the build stops and says so, before it pulls anything.
4. Builds the breached-password blocklist.
5. Packages the compose files, `.env.example`, `frontend/nginx.conf` and the scripts.
6. Creates checksums and `package-info.json`, then asks whether to compress.

Environment variables: `OT_IMAGE_TAG` pins the application image tag (the packaged `deploy/compose/docker-compose.offline.yml` is rewritten to the same tag); `INCLUDE_PASSWORD_BLOCKLIST=false` skips the breached-password list, otherwise a multi-hour, resumable, API-driven step.

:::warning
The script runs `rm -rf ./offline-package-build/linux` at the start of every run.
:::

## Compression, time and size

At the end the script asks `Do you want to compress the package now? (y/n)`.

| Choice | Result | Time |
|--------|--------|------|
| Compress (best for transfer) | `.tar.xz`, 15-20 GB, plus a `.sha256` | 30-60 minutes of `xz -9` on all threads |
| Skip | An uncompressed directory (about 60-65 GB) and a per-file `.sha256` | None |

Image pulling takes 10-20 minutes and model downloading 30-60 minutes, so a full build is 1-2 hours with compression and 30-90 minutes without. Sizes are dominated by the model sets (the script's banner estimates 5-40 GB of models); check `du -sh` on the output.

### Reusing an earlier model cache

A build downloads any model set its cache does not already hold. To start from the cache of an
earlier build, point `OFFLINE_MODEL_CACHE_SOURCE` at it (the directory that contains `engine/`):

```bash
OFFLINE_MODEL_CACHE_SOURCE=/path/to/earlier/models ./scripts/build/build-offline-package.sh 2.0.1
```

The builder hard-links the files into this build's `MODEL_CACHE_DIR` (a copy across filesystems), never
overwrites a file that is already there, and leaves out the licence acceptances, the tune and CUDA caches
and the provisioning marker. Then the normal download step runs: it fetches whatever is missing or does not
match its pinned checksum, and `models verify` re-hashes every set. Without the variable nothing changes.

To compress later:

```bash
cd offline-package-build/linux
tar -cf - opentranscribe-offline-v* | xz -9 -T0 > opentranscribe-offline-v{version}.tar.xz
sha256sum opentranscribe-offline-v*.tar.xz > opentranscribe-offline-v{version}.tar.xz.sha256
```

## Output

```text
offline-package-build/linux/
├── opentranscribe-offline-v{version}/                (uncompressed package directory)
├── opentranscribe-offline-v{version}.tar.xz          (if you chose to compress)
├── opentranscribe-offline-v{version}.tar.xz.sha256   (if compressed)
└── opentranscribe-offline-v{version}.sha256          (per-file checksums; only if you skipped compression)
```

Verify a compressed package:

```bash
cd offline-package-build/linux
sha256sum -c opentranscribe-offline-v*.tar.xz.sha256
```

## Package layout

```text
opentranscribe-offline-v{version}/
├── install.sh                          # install-offline-package.sh
├── uninstall.sh                        # uninstall-offline-package.sh
├── opentr-offline.sh                   # management wrapper (installed as opentr.sh)
├── docker-images/                      # one <image>.tar per image, plus metadata.json
├── models/
│   ├── engine/  nltk_data/  huggingface/
│   ├── password-blocklist/  opensearch-synonyms/
│   └── model_manifest.json
├── config/
│   ├── docker-compose.yml
│   ├── deploy/compose/docker-compose.offline.yml
│   ├── deploy/compose/docker-compose.gpu-scale.yml
│   ├── deploy/compose/docker-compose.engine-gpu.yml
│   └── nginx.conf
├── scripts/
│   ├── lib/                            # common.sh and the helpers it and install.sh source
│   ├── ops/fix-model-permissions.sh
│   └── layout-migration.sh
├── .env.example
├── checksums.sha256
├── package-info.json
└── README.md
```

There is no database dump in the package: Alembic creates the schema when the backend starts.

## Transfer

Move the `.tar.xz` and its `.sha256` (or, for an uncompressed build, the whole directory with rsync, a network share or an external drive) to the air-gapped machine by USB drive, network transfer or other physical media.
