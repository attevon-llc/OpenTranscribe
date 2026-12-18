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
lane, batcher and VRAM lease. The catalog offers every one of them, and without a class each also runs on demand beside the default (see [Local transcription models](../features/local-transcription-models.md#the-whisper-models), which has their AMI dev accuracy measured on 2026-12-08); **the lane and memory values of each class are provisional, not measured**. The sets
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

## Live sessions

Live transcription runs in the engine: the browser streams audio to `/engine/<engine>/v1/live`
(nginx in production, the Vite proxy in development) and the engine re-decodes it on the
Parakeet and Whisper models it already loaded for batch jobs. Nothing extra is installed:
`./scripts/ops/download-models.sh` pulls those sets (`parakeet-tdt-0_6b-v3`,
`whisper-large-v3-turbo-native`), the VAD and the speakrs models for every install. The API's
`/api/live/engines` reports an engine **Not installed** until the engine advertises it.

| Setting | Shipped value | Notes |
|---|---|---|
| `live.max_redecode_sessions` | `{ parakeet = 2, whisper = 1 }` on every GPU profile, `0` on `cpu` | Sessions open at once per engine; one more is told `busy`. **Measured on the `a6000-48g` profile (2026-12-08), provisional elsewhere:** the other cards use conservative figures derived from the batch measurements of the `rtx3080ti-12g` profile (the derivation is in `engine/config/defaults.toml`); measure yours with [Live capacity](./live-capacity.md). Raise them with `OT_ENGINE__LIVE__MAX_REDECODE_SESSIONS__PARAKEET=<n>` (and `__WHISPER`) or the operator file. |
| `live.max_streams` | `4` (`cpu`: `0`) | Sessions of the NVIDIA streaming engine (the lowest latency). Its backend is built in; it runs one of two model sets, each under its own licence and provisioned on demand (a default install never pulls either): `nemotron-speech-streaming-en-0_6b` (Nemotron Speech Streaming, English, NVIDIA Open Model License) or `nemotron-3_5-asr-streaming-0_6b` (the 32 language-locales its model card calls ready, or `auto` for the model to name the language; the card's 8 adaptation-ready locales need fine-tuning first and are not offered; OpenMDW-1.1). The engine serves whichever set is installed (`live.streaming.set` when both are: English as shipped), at the directory `pull` fills and with that set's weights lease; to pin another directory set `dir` and `weights_mb` too (the multilingual lines are in `engine/config/defaults.toml`). Accept the licence in the model settings or at the pull, and pull it with `ot-engine models pull --set <name>` (it shows the licence and asks; `--accept-licence` with the token `models list --gated` prints, for an unattended install). The engine offers the streaming engine only once that set is accepted, pulled, converted and verified; `/api/live/engines` then lists the set's languages. **Provisional, not measured:** every GPU profile ships `4`, counted only once a set is installed; measure your card with [Live capacity](./live-capacity.md) and set `OT_ENGINE__LIVE__MAX_STREAMS=<n>`. |
| `live.reserved_streams` | unset: `max_streams` (4 x `live.stream_vram_mb` 15 = 60 MB) | Live sessions whose memory the engine holds from the moment it opens the card, so that many open whatever batch jobs lease; batch work never takes it, and `config check` counts it as committed. At most every live slot; the engine lowers it to the slots it serves. See [Live capacity](./live-capacity.md#live-sessions-beside-batch-jobs). |
| `live.yield_wait_ms` | `2000` | A session beyond the reserve on a full card first has idle models unloaded and batch sizes halved, then waits up to this long for a running batch unit to finish and give its memory back before it is told `busy` (vram). Nothing running is stopped. Provisional. |
| `live.streaming.residency` | `lazy` (`pinned` on `a10g-24g`, `l4-24g`, `a6000-48g` and derived cards of 24 GB class and up) | `pinned` loads the streaming model (default lookahead, `weights_mb` 2358 MiB) at start and never evicts it, so a first session does not wait for the load (about 1.1 s, plus about 1.2 s for room under batch load, measured on an RTX 3080 Ti); the weights count in the pinned sum of `config check`. `lazy` loads it on the first session and gives it back when idle. See [Live capacity](./live-capacity.md). |
| `live.streaming.batch_window_ms` | `40` | How long the streaming engine holds a complete chunk so other sessions' chunks can join the same GPU call. The engine processes a chunk as soon as it is complete (or at once when every open stream has one), not on a timer of one chunk length, which made each chunk wait about half a chunk (280 ms at the shipped lookahead 6). `0` processes every chunk at once: more, smaller calls. Measured value pending (the live latency plan, step 3). |
| `live.streaming.tick_deadline_ms` | `2000` | How long one round of the streaming engine (feed, GPU call, answer) may run before its sessions are sent `degraded` (`partials_skipped`): a stalled device or a model load holding the thread. Slowness beside batch work is reported by the latency metrics, not by this. |
| `live.redecode.whisper.commit_policy` | `align_att` | How live Whisper decides a word is final. `align_att` (AlignAtt, as in SimulStreaming; Papi et al., Interspeech 2023) decodes each update with the committed words forced and commits at once what the decoder's cross-attention shows it has heard; `live.redecode.whisper.frame_threshold` (default `25` frames of 20 ms) holds back a token whose attention falls that close to the end of the audio. `local_agreement` (LocalAgreement-2, as in whisper_streaming) commits what two consecutive re-decodes agree on; it shows a word earlier as a partial but finalises it later. Measured below; choose LocalAgreement-2 with `OT_ENGINE__LIVE__REDECODE__WHISPER__COMMIT_POLICY=local_agreement` or the operator file. Parakeet sessions always use LocalAgreement-2. |
| `live.allowed_origins` | the API's `CORS_ORIGINS` (empty when unset) | The page's own origin is always allowed, so a same-origin deployment on any host or port needs nothing. List a page only when the SPA is served from another origin, in `CORS_ORIGINS`: the API and the engine read the same list. |
| `live.enabled` (admin setting) | on | The user-facing switch, stored in the database. |

**Live Whisper commit policies, measured** (large-v3-turbo FP16 on an RTX 3080 Ti, 2026-12-08;
AMI dev meetings played in real time, one run per row; WER scored against the AMI references with
the repository's normaliser):

| Sessions | Policy | WER | First word p50 / p95 | Final word p50 / p95 | End of utterance to final p50 / p95 | Committed words changed |
|---|---|---|---|---|---|---|
| 1 (900 s) | LocalAgreement-2 | 20.1 % | 0.84 / 2.23 s | 1.80 / 3.48 s | 0.88 / 1.66 s | 0 |
| 1 (900 s) | AlignAtt | 19.4 % | 1.05 / 1.54 s | 1.05 / 1.54 s | 0.87 / 1.47 s | 0 |
| 4 (4 x 600 s) | LocalAgreement-2 | 24.5 % | 0.84 / 2.20 s | 1.74 / 3.40 s | 0.86 / 1.39 s | 0 |
| 4 (4 x 600 s) | AlignAtt | 24.4 % | 1.03 / 1.55 s | 1.03 / 1.55 s | 0.87 / 1.23 s | 0 |
| 1 (600 s) beside an 18-meeting batch burst | AlignAtt | 20.8 % | 1.06 / 1.56 s | 1.06 / 1.56 s | 0.87 / 1.31 s | 0 |

AlignAtt commits a word once, so its first word is its final word: words are final about 0.75 s
sooner at the median and 1.9 s sooner at p95, at the same WER, for a first word about 0.2 s later
at the median.

The token key pair is created by the launcher next to the engine secret
(`scripts/lib/live_keys.sh`): the private key mounts into the API, the public halves into the
engine. A launcher that does not create it leaves live sessions answering 503 and everything else
running.

### The session archive

The engine writes every session's audio to the media bucket (`MEDIA_BUCKET_NAME`, the bucket the API
reads) as raw segments, `live-parts/<file uuid>/<first sample>.s16le`, about `live.archive.segment_s`
(10) seconds each, while the session runs. When the session ends, the API assembles them into
`live/<file uuid>/audio.flac` (lossless; the engine encodes it), points the file at that object and starts the normal batch pass, which
replaces the live draft with a full transcript. A crash loses at most one segment and the queue of
segments not yet stored.

If the store is slow, up to `live.archive.max_pending_s` (120) seconds of audio queue in the engine
and the live page shows that saving is delayed. A segment that still fails after
`live.archive.segment_retries` (5) re-queues, or that no longer fits the queue, becomes a hole in
the recording: the page says part of it could not be saved, keeps the browser's own recording and
offers it for download. Captions continue either way.

The engine does **not** hold MinIO's root credential. It signs as its own user,
`ot-engine-archive`, whose only policy (`ot-engine-live-archive`, the policy the `minio-init`
service writes in `docker-compose.yml`) is:

| Grant | Why |
|---|---|
| `s3:PutObject` on `arn:aws:s3:::<media bucket>/live-parts/*` | One object per audio segment |

Nothing else: the engine cannot read, list, delete or run multipart uploads, nor write outside `live-parts/`. The
one-shot `minio-init` service creates the user and policy on every start, before the engine
(`mc admin policy create`, `mc admin user add`, `mc admin policy attach`, all idempotent). It also keeps exactly one lifecycle rule on `live-parts/` (segments of a session that was never assembled expire after 14 days, noncurrent versions after 1; [`mc ilm rule add`](https://docs.min.io/enterprise/aistor-object-store/reference/cli/mc-ilm-rule/mc-ilm-rule-add/) has no rule id, so the script reads the rule list first and edits the rule it finds). It is
the only container besides MinIO that sees the root credential, read from the same `.env` MinIO
reads. On first start it generates the user's secret (32 random bytes) into the
`engine_archive_credentials` volume as `access_key` and `secret_key` (mode 0600, owned by the
engine's `CONTAINER_UID_GID`); the engine mounts that volume read-only and reads the two files
(`live.archive.access_key_file`, `live.archive.secret_key_file`). The secret is never an
environment value and never printed, and there is nothing to set in `.env`. Every deployment has
its own: a `--fresh` stack gets its own volume, the offline package uses the MinIO image it
already ships. To rotate the secret, stop the stack, remove the volume
(`docker volume rm <project>_engine_archive_credentials`) and start it again: a new secret is
generated and set on the user.

With `STORAGE_BACKEND=s3` the media bucket is not the bundled MinIO, so this wiring does not
apply: point `OT_ENGINE__LIVE__ARCHIVE__ENDPOINT`, `__BUCKET`, `__ACCESS_KEY_FILE` and
`__SECRET_KEY_FILE` at your bucket and an IAM identity with the same one grant (`s3:PutObject` on `live-parts/*`; with SSE-KMS also `kms:GenerateDataKey`) and a lifecycle rule on `live-parts/`, or the engine
writes to the bundled MinIO, where the API does not look. Without an archive a session's
transcript is kept, but no recording is stored and no batch pass follows ("ended without an
archive" in the API log); the browser's backup can still be attached with
`POST /api/live/sessions/{uuid}/recover`.

#### What is stored, and how a crash is survived

- **What:** the session's audio, lossless, 16 kHz mono 16-bit, as one FLAC object per session at
  `live/<file uuid>/audio.flac` (about 50 MB per hour on meeting speech, against 115 MB as raw
  PCM). It becomes the file's recording when the session ends. A session archived by an earlier
  build is `audio.wav` in the same folder and stays as it is.
- **Crash-loss window:** the engine uploads in 5 MiB parts, which is 163.84 s of audio, with two
  in flight. If the engine dies, up to about 8 minutes of audio that was not yet in a finished part
  is lost. Parts already uploaded are kept: the API's sweeper lists the key's unfinished uploads
  (the bucket, not the checkpoint, is the truth), completes the longest run of parts numbered
  from 1, and aborts the rest. The browser's own backup (`POST /api/live/sessions/{uuid}/recover`)
  covers a session the engine could not finish.
- **Bundled MinIO deadline:** MinIO removes an unfinished multipart upload once it is older than
  `api stale_uploads_expiry`, counted from when the upload started, and lifecycle rules do not act
  on multipart uploads ([MinIO lifecycle patterns](https://docs.min.io/aistor/administration/object-lifecycle-management/lifecycle-rule-patterns/)).
  Compose pins it to 24 h (`MINIO_API_STALE_UPLOADS_EXPIRY`, default `24h`). It must stay above the
  longest allowed recording (8 h) plus the time the sweeper might be down; a unit test fails if the
  default drops below that. After the deadline a crashed session's audio is gone.
- **AWS S3 deployers must add a rule.** S3 never aborts an unfinished upload by itself and bills
  its parts ([PutBucketLifecycle](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutBucketLifecycle.html),
  [abort-incomplete-MPU rule](https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpu-abort-incomplete-mpu-lifecycle-config.html)).
  Apply to the media bucket (the rule also covers the browser's chunked uploads):

  ```json
  {
    "Rules": [
      {
        "ID": "abort-incomplete-multipart",
        "Status": "Enabled",
        "Filter": { "Prefix": "" },
        "AbortIncompleteMultipartUpload": { "DaysAfterInitiation": 2 }
      }
    ]
  }
  ```

  Two days is longer than any session plus a weekend of sweeper downtime.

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

## Standard APIs

Besides its own contract (`engine/proto/ot_engine/v1/engine.proto`), the engine speaks the
industry-standard APIs, so standard clients, Kubernetes and Prometheus use it unchanged:

| API | Where | Specification |
|---|---|---|
| Kubernetes probes | `GET /startupz` (startupProbe), `/healthz` (livenessProbe), `/readyz` (readinessProbe) | [Configure liveness, readiness and startup probes](https://kubernetes.io/docs/tasks/configure-pod-container/configure-liveness-readiness-startup-probes/) |
| Open Inference Protocol v2, REST | `GET /v2`, `/v2/health/live`, `/v2/health/ready`, `GET /v2/models/{name}[/versions/{v}]`, `.../ready`, `POST .../infer` | [KServe `required_api.md`](https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/required_api.md) |
| Open Inference Protocol v2, gRPC | `inference.GRPCInferenceService` on the gRPC port | [`grpc_predict_v2.proto`](https://github.com/kserve/kserve/blob/master/docs/predict-api/v2/grpc_predict_v2.proto) (vendored in `engine/proto/kserve/`) |
| OpenAI transcriptions | `POST /v1/audio/transcriptions` | [Create transcription](https://platform.openai.com/docs/api-reference/audio/createTranscription) |
| OpenAI embeddings | `POST /v1/embeddings` (and TEI's `GET /info`) | [Create embeddings](https://platform.openai.com/docs/api-reference/embeddings/create) |
| OpenAI models | `GET /v1/models`, `GET /v1/models/{model}` | [Models](https://platform.openai.com/docs/api-reference/models) |
| Prometheus | `GET /metrics` | [Exposition formats](https://prometheus.io/docs/instrumenting/exposition_formats/), [metric naming](https://prometheus.io/docs/practices/naming/) |

The probes, `/metrics`, `/v2` and `/v2/health/*` are open (nothing worth protecting, internal
network only). Every other route, and every gRPC service, takes the internal secret as
`Authorization: Bearer <secret>`. Every route reads the admission class from `x-ot-priority`
(`interactive`, the default, `bulk` or `backfill`); a full queue is 429 with `Retry-After`
(`RESOURCE_EXHAUSTED` with a `RetryInfo` on gRPC).

A pod spec for the engine's three probes (a pod whose models are missing finishes starting, so it
is kept out of service by readiness instead of being restarted in a loop):

```yaml
startupProbe:
  httpGet: { path: /startupz, port: 8710 }
  periodSeconds: 5
  failureThreshold: 60   # up to 5 minutes to load the models
livenessProbe:
  httpGet: { path: /healthz, port: 8710 }
  periodSeconds: 15
readinessProbe:
  httpGet: { path: /readyz, port: 8710 }
  periodSeconds: 5
```

**Open Inference Protocol models.** Each embedder the engine serves is a model named by its model
id (the name `/v1/embeddings` takes; a `/` in it may be sent raw or as `%2F`), versioned by its
pinned revision: input `text` (`BYTES`, one text per element), output `embedding` (`FP32`,
`[n, dimension]`). gRPC requests may use typed contents or raw contents (little-endian; a raw
`BYTES` element is a 4-byte little-endian length and the bytes).

**OpenAI transcriptions.** The uploaded file is streamed to `openai.upload_dir` (unset: `uploads` under `scratch.spool_dir`; a 0600 file
inside the `engine_spool` volume, removed when the request ends) and refused with 413 above
`openai.max_upload_bytes` (1 GiB). `model` is a model the engine serves or `whisper-1` for its
default; `response_format` is `json`, `text`, `srt`, `verbose_json`, `vtt` or `diarized_json`;
`diarize=true` (an extension) adds speakers to `verbose_json`. Point the `openai_compatible` ASR
provider at `http://ot-engine:8710/v1` with the engine secret as its key.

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
`CUDA_VISIBLE_DEVICES` (`backend/tests/unit/tooling/test_cuda_device_order_guard.py` holds the scripts to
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
