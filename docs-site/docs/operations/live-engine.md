---
title: "Live sessions: engine settings and session archive"
description: "Live sessions: engine settings and session archive"
---

Part of [Engine](./engine-preview.md).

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
| `live.max_streams` | `4` (`cpu`: `0`) | Sessions of the NVIDIA streaming engine (the lowest latency). Its backend is built in; it runs one of two model sets, each under its own licence; a GPU install provisions both [by default](../features/local-transcription-models.md#the-streaming-models-are-installed-by-default) (`OT_ENGINE_STREAMING_MODELS=false` leaves them out): `nemotron-speech-streaming-en-0_6b` (Nemotron Speech Streaming, English, NVIDIA Open Model License) or `nemotron-3_5-asr-streaming-0_6b` (the 32 language-locales its model card calls ready, or `auto` for the model to name the language; the card's 8 adaptation-ready locales need fine-tuning first and are not offered; OpenMDW-1.1). The engine serves whichever set is installed (`live.streaming.set` when both are: English as shipped), at the directory `pull` fills and with that set's weights lease; to pin another directory set `dir` and `weights_mb` too (the multilingual lines are in `engine/config/defaults.toml`). Accept the licence in the model settings or at the pull, and pull it with `ot-engine models pull --set <name>` (it shows the licence and asks; `--accept-licence` with the token `models list --gated` prints, for an unattended install). The engine offers the streaming engine only once that set is accepted, pulled, converted and verified; `/api/live/engines` then lists the set's languages. **Provisional, not measured:** every GPU profile ships `4`, counted only once a set is installed; measure your card with [Live capacity](./live-capacity.md) and set `OT_ENGINE__LIVE__MAX_STREAMS=<n>`. |
| `live.reserved_streams` | unset: `max_streams` (4 x `live.stream_vram_mb` 15 = 60 MB) | Live sessions whose memory the engine holds from the moment it opens the card, so that many open whatever batch jobs lease; batch work never takes it, and `config check` counts it as committed. At most every live slot; the engine lowers it to the slots it serves. See [Live capacity](./live-capacity.md#live-sessions-beside-batch-jobs). |
| `live.yield_wait_ms` | `2000` | A session beyond the reserve on a full card first has idle models unloaded and batch sizes halved, then waits up to this long for a running batch unit to finish and give its memory back before it is told `busy` (vram). Nothing running is stopped. Provisional. |
| `live.streaming.residency` | `lazy` on every profile | `lazy` loads the streaming model (default lookahead, `weights_mb` 2358 MiB) on the first live session (about 1.1 s, plus about 1.2 s for room under batch load, measured on an RTX 3080 Ti) and gives it back as soon as the last session ends, or when another model needs the room, so it never holds the card while nobody uses live captions. It is used only with room beside the offline Whisper model chosen in the app; without it (or when it does not load in time) sessions run on that Whisper model. `pinned` pins the default set only. While a session runs beside file jobs, the streaming model and the file model are both loaded. `pinned` (an operator file only) loads it at start and never evicts it; its weights then count in the pinned sum of `config check`. See [Live capacity](./live-capacity.md). |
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

### Live captions on a small card

Live re-decoding (the `whisper` and `parakeet` live engines) uses the models the engine already
loads for files: a Whisper session decodes on the Whisper model chosen in the app (the session's
token names it), a Parakeet session on the first Parakeet model, the same weights a batch job uses,
not a second copy. Two consequences:

- **Limited GPU: one model for files and captions.** Leave the NVIDIA streaming models out
  (`OT_ENGINE_STREAMING_MODELS=false` at install or `download-models`) and pick **Whisper** for
  live sessions. Captions then run on the Whisper model chosen in the app, the one files are
  transcribed with ([Which model stays loaded](../features/whisper-models.md#which-model-stays-loaded)),
  whatever model the last file asked for by name. A Parakeet live session loads Parakeet if it is
  not loaded yet.
- **Recommended when there is room:** keep the NVIDIA streaming model (lowest latency). Its shipped
  leases are 2358 MiB of weights (`live.streaming.weights_mb`) and 15 MB per session
  (`live.stream_vram_mb`).

**Auto** in the live engine picker takes the first engine with a free slot in the order NVIDIA
streaming, Parakeet, Whisper (`live.default_engine`, a stored setting with no settings screen,
can put one first). With the streaming models left out, Auto therefore takes Parakeet whenever
its model is installed, which every install downloads, so choose Whisper in the picker to keep
one model. Whether the streaming model is more accurate than live Whisper is not yet measured:
the only live accuracy figures recorded are the Whisper ones above.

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

The engine does **not** hold the object store's root credential. It signs as its own user,
`ot-engine-archive`, whose only policy (`ot-engine-live-archive`, the policy the `minio-init`
service writes in `docker-compose.yml`) is:

| Grant | Why |
|---|---|
| `s3:PutObject` on `arn:aws:s3:::<media bucket>/live-parts/*` | One object per audio segment |

Nothing else: the engine cannot read, list, delete or run multipart uploads, nor write outside `live-parts/`. The
one-shot `minio-init` service creates the user and policy on every start, before the engine
(`mc admin policy create`, `mc admin user add`, `mc admin policy attach`, all idempotent). It also keeps exactly one lifecycle rule on `live-parts/` (segments of a session that was never assembled expire after 14 days, noncurrent versions after 1; [`mc ilm rule add`](https://docs.min.io/enterprise/aistor-object-store/reference/cli/mc-ilm-rule/mc-ilm-rule-add/) has no rule id, so the script reads the rule list first and edits the rule it finds). It is
the only container besides the object store (`minio`) that sees the root credential, read from the same `.env` the
store reads. On first start it generates the user's secret (32 random bytes) into the
`engine_archive_credentials` volume as `access_key` and `secret_key` (mode 0600, owned by the
engine's `CONTAINER_UID_GID`); the engine mounts that volume read-only and reads the two files
(`live.archive.access_key_file`, `live.archive.secret_key_file`). The secret is never an
environment value and never printed, and there is nothing to set in `.env`. Every deployment has
its own: a `--fresh` stack gets its own volume, the offline package uses the object store image it
already ships. To rotate the secret, stop the stack, remove the volume
(`docker volume rm <project>_engine_archive_credentials`) and start it again: a new secret is
generated and set on the user.

With `STORAGE_BACKEND=s3` the media bucket is not the bundled object store, so this wiring does not
apply: point `OT_ENGINE__LIVE__ARCHIVE__ENDPOINT`, `__BUCKET`, `__ACCESS_KEY_FILE` and
`__SECRET_KEY_FILE` at your bucket and an IAM identity with the same one grant (`s3:PutObject` on `live-parts/*`; with SSE-KMS also `kms:GenerateDataKey`) and a lifecycle rule on `live-parts/`, or the engine
writes to the bundled object store, where the API does not look. Without an archive a session's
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
- **Bundled object store deadline:** Silo, like MinIO, removes an unfinished multipart upload once it is older than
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
