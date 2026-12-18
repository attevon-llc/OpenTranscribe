---
title: Engine
description: The v0.7.0 Rust engine that runs every stack, how it picks its GPU, its secret and models, and how to check it
---

`ot-engine` is the v0.7.0 Rust service that does the media and ML work: decoding, transcription
(Whisper and Parakeet), speaker detection and voiceprints, word alignment, the search embeddings,
reranking, personal-data detection, live sessions and playback. It is the only processing path in every stack
(dev, prod, nginx, PKI, offline, lite). There is no Python media or ML pipeline behind it and no
fallback: if the engine is missing or not ready, jobs fail visibly with the engine's error instead
of being served by something else. The Python side keeps its APIs, routing and Celery jobs.

## Start it

```bash
./scripts/ops/download-models.sh                          # once: provision the engine models (see below)
./opentr.sh start dev                                 # the engine starts with the stack
./opentr.sh start dev --gpu-device 1                  # the engine and the other AI workers on GPU 1
./opentr.sh start dev --fresh try1                    # an isolated copy of the whole stack
```

`ot-engine` is a service in `docker-compose.yml`. There is no flag to turn it on or off
(the `--with-engine` and `--no-engine` flags of earlier builds are removed, and so is the
separate diarization sidecar of v0.5.0 to v0.6.x). The backend and every Celery worker carry
`OT_ENGINE_URL=http://ot-engine:8710`, `OT_ENGINE_INTERNAL_SECRET_FILE` and the compose secret `ot_engine_internal_secret`.
`deploy/compose/docker-compose.engine-gpu.yml` adds the GPU reservation whenever the NVIDIA runtime is present and
the stack is not lite or `--cpu`; otherwise the engine runs on CPU.

| Detail | Behaviour |
|---|---|
| Port | None published. The engine listens on `:8710` (HTTP) and `:8711` (gRPC) inside the compose network. |
| GPU | One card, `ENGINE_GPU_DEVICE_ID` (default `GPU_DEVICE_ID`, else 1), reserved through `deploy/compose/docker-compose.engine-gpu.yml`. `--gpu-device N` moves it with the rest. A card in `OT_FORBIDDEN_GPUS` (default `0`) is refused by `./opentr.sh`, and the engine itself refuses to open it: opentr.sh passes the card and the forbidden cards as PCI bus ids (`gpu.declared`, `gpu.forbidden`), which the engine checks against the identity the driver reports. |
| Shared card | Nothing to set: the engine samples NVML every `observability.nvml_sample_ms` and takes what other processes hold off its VRAM budget, giving it back when they exit. Models load on demand and idle ones are evicted (backfill first, then bulk, interactive, live) to make room. `ENGINE_RESERVED_EXTERNAL_MB` reserves more on top for a neighbour too bursty for the sample. |
| `--fresh` | The service, the spool volume, the secret file, the models directory and the image tag are all per deployment, under `.fresh/<name>/engine/`. |
| Image | Prod: `davidamacey/opentranscribe-engine:${OT_IMAGE_TAG:-latest}`; `./opentr.sh start prod --build` builds it. Offline: the same name, `pull_policy: never`. Dev builds `opentranscribe-engine:dev` (`OT_ENGINE_IMAGE` overrides; `ENGINE_BUILD_JOBS` limits build parallelism). |

## The internal secret

The engine refuses an HTTP call without `Authorization: Bearer <secret>`. The
secret is a file, `./secrets/ot_engine_internal_secret` (32 random bytes as hex, mode 0600, created
only when missing and never printed; `OT_ENGINE_SECRET_FILE` moves it). Every launcher
(`opentr.sh`, `opentranscribe.sh`, `setup-opentranscribe.sh`, the offline installer and the Windows
`run_opentranscribe.bat`) creates it before `docker compose up`, which fails if the file is missing. Compose mounts it as a secret on
the engine and on every service that calls it, and `OT_ENGINE_INTERNAL_SECRET_FILE` names the
mount for the Python clients. It is never an environment variable.

## Models, offline

The engine loads its models from a pinned set listed in `engine/models/manifest.toml`: repository,
commit and the size and sha256 of every file. The `diar` set is `avencera/speakrs-models`,
CC-BY-4.0, ungated; attribution is in `NOTICE`. The serving container touches the network only
when a super admin installs a model set from the model library (Settings, Transcription & Speakers, Model
library): it then runs the same pinned pull, conversion and verification as `models pull` and
`models verify` below, through `AdminService.InstallModelSet`.

```bash
./opentr.sh engine models pull --set diar     # one-shot container; refuses a file that differs from the manifest
./opentr.sh engine models verify --set diar   # re-hash and write the marker engine-provision.json
./opentr.sh engine models status              # verified | stale | unverified | failed, with the command to run
```

The engine models live in `${MODEL_CACHE_DIR:-./models}/engine` (`ENGINE_MODELS_DIR` moves it),
mounted at `/models/engine`. `./scripts/ops/download-models.sh` provisions them (it pulls, exports and
verifies every set); the commands above do the same by hand for one set. `verify` writes
`engine-provision.json` in that directory. `./opentr.sh start` warns loudly when it is missing, and
the engine does not become ready until the models are verified.

A `--fresh` stack does not copy the models: its own `.fresh/<name>/engine/models` holds the tune file, kernel cache and marker, and the pinned sets are read from the main cache through a read-only mount (`ENGINE_SHARED_MODELS_DIR`). Provision the main cache once and every fresh stack serves from it.

| State | Meaning |
|---|---|
| `verified` | The marker, the manifest entry and the files agree. |
| `stale` | The manifest entry changed since `verify`; pull and verify again. |
| `unverified` | No marker yet. |
| `failed` | A file is missing or the wrong size. |

The manifest pins every file of a set by size and sha256 (the `diar` set is the bundle speakrs'
own model manager downloads from `avencera/speakrs-models` at the crate's pinned revision); `pull`
refuses a file that differs and `verify` re-hashes what is on disk. `pull` needs the CA
certificates the engine image ships; a failed download names its cause.

### Sets converted at provisioning

Some upstream models publish only a PyTorch pickle, which the engine does not read. Such a set
lists the file the engine reads as `[[sets.<name>.converted]]` in the manifest, pinned by size and
sha256 like a pulled file, and the project downloads the original and converts it on your machine
(it does not redistribute converted weights it may not). `gliner-pii` (GLiNER-PII, `text.ner`) is
the one such set: `pytorch_model.bin` becomes `model.safetensors`.

```bash
./opentr.sh engine models pull --set gliner-pii
./opentr.sh engine models convert --set gliner-pii
./opentr.sh engine models verify --set gliner-pii
```

`scripts/ops/download-models.sh` runs all three for you. `models convert` runs in the engine image,
with no Python or torch. It re-hashes the pickle against its pin before opening it, reads it with
[candle's pickle reader](https://docs.rs/candle-core/0.11.1/candle_core/pickle/index.html) (which
treats the file as data and never executes anything in it), writes `model.safetensors.partial`, and
moves it into place only when it hashes to the pinned `model.safetensors`. Until it ran, `verify`
and `models status` report the set as failed and name this command.

### The speakrs tune file

speakrs picks each diarization layer's kernel from a tune file when one matches this card. A file is only written by an explicit tune run ("There is no automatic tuning at startup"), and it is keyed to the device name, compute capability, SM count, NVIDIA driver release, speakrs version, embedded artifact digest and accuracy policy version, so it is written on the host that serves and cannot be shipped. Provisioning (`download-models.sh`) runs the tuner once on a CUDA host that has no file, with a 15-minute limit; a failure is a warning and the engine serves untuned with speakrs' recipes and defaults.

```bash
./opentr.sh stop                          # the tuner needs an idle card; the engine refuses above 768 MiB in use
./opentr.sh engine-tune --dry-run         # measure and print the table, write nothing
./opentr.sh engine-tune                   # write models.speakrs-community1.tune_file
./opentr.sh engine-tune --fresh <name>    # the same for a fresh stack
```

Re-run it after a NVIDIA driver upgrade or an engine upgrade: speakrs rejects a file whose key no longer matches, as a whole, and falls back to its defaults. `/healthz` reports `diar.tune` as `active` (the file is present and read), `absent` (no file) or `rejected` (the file is present but speakrs is not reading it). The tuner never changes precision: it only chooses among kernels speakrs has reviewed for the configured math (the Accuracy rules in the speakrs CUDA guide).

## Configuration and the pending values

The engine reads layered TOML: built-in defaults, the GPU profile, an operator file, then
`OT_ENGINE__<SECTION>__<KEY>` variables. `gpu.profile = "auto"` picks the profile from the name and
memory NVML reports for the card the engine opens; without NVML (the lite image) it is `cpu`. Some
values wait for a measurement and are marked pending; `ot-engine serve` refuses to start while one
is left, and `./opentr.sh engine config print --effective` and
`ot-engine config check <file> --deny-pending` show them. No shipped profile leaves one: the
`rtx3080ti-12g` profile is measured, each value with the measurement row, date, command and figure
it came from. The other profiles (`a6000-48g`, `l4-24g`, `a10g-24g`, `t4-16g`, and `cpu` for the
lite image) are **provisional**: their budget, decoder count and model rows are derived from the
measured 3080 Ti profile by rules written at the top of each file (the VRAM budget scales with the
card's memory, the decoder count with its SMs, model-intrinsic rows are copied), so the engine
starts on those cards. The engine logs one WARN at start naming the derived keys, `/healthz`
reports them under `profile_values.provisional` (`profile_values.values` is `provisional`), and
`config check` lists them; a measurement on the card replaces a value and marks it `measured` in
`gpu.class_sources`. A derived key your operator file (or an `OT_ENGINE__*` variable) sets is your
value, not the derivation: `config check` prints it as `derived, set by the operator file
<path>`, and the WARN no longer names it. `/healthz` lists under `profile_values.operator` every key
your operator file or environment sets, derived, measured or not a profile key at all, each with the
layer that set it (`operator file <path>` or `environment`). `profile_values.values` is
`provisional` while a derived value serves, `operator` once your layers replace a value the profile
sets (every derived key, or any measured one), and `measured` otherwise.

### Cards without a shipped profile

Any other NVIDIA card an engine image serves (an RTX 40 or RTX 50 card, an RTX 3090, an A100,
an H100) starts with `gpu.profile = "auto"` too. The engine derives its profile at start from
the card's NVML total memory, SM count and compute capability, by the same rules (the same code
checks the shipped provisional profiles), and names it after the card:
`derived-sm89-24564mib-128sm` is a card of compute capability 8.9 with 24564 MiB and 128 SMs.
Every derived value is provisional, with the same WARN, `/healthz` and `config check` reports as
above. `gpu.profile` can name a derived profile on any host, so
`ot-engine config check` on a file with `[gpu] profile = "derived-sm89-24564mib-128sm"` shows
what such a card would start with.

The compute capability picks the kernel tier:

| Compute capability | Tier | Cards | Image |
|---|---|---|---|
| 7.5 | `sm75` | RTX 20, T4 | `opentranscribe-engine-sm75` or any other CUDA image |
| 8.0 | `sm80` | A100 | `opentranscribe-engine` (or any CUDA image except `-sm75`) |
| 8.6, 8.7 | `sm86` | RTX 30, A10G, A6000 | `opentranscribe-engine` (or any CUDA image except `-sm75`) |
| 8.9 | `sm89` | RTX 40, L4, L40S | `opentranscribe-engine-rtx40` or `opentranscribe-engine` |
| 9.0 | `sm90` | H100, H200 | `opentranscribe-engine-sm90` or `opentranscribe-engine` |
| 12.x | `sm120` | RTX 50 | `opentranscribe-engine-rtx50` |

A card of any other compute capability (before Turing, or 10.x and 11.x) is refused at start with
a message naming its capability; name a profile with `gpu.profile` to run on it anyway. An image
whose speaker-model kernels stop below the card's tier refuses it too and names the image to use:
the RTX 30 / RTX 40 / H100 images on an RTX 50 card, the `-sm75` image on anything newer than
Turing. An 8 GB card fits the default models. A smaller one fails the VRAM budget check like any
profile does (the message names `gpu.vram_budget_mb` or the lazy Whisper's lease); start it with
the 4 GB class and a light Whisper (`gpu.classes = ["vram-4g","light-small"]`, below).

`./opentr.sh start dev --with-engine-sweep` (never automatic) mounts
`engine/config/operator.sweep.toml`: values marked **SWEEP-ONLY, NOT MEASURED**. As an operator
file it overrides the profile, measured values included, so use it only for functional tests on a
card whose profile still has pending values; numbers taken with it are not release numbers.

### Classes: a 4 GB budget and the light Whisper models

`gpu.classes` (`OT_ENGINE__GPU__CLASSES='["vram-4g","light-small"]'`) applies shipped presets over the
profile and under the operator file. `vram-4g` is the budget of a 4 GB card (3716 MiB, no PCM arena,
`server.roles = ["asr"]`): a 4 GB card holds recognition or diarization, not both, and `config check`
refuses large-v3-turbo under it with the message that the lazy Whisper can never load. The
`light-*` classes (`light-tiny`, `light-tiny-en`, `light-base`, `light-base-en`, `light-small`,
`light-small-en`, `light-distil-large-v3`) point the Whisper slot at that model's export with its
lane, batcher and VRAM lease. The catalog offers every one of them, and without a class each also runs on demand beside the default (see [Local transcription models](../features/whisper-models.md#the-whisper-models), which has their AMI dev accuracy measured on 2026-12-08); **the lane and memory values of each class are provisional, not measured**. The sets
are optional downloads: `OT_ENGINE_OPTIONAL_SETS=whisper-small-native ./scripts/ops/download-models.sh`
(or `all`) pulls and exports them. The engine names the model it runs by its catalog id
(`whisper-small`) and the revision of its exported weights, in a job's recorded model (`asr_model`),
`/healthz`, the `model` metrics label and the card's registry; the Whisper slot's table stays
`models.whisper-large-v3-turbo` whatever it serves, and `native.model` names the model, so existing
operator files keep working. The export under `native.dir` must be that model's: a directory of
another model is refused at load. The numbers a class sets are derived, not measured: `/healthz`
lists them under `classes.provisional` and the engine logs one WARN at start that names them
(`gpu.class_sources`).

The in-network MinIO is a private address, which the engine's URL fence refuses unless the
deployment opts in. The overlay sets `OT_ENGINE__DECODE__ALLOW_PRIVATE_NETWORKS=true` and allows
exactly `minio:9000`; link-local addresses (the cloud metadata address) stay refused.

Live sessions: see [Live sessions: engine settings and session archive](./live-engine.md).

## Check it

```bash
./opentr.sh engine healthcheck            # the process is serving
./opentr.sh engine healthcheck --ready    # models verified and loaded; exits 1 while degraded (the readiness check)
./opentr.sh engine selftest               # the checks that need the container or a GPU
./opentr.sh engine config print --effective
```

`/healthz` reports `engine = "ot-engine"`, the engine version, the profile, the configuration hash
and the contract version. `loaded_models` lists every model the engine serves (the backend routes by
it); `resident_models` lists the ones on the card now, which change as models load and are evicted.
Each load and unload logs one INFO line (`model loaded` with the lease, batch, time and the models
it evicted; `model unloaded` with the reason, lease, time and the MiB given back to the card), and
`/metrics` carries `ot_engine_model_load_seconds`, `ot_engine_model_evictions_total{reason}`,
`ot_engine_registry_wait_seconds` and the memory pool's `ot_engine_vram_bytes{kind="pool_*"}`. The admin stats payload carries them (`models.diarization.sidecar.engine`,
with `AdminService.Capacity` checked against this client's contract major: another major is reported as a
reason, not served). `/readyz` is 503, and `/healthz` says `degraded`, while a decoder child
outlives its session (`ot_engine_decode_unreaped_children` above 0): its slot stays taken until
the container restarts. A file served by the engine is recorded with provider `ot-engine/speakrs`
and the model revision, not `native`.

`./opentr.sh engine <args>` runs `ot-engine <args>` in the engine container of the deployment you
name with `--fresh <name>` (the engine publishes no port); `--dry-run` prints the command.
`models pull` and `models lock` use a one-shot container instead.

Standard APIs: see [Engine standard APIs](../developer-guide/engine-standard-apis.md).

## Deployment shapes and the CPU budget

**One service or one per part.** `server.roles` picks what a process serves: `["all"]` (the
default: one engine serves everything on its card, the homelab shape; `--gpu-scale` runs one
such engine per card, see [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md)) or a subset of `"diarization"`, `"asr"` and
`"text"`, so a cloud deployment runs the same image once per part and scales each on its own
(`OT_ENGINE__SERVER__ROLES='["asr"]'`; `text.roles` narrows the Text part further). A part that
is not served loads no model and cannot hold `/readyz` at 503.

**Desktop or server.** `[cpu]` picks how much of the machine the engine takes:

| `cpu.profile` | Cores used | Niceness | Background (backfill) Text calls |
|---|---|---|---|
| `server` (default) | every core the container may use | 0 | throttled to one per role only while audio work runs |
| `desktop` | half of them | 10 | one per role at a time, always |

Set `OT_ENGINE_CPU_PROFILE=desktop` in `.env` on a laptop or a desktop someone is using. The
budget caps the engine's async workers and diarization clustering, and every model that runs on the
CPU (Whisper's CPU backend, the text encoders, the gender classifier) shares **one** compute pool of
the budget's size, so they take turns on the same cores instead of each starting a pool of its own.
Every engine thread runs at the profile's niceness; each number can be changed in an operator file
(`[cpu.desktop] cores_share`, `nice`, `backfill_max_running`).

## Measuring with it

`./opentr.sh bench phase ti_solo --smoke` asserts that every file was served by the engine
(`ot-engine/speakrs`); a level served by anything else is recorded as a fallback.

## Which GPU the engine opens

On a machine with mixed cards CUDA's device order can differ from nvidia-smi's: CUDA defaults to
`CUDA_DEVICE_ORDER=FASTEST_FIRST`, nvidia-smi, NVML and Docker `device_ids` use PCI bus order,
so `CUDA_VISIBLE_DEVICES=1` with the order unset can open a faster card in another slot rather
than nvidia-smi's card 1. Set `CUDA_DEVICE_ORDER=PCI_BUS_ID` beside every host-side
`CUDA_VISIBLE_DEVICES` (`backend/tests/unit/test_cuda_device_order_guard.py` holds the scripts to
it). The engine does not rely on that: `ot_engine_gpu::DeviceSelection` reads the ordinal's PCI bus
id and UUID from the driver (no context), finds the same card in NVML by PCI bus id, and refuses
it when it is a forbidden card (none by default; a host index, PCI bus id or UUID) or not the
card the configuration or `CUDA_VISIBLE_DEVICES` names, with an error that names both. Inside
a container NVML numbers only the cards it was given, so there the forbidden and intended cards
must be named by PCI bus id or UUID; a host index fails closed. Check a mapping without opening a
device with `python3 scripts/engine/gpu-device-order-probe.py`.

The config keys are `[gpu] declared` (the card this engine must run on; empty declares none) and
`[gpu] forbidden` (a list of cards that must never be opened; default none: which cards a host
keeps for other work is that host's rule, not the product's). Both take a host index, a PCI bus id
(`00000000:04:00.0`) or a `GPU-` UUID, and a malformed entry is rejected when the configuration
loads (`config check`, `serve`). `ot_engine_server::card_rules::CardRules` parses them with the
guard's own `CardRef` and runs `DeviceSelection::resolve_refusing`, so declared and forbidden are
matched by the one matcher in `ot-engine-gpu`. The compose overlay exports
`OT_ENGINE__GPU__DECLARED` and `OT_ENGINE__GPU__FORBIDDEN` as PCI bus ids read from nvidia-smi for
`ENGINE_GPU_DEVICE_ID` and `OT_FORBIDDEN_GPUS`, so `--gpu-device N` moves both.

The engine's GPU tests (`real_device`, the `ot-whisper`, `ot-encoder`, `ot-engine-text` and
`ot-engine-playback` GPU legs, `ot-whisper-bench`) refuse the cards `OT_FORBIDDEN_GPUS` names
(`nvidia-smi` indices, `ot_engine_core::gpu_guard`); unset, they forbid none, so a host with one
card runs them as they are. A host that keeps a card for other work sets it, with
`CUDA_DEVICE_ORDER=PCI_BUS_ID`, and the repository's scripts that run these tests pass it.
