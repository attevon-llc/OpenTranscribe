# Offline / Airgapped Installation

OpenTranscribe supports complete offline deployment for airgapped environments, secure facilities, or locations with limited internet access.

## Overview

In offline mode, OpenTranscribe operates without any internet connectivity:
- ✅ Transcription works fully offline
- ✅ Speaker diarization works offline — **only if the diarizer's weights were included in the
  package you built**. Neither engine can provision itself air-gapped: the native `diar-native`
  sidecar's ONNX/PLDA export and the in-process PyAnnote fork's weights both come from
  HuggingFace, and an offline machine has no route there. See
  [Including the native diarizer (diar-native)](#including-the-native-diarizer-diar-native)
  below.
- ✅ All AI models cached locally — **when fetched with `scripts/download-models.sh`**.
  Assembling the cache by hand omits the NLTK corpora; see the warning below.
- ✅ No external API calls
- 💡 Set `NLTK_OFFLINE=1` alongside `HF_HUB_OFFLINE=1` so a missing corpus fails
  fast naming the setup step, instead of hanging on a socket timeout.
- Not supported: YouTube downloads (requires internet)
- Not supported: Cloud LLM providers (use local LLM instead)

## Recommended: build and install the offline package

The maintained route is the packaged one. On an internet-connected checkout of the repository:

```bash
export HUGGINGFACE_TOKEN=hf_your_token_here
./scripts/build-offline-package.sh            # add --local to package locally built images
```

It pulls the images, downloads every model group (including the native diarizer export), and writes `offline-package-build/linux/opentranscribe-offline-v<version>.tar.xz` with a `.sha256` file (the package is tens of GB). On the air-gapped machine, extract it and run `sudo ./install.sh`; the installer loads the images, installs to `/opt/opentranscribe/` and copies the models. Then edit `/opt/opentranscribe/.env` and manage the stack with `sudo ./opentr.sh start` from `/opt/opentranscribe/` (that file is `scripts/opentr-offline.sh`, which builds the base plus offline compose chain for you). The repository's `README-OFFLINE.md` documents the package build, install, usage and maintenance in full.

## What the package contains

- The Docker images the stack needs. The list comes from your compose files, so it never goes stale: on the build machine run `docker compose -f docker-compose.yml config --images` (the object-store image is a digest-pinned Silo image; see [Object Storage](../operations/object-storage.md)).
- The AI models, fetched with `./scripts/download-models.sh ./models` (transcription, speaker detection, NLTK corpora, embeddings, redaction). Set `WHISPER_MODEL` first if you want a specific Whisper model. Search embeddings come from the engine's pinned model set, so no OpenSearch neural model is downloaded.
- The compose files, `.env.example`, helper scripts and `docker-compose.offline.yml`.

:::warning[Do not assemble the model cache by hand]
Fetching only the Whisper and PyAnnote weights yourself **omits the NLTK corpora** that the sentence splitter and topic extraction load at runtime. On an airgapped host those fetches do not fail fast, so transcripts are chunked by a regex fallback and keyword extraction keeps common words. It also skips the native diarizer export described below. To fetch just the corpora: `python3 scripts/download-models.py --only nltk`.
:::

:::warning[Copy `nltk_data` as real files, never as hardlinks]
NLTK 3.10 and later refuse to read any corpus file with more than one hardlink (`Security Violation [pathsec.open]: refusing multiply-linked file`), so a cache seeded with `cp -al`, `rsync --link-dest` or a deduplicating copy breaks the NLTK corpora (the large Hugging Face and torch caches are fine to hardlink). `download-models.py` and `./opentr.sh start` give each linked file its own copy. On a read-only directory, the NLTK step fails and prints the command to run. Restart the backend and workers afterwards.
:::

### Which speaker models are fetched

The PyAnnote step fetches every model the backend can load in-process, without running them:
`pyannote/speaker-diarization-community-1` (diarization) and
`pyannote/wespeaker-voxceleb-resnet34-LM` (voiceprints, used whenever the native sidecar is
unavailable) are required. `pyannote/speaker-diarization-3.1` (a last-resort diarization
fallback, plus the `pyannote/segmentation-3.0` repo it names) and `pyannote/embedding` (only
for installs still on 512-dimension voiceprints) are fetched when your token has accepted
their agreements on Hugging Face; if not, the download still succeeds and the summary lists
them under `optional_unavailable`.

### Including the native diarizer (diar-native)

The **native diarization engine** (`diar-native`, the default `local` diarizer as of v0.5.0 —
see [Speaker Diarization](../features/speaker-diarization.md#native-diarization-engine-new-in-v050))
needs an ONNX/PLDA export that `diar-server` produces from PyAnnote's weights. A cache assembled
by hand ships no `diar-native` model set at all. That is not fatal — without it, diarization falls
back to the in-process PyAnnote engine (with a warning per run, or a failed task if **Require
Diarization Sidecar** / `ENGINE_DIARIZER_REQUIRE_SIDECAR=true` is on) — but it means an air-gapped
install with no native sidecar unless you provision one before disconnecting.

`scripts/build-offline-package.sh` handles `diar-native`:
- `download_models()` mounts a `diar-native` model-cache directory into the backend container
  and runs `scripts/download-models.py` with no filter, which includes the `diar-native` group
  — this shells out to `diar-server provision-models` with the **same** `HUGGINGFACE_TOKEN` used
  for every other model, producing the export on the build machine (which has internet access).
- The export is copied into the package at `models/diar-native/`, and
  `docker-compose.diar-native.yml` is copied into `config/` so the offline install can load the
  sidecar with nothing else to fetch.
- `scripts/opentr-offline.sh` (installed as `opentr.sh` under `/opt/opentranscribe/`) auto-loads that
  overlay whenever `models/diar-native/` is non-empty on the target machine — there is no
  network route for it to check `HUGGINGFACE_TOKEN` and provision on the fly the way the
  connected install's lifespan hook does, so a populated export is the **only** signal it can
  act on.
- If `HUGGINGFACE_TOKEN` lacks access to
  [pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)
  when you run the build script, it copies nothing and prints a warning rather than failing the
  whole build — the resulting package still works, just on the PyAnnote fallback instead of the
  native engine.

## Offline Configuration

The `docker-compose.offline.yml` file makes the stack run from what is already on the machine:

- `pull_policy: never` on every service, so only pre-loaded images are used
- `HF_HUB_OFFLINE=1` and `NLTK_OFFLINE=1` on the model-using workers, so a missing model or corpus fails fast instead of hanging on the network
- Models are read from `MODEL_CACHE_DIR` (`huggingface`, `torch`, `nltk_data`, `sentence-transformers`)

It does not disable the download worker or block outbound traffic; features that need the internet (media URL downloads, cloud ASR, cloud LLM providers) simply fail without a connection.

## Local LLM for Offline AI Features

To use AI summarization in offline mode, deploy a local LLM:

### Option 1: vLLM

```bash
# On separate GPU (recommended)
docker run --gpus '"device=0"' -p 8000:8000 \
  vllm/vllm-openai:latest \
  --model <a model you downloaded in advance>
```

### Option 2: Ollama

```bash
# Install Ollama
curl -fsSL https://ollama.com/install.sh | sh

# Pull model (on internet machine, then copy)
ollama pull <model>
```

Configure the provider in **Settings > AI & Chat > LLM Provider Configuration** (the supported route), or as a `.env` fallback:
```bash
LLM_PROVIDER=vllm  # or ollama
VLLM_BASE_URL=http://your-server:8000/v1
```

## Updating an offline installation

Build a new package on the internet-connected machine, transfer it and run its installer again.

## Verification

```bash
sudo ./opentr.sh status
sudo ./opentr.sh logs backend
```

Then upload a test file through the web UI.

## Limitations

- Cannot download YouTube videos
- Cannot use cloud LLM providers or cloud ASR providers
- Cannot auto-update models
- Cannot provision (or re-provision) the native diarizer's weights on the air-gapped machine —
  build the package with `scripts/build-offline-package.sh` and a valid `HUGGINGFACE_TOKEN` so
  `models/diar-native/` ships already populated (see above), or accept the automatic fallback
  to the in-process PyAnnote engine
## Next Steps

- [Docker Compose Installation](./docker-compose.md)
- [HuggingFace Setup](./huggingface-setup.md)
- [LLM Integration](../features/llm-integration.md)
