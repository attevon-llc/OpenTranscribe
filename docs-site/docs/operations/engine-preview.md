---
title: Engine
description: The v0.8.0 Rust engine that runs every stack, how it picks its GPU, its secret and models, and how to check it
---

# Engine

`ot-engine` is the v0.8.0 Rust service that does the media and ML work: decoding, diarization and
speaker embeddings (and the search embeddings). It is the only processing path in every stack
(dev, prod, nginx, PKI, offline, lite). There is no Python media or ML pipeline behind it and no
fallback: if the engine is missing or not ready, jobs fail visibly with the engine's error instead
of being served by something else. The Python side keeps its APIs, routing and Celery jobs.

## Start it

```bash
./scripts/download-models.sh                          # once: provision the engine models (see below)
./opentr.sh start dev                                 # the engine starts with the stack
./opentr.sh start dev --gpu-device 1                  # the engine and the other AI workers on GPU 1
./opentr.sh start dev --fresh try1                    # an isolated copy of the whole stack
```

`ot-engine` is a service in `docker-compose.yml`. There is no flag to turn it on or off
(`--with-engine`, `--no-engine`, `--with-diar-native`, `--no-diar-native` and `--diar-native-gpu`
are removed, and so is the diar-native sidecar). The backend and every Celery worker carry
`DIAR_NATIVE_URL=http://ot-engine:8710` (the variable name is historical; it now always points at
the engine), `OT_ENGINE_INTERNAL_SECRET_FILE` and the compose secret `ot_engine_internal_secret`.
`docker-compose.engine-gpu.yml` adds the GPU reservation whenever the NVIDIA runtime is present and
the stack is not lite or `--cpu`; otherwise the engine runs on CPU.

| Detail | Behaviour |
|---|---|
| Port | None published. The engine listens on `:8710` (HTTP) and `:8711` (gRPC) inside the compose network. |
| GPU | One card, `ENGINE_GPU_DEVICE_ID` (default `GPU_DEVICE_ID`, else 1), reserved through `docker-compose.engine-gpu.yml`. `--gpu-device N` moves it with the rest. A card in `OT_FORBIDDEN_GPUS` (default `0`) is refused by `./opentr.sh`, and the engine itself refuses to open it: opentr.sh passes the card and the forbidden cards as PCI bus ids (`gpu.declared`, `gpu.forbidden`), which the engine checks against the identity the driver reports. |
| Shared card | Nothing to set: the engine samples NVML every `observability.nvml_sample_ms` and takes what other processes hold off its VRAM budget, giving it back when they exit. Models load on demand and idle ones are evicted (backfill first, then bulk, interactive, live) to make room. `ENGINE_RESERVED_EXTERNAL_MB` reserves more on top for a neighbour too bursty for the sample. |
| `--fresh` | The service, the spool volume, the secret file, the models directory and the image tag are all per deployment, under `.fresh/<name>/engine/`. |
| Image | Prod: `davidamacey/opentranscribe-engine:${OT_IMAGE_TAG:-latest}`; `./opentr.sh start prod --build` builds it. Offline: the same name, `pull_policy: never`. Dev builds `opentranscribe-engine:dev` (`OT_ENGINE_IMAGE` overrides; `ENGINE_BUILD_JOBS` limits build parallelism). |

## The internal secret

The engine refuses a call to its compatible routes without `Authorization: Bearer <secret>`. The
secret is a file, `./secrets/ot_engine_internal_secret` (32 random bytes as hex, mode 0600, created
only when missing and never printed; `OT_ENGINE_SECRET_FILE` moves it). Every launcher
(`opentr.sh`, `opentranscribe.sh`, `setup-opentranscribe.sh`, the offline installer and the Windows
`run_opentranscribe.bat`) creates it before `docker compose up`, which fails if the file is missing. Compose mounts it as a secret on
the engine and on every service that calls it, and `OT_ENGINE_INTERNAL_SECRET_FILE` names the
mount for the Python clients. It is never an environment variable.

## Models, offline

The engine loads its models from a pinned set listed in `engine/models/manifest.toml`: repository,
commit and the size and sha256 of every file. The `diar` set is `avencera/speakrs-models`,
CC-BY-4.0, ungated; attribution is in `NOTICE`. Nothing in the serving container touches the
network.

```bash
./opentr.sh engine models pull --set diar     # one-shot container; refuses a file that differs from the manifest
./opentr.sh engine models verify --set diar   # re-hash and write the marker engine-provision.json
./opentr.sh engine models status              # verified | stale | unverified | failed, with the command to run
```

The engine models live in `${MODEL_CACHE_DIR:-./models}/engine` (`ENGINE_MODELS_DIR` moves it),
mounted at `/models/engine`. `./scripts/download-models.sh` provisions them (it pulls, exports and
verifies every set); the commands above do the same by hand for one set. `verify` writes
`engine-provision.json` in that directory. `./opentr.sh start` warns loudly when it is missing, and
the engine does not become ready until the models are verified.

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

`scripts/download-models.sh` runs all three for you. `models convert` runs in the engine image,
with no Python or torch. It re-hashes the pickle against its pin before opening it, reads it with
[candle's pickle reader](https://docs.rs/candle-core/0.11.1/candle_core/pickle/index.html) (which
treats the file as data and never executes anything in it), writes `model.safetensors.partial`, and
moves it into place only when it hashes to the pinned `model.safetensors`. Until it ran, `verify`
and `models status` report the set as failed and name this command.

## Configuration and the pending values

The engine reads layered TOML: built-in defaults, the GPU profile, an operator file, then
`OT_ENGINE__<SECTION>__<KEY>` variables. `gpu.profile = "auto"` picks the profile from the name and
memory NVML reports for the card the engine opens; without NVML (the lite image) it is `cpu`. Some
values wait for a measurement and are marked pending; `ot-engine serve` refuses to start while one
is left, and `./opentr.sh engine config print --effective` and
`ot-engine config check <file> --deny-pending` show them. The `rtx3080ti-12g` profile has none
left: each value carries the measurement row, date, command and figure it came from.

`./opentr.sh start dev --with-engine-sweep` (never automatic) mounts
`engine/config/operator.sweep.toml`: values marked **SWEEP-ONLY, NOT MEASURED**. As an operator
file it overrides the profile, measured values included, so use it only for functional tests on a
card whose profile still has pending values; numbers taken with it are not release numbers.

The in-network MinIO is a private address, which the engine's URL fence refuses unless the
deployment opts in. The overlay sets `OT_ENGINE__DECODE__ALLOW_PRIVATE_NETWORKS=true` and allows
exactly `minio:9000`; link-local addresses (the cloud metadata address) stay refused.

## Check it

```bash
./opentr.sh engine healthcheck            # the process is serving
./opentr.sh engine healthcheck --ready    # models verified and loaded; exits 1 while degraded (the readiness check)
./opentr.sh engine selftest               # the checks that need the container or a GPU
./opentr.sh engine config print --effective
```

`/healthz` reports `engine = "ot-engine"`, the engine version, the profile, the configuration hash
and the contract version. The admin stats payload carries them (`models.diarization.sidecar.engine`,
with `Admin.Capacity` checked against this client's contract major: another major is reported as a
reason, not served). `/readyz` is 503, and `/healthz` says `degraded`, while a decoder child
outlives its session (`ot_engine_decode_unreaped_children` above 0): its slot stays taken until
the container restarts. A file served by the engine is recorded with provider `ot-engine/speakrs`
and the model revision, not `native`.

`./opentr.sh engine <args>` runs `ot-engine <args>` in the engine container of the deployment you
name with `--fresh <name>` (the engine publishes no port); `--dry-run` prints the command.
`models pull` and `models lock` use a one-shot container instead.

## Measuring with it

`./opentr.sh bench phase ti_solo --smoke` asserts that every file was served by the engine
(`ot-engine/speakrs`); a level served by anything else is recorded as a fallback.
