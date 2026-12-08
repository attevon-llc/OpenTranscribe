# Live-session audio archive at production scale: plan

Status: PLAN (2026-12-07). Nothing here has been built. Branch `plan/live-archive`, cut from
`integration/v0100`.
Audience: a fresh implementation agent with no conversation memory. Every path is relative to
the repo root `/mnt/nvm/repos/transcribe-app`.

The owner asked: *"we cannot be writing many many users to a file store — how is this done in
production, industry standard, the way the top companies do it?"*

## 0. The answer in ten lines

1. **Object storage is the right target, and it is what the managed services use.** Amazon Chime
   SDK, LiveKit Egress, Zoom (bring your own storage) and Twilio (external storage) all write
   recordings to S3-compatible object storage. None of them writes to a shared file system. §2
2. **Scale is not the limit.** At 1,000 concurrent sessions our PCM is 32 MB/s and about 100 PUT/s
   with 10 s segments. S3 documents at least 3,500 PUT/s *per partitioned prefix*, and every
   session has its own prefix. §3
3. **What the top services do differently is the write shape, not the store.** They write
   **short immutable chunks** and **concatenate them after the session**. Chime writes 5-second
   chunks and runs a concatenation pipeline; LiveKit writes segments plus a playlist. We write
   one multipart upload that stays open for the whole session. §2, §4
4. **Recommendation: segmented archive.** The engine PUTs complete 10 s PCM objects to
   `live-parts/<file_uuid>/<first_sample:012>.s16le`, a key that is the segment's position in
   time. After the session, a Celery task (Chime's "concatenation pipeline") assembles
   `live/<file_uuid>/audio.wav` with the true WAV header and then deletes the parts. §4
5. **What that fixes, as found in the code:** a crash loses ≤ 10 s, not up to ~164 s. One failed
   part no longer aborts the whole archive (it does today). A dropped frame no longer moves every
   later sample earlier in time (it does today). The `0xFFFFFFFF` header goes away. The engine
   needs only `s3:PutObject` on `live-parts/*`, and no multipart or KMS-Decrypt rights. §4, §6
6. **Codec: keep lossless.** Google's own speech guidance is "use a lossless codec … FLAC or
   LINEAR16". Storage is not the cost driver (115 MB per session-hour). PCM ships now. FLAC at
   assembly time halves storage later. Opus (≈11 MB/h at 24 kbit/s) is an opt-in compact tier for
   old recordings only. §5
7. **Lifecycle:** on AWS, add `AbortIncompleteMultipartUpload` for the whole bucket and an expiry
   backstop on `live-parts/`. **MinIO does not support the abort rule.** It removes stale
   multipart uploads by itself after `api stale_uploads_expiry` (default 24 h), so the current
   recovery has a 24 h deadline. Retention, legal hold and erasure keep working because the
   assembled object is the file's `storage_path`. §7
8. **Credentials:** in the cloud, use workload identity: EKS Pod Identity or IRSA, an ECS task
   role, or an EC2 instance profile. `object_store` already supports all of them. Self-hosted
   keeps the scoped static MinIO user. §8
9. **Backpressure:** a bounded in-memory queue of pending segments (default 120 s, ~3.8 MB per
   session). The socket reader is never blocked. The user gets `degraded: archive_delayed` and
   then `archive_lost`, and the browser keeps its backup. §9
10. **The real bottleneck is the GPU.** The shipped defaults allow 2 Parakeet and 1 Whisper live
    sessions per card, so 1,000 concurrent sessions means hundreds of cards. The same 1,000
    sessions cost the store 32 MB/s. §10

Ship in v0.8.0: Lane A (store hygiene, the real-MinIO proof, docs) plus Lanes B0–B3 (segmented
archive) if the owner says yes (§12, decision O-1). Later: Lane C (FLAC) and Lane D (workload
identity, which goes with the AWS milestone).

---

## 1. What exists today (read from the code, 2026-12-07)

| Piece | Where | What it does |
|---|---|---|
| Engine archive | `engine/crates/ot-engine-live/src/persist.rs` | One `object_store::WriteMultipart` per session to `live/<file_uuid>/audio.wav`: a 44-byte WAV header with `0xFFFFFFFF` lengths, then raw s16le 16 kHz mono, in 5 MiB parts (`PART_SIZE`), `PARTS_IN_FLIGHT = 2`, `QUEUE_FRAMES = 256`. Revoke → `WriteMultipart::abort`. |
| Seams | `engine/crates/ot-engine-live/src/parts.rs` | `Archive`, `ArchiveSession { on_frame, finish, abort }`, `ArchiveOutcome { object_key, bytes, sha256, complete }`. |
| Store wiring | `engine/crates/ot-engine-server/src/live.rs:77` `archive()`; `engine/crates/ot-engine-audio/src/source/object.rs` `s3_store()` | `AmazonS3Builder` with static keys **read from files**, path-style, `RetryConfig { max_retries }`, `request_timeout_s = 60`. Config `[live.archive]` in `engine/config/defaults.toml:604`. |
| Engine credentials | `docker-compose.yml` `minio-init` + `configs.ot_engine_archive_policy` | MinIO user `ot-engine-archive`: `s3:PutObject` + `s3:AbortMultipartUpload` on `<bucket>/live/*`. Secret in volume `engine_archive_credentials`. |
| Crash recovery | `backend/app/services/live/archive_recovery.py` `complete_or_abort` (called by `sweeper.py::_abandon`) | **Lists the key's unfinished uploads** (ListMultipartUploads), completes the longest contiguous part run from 1, and aborts the rest. The upload id does not need to be persisted, because the bucket is the truth. |
| Orphans | `backend/app/services/live/archive_orphans.py` (beat every 15 min) | Removes `live/<uuid>/` objects and their unfinished uploads when nothing keeps them. Refuses on an empty DB. |
| Finalise | `backend/app/services/live/finalise.py` | Sets `media_file.storage_path = object_key`, saves the draft, and dispatches the batch pipeline when `object_key` is non-empty. |
| Browser backup | `frontend/src/lib/live/capture.ts:32` (`audio/webm;codecs=opus`), `POST /api/live/sessions/{uuid}/recover` (`services/live/recovery.py`) | A second copy, used when the engine could not finish. Refused (409) for an `ended` session that has its own recording. |
| Erasure | `backend/app/services/erasure_receipt/types.py:118` `live_archive_prefixes`, `destroy_extras.py:134` | Erases `live/<uuid>/` objects (every version) and aborts uploads. Counted as `s3.media.live`. |
| Keys | `backend/app/services/live/archive_keys.py` | `ARCHIVE_ROOT = "live"`, `archive_prefix`, `archive_key`. |

### 1.1 Corrections to the brief's premise

- *"The upload id is not persisted, so a crash leaves an invisible incomplete upload."* This is
  only partly true. The sweeper finds the upload by listing (`multipart_upload.incomplete_upload_ids`)
  and completes it. What *is* true:
  - nothing completes it on AWS if the sweeper is down;
  - **on MinIO the server deletes it after 24 h** (§7.1), so recovery has a deadline;
  - whether MinIO's *prefix-scoped* ListMultipartUploads returns these uploads has never been
    proven on our `pgsty/silo` image. The L4-E "real-MinIO" test is still listed as *pending wave
    run* in `docs/design/v080_opt_wave4_plan.md` §13.4. Lane A proves it.
- *"No AbortIncompleteMultipartUpload lifecycle rule."* This is true, but on MinIO such a rule
  cannot be configured at all: *"Lifecycle rules do not act on multipart uploads."* On AWS S3 it
  is required (§7).

### 1.2 Defects found while reading `persist.rs` (fixed by Lane B, not patched separately)

- **D1. One failed part loses the whole archive.** In `pump`, a `wait_for_capacity` error calls
  `writer.abort()` and returns `ArchiveOutcome::none()`. A part that still fails after
  `max_retries = 3` therefore discards every part already uploaded, not just the failed one.
- **D2. A dropped frame shifts time.** In `Session::on_frame`, `next_sample` is advanced *before*
  `try_send`. When the queue is full, the frame's bytes are lost and the next frame is accepted
  with no gap fill. Every later sample is then earlier in the archive than it was in the session.
  The draft's checkpoint timestamps, and `identity_carry.py`'s overlap mapping from draft speakers
  to batch speakers, assume the archive's timeline equals the session's.
- **D3. The crash-loss window is 163.84 s plus the parts in flight.** 5 MiB / 32,000 B/s =
  163.84 s. With two parts in flight, the worst case is about 8 min of audio.
- **D4. The header keeps `0xFFFFFFFF`.** Re-uploading part 1 was never proven, so the stored WAV
  is technically malformed. Our ffmpeg reads to EOF; other tools may not.
- **D5. A MinIO session longer than `stale_uploads_expiry` (24 h) loses its archive mid-session.**
  The age is counted from the upload's initiation.

---

## 2. How production systems record live audio (official docs only)

| System | What it stores, and where | Source |
|---|---|---|
| **Amazon Chime SDK media capture pipelines** | The capture pipeline writes **5-second MP4 chunks** (audio-only mux available) to *your* S3 bucket under `audio/`, with a UTC start timestamp in each file name. A separate **media concatenation pipeline** fetches the chunks after capture stops and writes one file per stream. | https://docs.aws.amazon.com/chime-sdk/latest/dg/create-capture-pipe.html ("concatenate the 5-second media chunks into a single file"); https://docs.aws.amazon.com/chime-sdk/latest/dg/configure-audio.html; https://docs.aws.amazon.com/chime-sdk/latest/dg/create-concat-pipe.html |
| **Amazon Kinesis Video Streams** | A managed durable store of media **fragments**. `DataRetentionInHours` sets how long they are kept: 0 means no persistence, just a 5-minute / 200 MB service buffer. Encrypted with a KMS key (`KmsKeyId`). | https://docs.aws.amazon.com/kinesisvideostreams/latest/dg/API_CreateStream.html |
| **LiveKit Egress** | *"Egress uploads file, segment, and image outputs to the cloud storage provider you configure"*: S3 (and S3-compatible with `force_path_style`), GCS or Azure. `SegmentedFileOutput` writes segments of `segment_duration` seconds plus an m3u8 playlist (the manifest), and an optional rolling live playlist. | https://docs.livekit.io/transport/media/ingress-egress/egress/outputs/; https://docs.livekit.io/reference/other/egress/api/ |
| **Zoom cloud recording** | Recordings become available *after* processing. The `recording.completed` webhook lists `recording_files` (MP4, **M4A audio-only**, per-participant audio). With bring-your-own-storage, the Video SDK event carries an `external_storage_url`. | https://developers.zoom.us/docs/api/meetings/events/; https://developers.zoom.us/docs/video-sdk/web/recording/; https://support.zoom.com/hc/en/article?id=zm_kb&sysparm_article=KB0064394 |
| **Twilio recordings** | The media can be fetched only once the recording is `completed`. Formats are WAV (128 kbit/s) or MP3 (32 kbit/s), dual-channel by default. Optional encryption (`encryption_details`) and external storage (`media_url`). Status callbacks: `in-progress`, `completed`, `absent`. | https://www.twilio.com/docs/voice/api/recording |
| **Google Cloud Speech-to-Text (streaming)** | A recognition API, not a recorder: the caller keeps its own copy. Its encoding guidance is the relevant part: *"Use a lossless codec to record and transmit audio. FLAC or LINEAR16 is recommended"*; lossy codecs *"may reduce accuracy"*; if lossy is required, `OGG_OPUS` is second choice. Capture at 16 kHz or higher. | https://docs.cloud.google.com/speech-to-text/docs/best-practices-provide-speech-data |

**The pattern across them:**

- Object storage is the system of record. Recording is chunked into short immutable objects, or
  served from a managed fragment store.
- A manifest or a naming scheme orders the chunks.
- Assembly into one deliverable file happens *after* the session, as a separate job.
- The final file is published only when it is complete (`completed` status, `recording.completed`).

Nobody keeps one object open for hours.

---

## 3. Is object storage right at scale? Yes, with the numbers

### 3.1 What S3 documents

- *"at least 3,500 PUT/COPY/POST/DELETE or 5,500 GET/HEAD requests per second per partitioned
  Amazon S3 prefix"* with *"no limits to the number of prefixes in a bucket"*. S3 also partitions
  further automatically, with temporary 503 Slow Down responses while it does
  (https://docs.aws.amazon.com/AmazonS3/latest/userguide/optimizing-performance.html,
  https://repost.aws/knowledge-center/s3-object-key-naming-pattern).
- Multipart limits: 10,000 parts; a 5 MiB–5 GiB part size (no minimum for the last part); a
  48.8 TiB object (https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html). At 5 MiB
  parts, our multipart object caps at 10,000 × 163.84 s ≈ 455 h, which is not a constraint.
- Strong read-after-write consistency for PUT and DELETE: a segment is readable by the recovery
  job the moment its PUT returns (https://docs.aws.amazon.com/AmazonS3/latest/userguide/Welcome.html).

### 3.2 Per-session math at our codec

PCM s16le, 16 kHz mono = **32,000 B/s = 256 kbit/s = 115.2 MB per session-hour**.

| Concurrent sessions | Ingress to store | Today: PUT/s (one 5 MiB part per 163.84 s) | Segmented 10 s: PUT/s | Today: engine RAM for archive buffers (≤ 3 × 5 MiB each) | Segmented: RAM (one 320 KB segment filling + ≤ 120 s pending) | Stored per hour of all sessions |
|---|---|---|---|---|---|---|
| 10 | 320 KB/s (2.6 Mbit/s) | 0.06 | 1 | ≤ 150 MiB | typical 3 MB, worst ≤ 38 MB | 1.15 GB |
| 100 | 3.2 MB/s (26 Mbit/s) | 0.6 | 10 | ≤ 1.5 GiB | typical 32 MB, worst ≤ 384 MB | 11.5 GB |
| 1,000 | 32 MB/s (256 Mbit/s) | 6 | 100 | ≤ 15 GiB | typical 320 MB, worst ≤ 3.8 GB | 115 GB |

The RAM columns are summed across the *fleet*. Each engine only holds its own slots (today 3:
§10), so one engine process carries ≤ 45 MiB (multipart) or ≤ 12 MB (segmented).

Request rates:
- Every session writes under its own `<file_uuid>` (a random uuid), so the write load is spread
  across prefixes, which is what S3's guidance asks for.
- 100 PUT/s in total is 3 % of what S3 documents for *one* prefix.
- Assembly adds one GET per segment (360 per session-hour) and ~22 multipart PUTs per
  session-hour, spread over time as sessions end.

For comparison:
- Opus at 24 kbit/s: 3 KB/s, 10.8 MB per session-hour.
- FLAC: lossless, smaller than PCM by a ratio Lane C measures on our own speech set before any
  claim is made.

**Verdict:** object storage handles this with orders of magnitude of headroom. MinIO on the
homelab NAS is bounded by NAS disk and network bandwidth (32 MB/s at 1,000 sessions), not by
request rate. A self-hosted deployment that never sees more than ~10 GPU cards never sees more
than ~30 live sessions (§10).

---

## 4. Durability on crash: three options, one recommendation

| | A. Keep the single multipart (today) | B. Persist the upload id and parts in checkpoints (plan §13.3's original idea) | **C. Segmented chunk objects + post-session assembly (Chime / LiveKit)** |
|---|---|---|---|
| Audio lost on an engine crash | ≤ 163.84 s + in-flight parts (D3) | Same as A: the id does not upload the part being filled | **≤ one segment (10 s) + the pending queue** |
| One failed write | Aborts everything (D1) | Same | Loses that segment only (a hole of known position) |
| Recovery mechanism | List the uploads, complete the contiguous parts. Deadline: 24 h on MinIO; never on S3 without a rule | Complete by the stored id. Adds a DB write per checkpoint and nothing the listing does not already give | List the segments (ListObjectsV2), assemble. No deadline: segments are complete objects |
| Readable mid-session | No | No | Yes: each segment is a complete object (strong consistency) |
| Header | Placeholder (D4) | Placeholder unless part-1 overwrite is proven | True length, written once at assembly |
| Engine IAM | `PutObject` + `AbortMultipartUpload`; with SSE-KMS also `kms:Decrypt` (multipart reads parts back) | Same | `PutObject` only; with SSE-KMS only `kms:GenerateDataKey` |
| Revoke | Abort; nothing appears | Same | Engine stops writing; the API deletes `live-parts/<uuid>/` (§4.4); the orphan sweep is the backstop |
| Extra moving parts | None | DB churn | One Celery task (assembly) and one key layout |

**Recommendation: C.** It is the documented industry pattern, the only option that bounds crash
loss to seconds, and it fixes D1, D2, D4 and D5 as a consequence of its shape. B is rejected: it
adds state the bucket listing already provides and fixes none of D1–D5.

KMS sources for the IAM row:
- Multipart with SSE-KMS needs `kms:Decrypt` on UploadPart, *"because Amazon S3 must decrypt and
  read data from the encrypted file parts before it completes the multipart upload"*
  (https://docs.aws.amazon.com/AmazonS3/latest/API/API_UploadPart.html).
- A single PutObject needs only `kms:GenerateDataKey`
  (https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingKMSEncryption.html).

### 4.1 Key layout (the contract; Rust and Python must agree)

```text
live-parts/<file_uuid>/<first_sample as 12-digit zero-padded decimal>.s16le   engine writes, PutObject only
live/<file_uuid>/audio.wav                                                     API assembles; the file's storage_path
```

- **The key is the segment's position.** `first_sample` is the sample index of the segment's
  first sample in session time (16 kHz). 12 digits cover 1.7 years.
- Lexical order equals time order, so a listing is already sorted.
- No per-segment WAV header. The body is raw s16le, mono, 16 kHz (`protocol::SAMPLE_RATE`).
- A normal segment is exactly `segment_samples = segment_s × 16000` samples. A segment is cut
  short only at session end or at a hole (§4.2).
- **A separate root, not `live/<uuid>/seg/`,** so that:
  1. the engine's policy is `PutObject` on `live-parts/*` and nothing on `live/*`;
  2. a lifecycle *prefix* rule can expire only the transient parts (S3 lifecycle prefixes are
     literal leading strings, so there is no wildcard in the middle of a path).
- Python constants: `backend/app/services/live/archive_keys.py` gains `PARTS_ROOT = "live-parts"`,
  `parts_prefix(file_uuid)`, `segment_key(file_uuid, first_sample)`, `parse_segment_key(key)`,
  and `archive_prefixes(file_uuid) -> tuple[str, str]` (both roots).
- Rust: `engine/crates/ot-engine-live/src/persist.rs` `PARTS_ROOT` and `segment_key()`.
- A unit test on each side pins the same three example keys (a cross-language golden: copy the
  literal strings into both tests).
- Writes use `PutMode::Create` (`If-None-Match: *`), so a segment is never overwritten. Read
  https://docs.rs/object_store/0.14.2/object_store/enum.PutMode.html and
  https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html. If the wave
  proves the silo image does not honour `If-None-Match` on PUT, use `PutMode::Overwrite` and
  record it. Today's policy already allows overwrite, so that is no regression.
- Every segment PUT carries an S3 additional checksum (SHA-256) if `object_store` 0.14.2 exposes
  it (`AmazonS3Builder::with_checksum_algorithm`; read its page first and cite it). Otherwise the
  end-to-end hash in §4.3 is the integrity check.

### 4.2 Engine behaviour (replaces the multipart code in `persist.rs`; the old code is deleted)

- **`on_frame(first_sample, samples)`** (must not block):
  - Append the samples to the current segment buffer.
  - **On a frame whose `first_sample` is past the buffer's end** (a ring gap), close the current
    segment short and start the next one *at the frame's `first_sample`*. Keep today's
    `MAX_GAP_BYTES` silence fill *only* for gaps ≤ 1 s, so tiny jitter does not create a segment
    per frame. Longer gaps become holes, and assembly fills them with silence. Time is always
    preserved (this fixes D2).
  - When the buffer reaches `segment_samples`, hand it to the uploader with `try_send`.
- **Uploader task, one per session.** It holds a `VecDeque` of pending segments bounded by
  `max_pending_s` (default 120 s = 12 segments ≈ 3.8 MB).
  - It PUTs in order with `object_store`'s own retry (`RetryConfig`, unchanged).
  - A segment that still fails is re-queued at the back up to `segment_retries` (default 5) with
    the crate's backoff, then dropped and recorded as a hole.
  - When the queue is full, the **oldest pending** segment is dropped (it is recorded as a hole):
    the newest audio is worth more to a user who is still talking.
  - The socket reader is never awaited (today's `try_send` rule).
- **Events** (via the session's `EventSink`):
  - `degraded { what: archive_delayed }` once pending exceeds 30 s, and once more after it drains
    and builds up again (hysteresis);
  - `degraded { what: archive_lost }` the first time a segment is dropped.
  - New `DegradedWhat` variants in `engine/crates/ot-engine-live/src/protocol.rs`. The JSON schema
    and the frontend types are regenerated (`npm run generate:live-types`).
- **Hash.** An incremental SHA-256 over the *session's PCM stream as assembly will lay it out*
  (holes count as zero samples of their length). It is reported as `pcm_sha256` together with
  `total_samples`, `segments_written` and `holes: [(first_sample, samples)]`.
- **finish.** Flush the partial last segment, drain the queue with a deadline of
  `shutdown.drain_s`, then report the outcome. `complete = holes.is_empty() && !dropped`.
- **abort (revoke).** Cancel and drop everything pending, and issue no further PUTs. The engine
  cannot delete (least privilege); Python does (§4.4).
- **`ArchiveOutcome`** (`parts.rs`) becomes `{ layout: Segments, object_prefix, total_samples,
  segments, pcm_sha256, holes, complete }`. `object_key`/`bytes`/`sha256` are removed from the
  engine side, because the engine no longer produces the final object.

### 4.3 Assembly (Python, Celery, the "concatenation pipeline")

- New module **`backend/app/services/live/archive_assembly.py`** (pure logic plus storage calls
  through `minio_service`; no SQL):
  - `list_segments(file_uuid) -> list[Segment]`: ListObjectsV2 under `live-parts/<uuid>/` (the
    client paginates), keys parsed by `archive_keys.parse_segment_key`. A key that does not parse
    is skipped and logged, never trusted.
  - `plan(segments, total_samples | None) -> AssemblyPlan`: runs in order. A hole (the next
    `first_sample` is past the previous end) becomes silence of the exact length. Overlap (a
    previous end past the next `first_sample`) is impossible with `PutMode::Create` and correct
    keys, so it is a refusal (`AssemblyError`), not a guess. With no `total_samples` (crash), the
    end is the last segment's end.
  - `assemble(file_uuid, expected: EngineReport | None) -> RecoveredArchive`:
    - Write the 44-byte WAV header with the **true** lengths.
    - Stream each segment's GET body, plus zero bytes for holes, into
      `minio_client.put_object(bucket, archive_key, data=<reader>, length=-1, part_size=16 MiB)`.
      minio-py does the multipart upload of unknown length. Memory is bounded by one part.
    - Compute SHA-256 over the PCM as written.
    - Compare it with `expected.pcm_sha256` when the engine reported one. A mismatch sets
      `complete=False` and logs an error; it never raises away the audio.
    - Read: https://min.io/docs/minio/linux/developers/python/API.html#put_object (the
      `length=-1` + `part_size` form) and `#list_objects`.
  - **Idempotent.** If `live/<uuid>/audio.wav` exists and there are no parts, return it as it is
    (a retry after the parts were deleted). If both exist, re-assemble: assembly is deterministic,
    so the overwrite is identical.
  - `delete_parts(file_uuid)`: runs only after `stat_object` confirms the assembled object and the
    DB row points at it.
- New task **`backend/app/tasks/live_assembly.py`** `live.assemble_archive(session_id)`:
  - Routed to `CeleryQueues.UTILITY` (`core/celery_routing.py`, beside `live.sweep_sessions`).
  - `acks_late`, idempotent, bounded retries with backoff on `STORAGE_UNAVAILABLE_ERRORS`.
  - Steps:
    1. Read what the session row stored (the engine's report, in `live_session.archive` JSONB,
       which already exists and is documented as "the multipart archive": reword it).
    2. `assemble`.
    3. In one transaction: `media_file.storage_path/file_size/content_type="audio/wav"` (moved
       here from `finalise._store_recording`) and `live_session.archive_key`/size/sha.
    4. Commit.
    5. `delete_parts`.
    6. Dispatch the transcription pipeline (today's `ports.dispatch`).
  - Nothing holds a DB transaction across the object store (`backend/app/tasks/CLAUDE.md` rule).
- **`finalise.finalise_session`** changes:
  - It still claims, saves the draft and deletes the checkpoints.
  - It stores the engine's report on the session row and dispatches `live.assemble_archive`
    instead of the transcription pipeline.
  - **Legacy layout:** a `SessionEnded` without the new fields (an old engine during a rolling
    upgrade) keeps today's path: `storage_path = object_key`, dispatch the pipeline. That branch is
    removed in the release after this ships (§11).
- **`sweeper._abandon`** changes:
  - It replaces `complete_or_abort(key)` with "parts exist → finalise with an empty report, which
    dispatches assembly from the listing".
  - It keeps `complete_or_abort` for a legacy multipart key for one release (§11).
- **Recovery (`recovery.py`)** and **orphans** use `archive_keys.archive_prefixes` (both roots).
- **Batch pass.** Unchanged. It reads `storage_path` through the existing presigned source
  (`engine_client/media.py:151`). The assembled object is an ordinary WAV.

### 4.4 Revoke and erasure

- The `SessionEnded(reason=revoked)` path and the erasure path call
  `archive_recovery.discard_engine_archive(file_uuid)`, extended to delete both prefixes
  (`live-parts/<uuid>/` objects, plus `live/<uuid>/` objects and any legacy uploads).
- `archive_orphans.sweep` lists both roots (`listed_file_uuids` takes `live/` and `live-parts/`).
  Its keep rule for `live-parts/<uuid>/`: a session of the file is `minted|open|ending`, **or an
  assembly is pending** (the session is `ended`/`abandoned` and `storage_path` is still NULL), or
  the file is held. Without the second clause, the sweep would delete parts before assembly runs.
  The SQL goes in `sweeper_queries.kept_archive_file_uuids`, with a query-plan test.
- `erasure_receipt/types.live_archive_prefixes` returns both prefixes per file; the receipt key
  `s3.media.live` counts both.

---

## 5. Codec

**What the engine decodes:**
- The pinned ffmpeg (`backend/docker/ffmpeg.sh`) keeps *"every decoder, demuxer, parser and
  bitstream filter … enabled"*, so the batch decoder reads Ogg/Opus, WebM/Opus, FLAC and WAV.
- Proof in production: the browser backup is `audio/webm;codecs=opus` and goes through the same
  batch pass after `/recover`.
- Encoders are an allow-list (`REQUIRED_ENCODERS`). It has no `flac` and no `libopus` in the
  production profile (`flac` is a test-fixture encoder only). The live engine has no Opus encoder
  in-process (no `opus`/`audiopus`/`ogg` crate in `engine/Cargo.lock`).

| Option | Size per session-hour | Quality for re-transcription | Work |
|---|---|---|---|
| **PCM s16le (keep)** | 115.2 MB | Lossless. It is what the model saw live | None |
| FLAC at assembly (Lane C) | Measured by Lane C (lossless) | Lossless; Google recommends FLAC/LINEAR16 | Add `flac` to `REQUIRED_ENCODERS` and its guard test; assembly calls the engine's `Media.Render` to write `audio.flac` |
| Ogg/Opus 24–32 kbit/s | 10.8–14.4 MB | Lossy. Xiph: 16 kbit/s is fullband speech and 24 kbit/s is "fullband" for mono audiobooks. Google: lossy *"may reduce accuracy"* | Opus encoder in the engine (libopus binding) or `libopus` in ffmpeg; RFC 7845 framing |

**Opus and Ogg facts, if an Opus tier is ever built:**
- Opus always runs on a 48 kHz clock. *"The value in the granule position field always counts
  samples assuming a 48 kHz decoding rate"*, and the header's input rate *"is not the sample rate
  to use for playback"* (RFC 7845 §4, §5.1: https://datatracker.ietf.org/doc/html/rfc7845).
- MIME type `audio/ogg`, extension `.opus`. Pages carry a checksum, and demuxers *"need to be
  prepared to deal with truncated streams"*, which suits crash-truncated files.
- The codec: RFC 6716 (https://datatracker.ietf.org/doc/html/rfc6716).
- Bitrates: https://wiki.xiph.org/Opus_Recommended_Settings (Xiph is the codec's maintainer).

**Recommendation:**
- The archive is the input of the batch pass that produces the record, and of any future
  re-transcription with a better model. Keep it **lossless**.
- At 115 MB per session-hour, storage is not where the money goes (§7.3).
- Ship PCM now. Lane C converts at assembly to FLAC once the ratio is measured on our speech set
  (`benchmark/`, the Karpathy set). Segments stay PCM in both cases: they live for minutes.
- An Opus "compact tier" for recordings older than N days is an owner decision (O-3), not a
  default.
- Not in scope: Opus *on the wire* (browser → engine) for poor networks. That is LiveKit's WebRTC
  argument (prior-art plan S17), a protocol change, and separate from the archive.

---

## 6. What changes for the engine's privileges

| | Today | After Lane B |
|---|---|---|
| MinIO policy `ot-engine-live-archive` (`docker-compose.yml` `configs.ot_engine_archive_policy`) | `s3:PutObject`, `s3:AbortMultipartUpload` on `<bucket>/live/*` | `s3:PutObject` on `<bucket>/live-parts/*` only |
| Reads, lists, deletes | none | none (unchanged) |
| AWS + SSE-KMS | `kms:GenerateDataKey` + `kms:Decrypt` | `kms:GenerateDataKey` only |

The test is `backend/tests/unit/test_engine_live_archive_credentials.py`, which pins the policy
document. Update it: red first, with the new expected policy.

---

## 7. Lifecycle, retention, cost, encryption, prefixes

### 7.1 Incomplete multipart uploads

- **AWS S3.** Without a rule, incomplete uploads are never aborted and their parts are billed.
  Add a bucket-wide `AbortIncompleteMultipartUpload { DaysAfterInitiation: 2 }`. Two days is
  longer than any session (`max_s`) plus a weekend of sweeper downtime. The rule matters for every
  multipart upload in the bucket: the browser's chunked uploads (`multipart_upload.py`) and the
  assembler's own put. Sources:
  https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutBucketLifecycle.html (*"you don't have to
  pay storage costs for them"*) and
  https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpu-abort-incomplete-mpu-lifecycle-config.html.
- **MinIO / silo.** *"MinIO AIStor removes incomplete multipart uploads automatically, so you do
  not need a lifecycle rule for them. Lifecycle rules do not act on multipart uploads. The server
  removes an upload when it is older than `api stale_uploads_expiry` (default 24h)"*, checked
  every `api stale_uploads_cleanup_interval` (default 6h)
  (https://docs.min.io/aistor/administration/object-lifecycle-management/lifecycle-rule-patterns/).
  - Lane A sets `MINIO_API_STALE_UPLOADS_EXPIRY` explicitly in `docker-compose.yml` with a comment
    (the current default, `24h`), so the deadline is visible.
  - Lane A proves the value with `mc admin config get ot api` in the wave test.
  - It must stay above the longest allowed session (`recording_max_duration`) plus the sweeper's
    cadence. The guard is a unit test that compares the compose value with the DB default for the
    recording limit.

### 7.2 Segment backstop and retention alignment

- **Parts** (`live-parts/`): transient. Assembly deletes them; the orphan sweep is the second
  line. Third line, a lifecycle rule:
  - MinIO: `mc ilm rule add ot/<bucket> --prefix "live-parts/" --expire-days 14
    --noncurrent-expire-days 1`, added to `minio-init` and idempotent. Read
    https://docs.min.io/aistor/reference/cli/mc-ilm-rule/mc-ilm-rule-add/ before writing it. The
    noncurrent clause matters on a versioned bucket (`services/storage_versions.py`).
  - S3: the equivalent `Expiration { Days: 14 }` + `NoncurrentVersionExpiration` on prefix
    `live-parts/`, documented in the cloud deployment docs. Terraform/CDK is the AWS milestone's.
  - 14 days is chosen to be far longer than any assembly retry. A metric
    `ot_live_assembly_pending{age}` and the sweeper log turn a stuck assembly into an alert long
    before then.
- **The assembled object** is the file's `storage_path`, so everything that already governs files
  applies unchanged:
  - `files.retention_days` auto-deletion (`system_settings_service.get_retention_config`);
  - the trash purge;
  - legal hold: `hold_guard.py` is the single source; the storage-plane mirror is
    `minio_service.set_object_legal_hold`, which is best-effort and needs object lock at bucket
    creation;
  - erasure receipts.
- **Legal hold during a live session.** `archive_orphans` already keeps a held file's prefix.
  Assembly *creates* the recording (storage_path is NULL until then), exactly as `finalise` does
  today, so it is not a content mutation. `backend/tests/unit/test_hold_freeze_coverage.py`
  classifies writers: move `_store_recording`'s classification to the assembly task; do not add a
  new exemption.

### 7.3 Cost

- **Storage** is linear in session-hours: 115.2 MB per session-hour as PCM, briefly doubled while
  parts and the assembled object coexist (minutes).
- **Requests per session-hour:** 360 segment PUTs, 360 GETs, 360 DELETEs, and ~22 assembly part
  PUTs.
- Prices change by region, so this plan quotes none. Multiply by the current
  https://aws.amazon.com/s3/pricing/. Requests are a small fraction of storage at these counts.
  On MinIO the only cost is disk.
- **Storage class.**
  - Parts stay in S3 Standard: they are transient. Standard-IA has a 30-day minimum; Glacier
    Instant Retrieval has a 90-day minimum and a 128 KB minimum object size
    (https://docs.aws.amazon.com/AmazonS3/latest/userguide/glacier-storage-classes.html).
  - Assembled recordings can transition to Standard-IA or Glacier Instant Retrieval after N days.
    Playback still works (millisecond access). This is a deployment choice (O-5), documented, not
    shipped.

### 7.4 Encryption

- **AWS.** Use SSE-KMS with **S3 Bucket Keys**. Many small segment PUTs make per-object KMS calls
  the dominant KMS cost, and Bucket Keys *"reduce AWS KMS request costs by up to 99 percent"*
  (https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-key.html). `object_store` supports
  `with_sse_kms_encryption` and `with_bucket_key`
  (https://docs.rs/object_store/0.14.2/object_store/aws/struct.AmazonS3Builder.html). Prefer
  bucket-default encryption so that no client needs the key id.
- **MinIO.** Today's compose uses `MINIO_KMS_SECRET_KEY` (a static single key). MinIO's own docs
  list the static key as for testing/evaluation, *"Not for production"*. For production they point
  to MinIO KMS (or KES, now legacy) (https://docs.min.io/aistor/reference/aistor-server/settings/server-side-encryption/,
  https://docs.min.io/community/minio-object-store/reference/minio-server/settings/kes.html).
  - This affects every object, not only live, and is out of this plan's scope. File it as its own
    issue (Lane A, docs step 4).
  - The static key also cannot be rotated.

### 7.5 Per-tenant prefixes

- **Not needed for scale.** S3 scales per prefix, and the random `<file_uuid>` already spreads
  keys.
- **Not the isolation boundary.** The engine never learns the tenant: the API resolves it from
  the session row.
- Keep `live-parts/<file_uuid>/`.
- A tenant that requires its own KMS key is a later feature: a per-tenant `x-amz-server-side-encryption-aws-kms-key-id`
  at assembly time and a per-tenant store in the engine. Not in this plan.

---

## 8. Credentials in the cloud: workload identity

- **Self-hosted (compose).** Unchanged in kind: the scoped static MinIO user from `minio-init`,
  read from files. It only changes prefix (§6).
- **AWS.** Give the engine an IAM role and no keys:
  - on EKS: **EKS Pod Identity** (*"similar to the way that Amazon EC2 instance profiles provide
    credentials"*, https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html) or IRSA
    (https://docs.aws.amazon.com/eks/latest/userguide/iam-roles-for-service-accounts.html);
  - on ECS: a task role (https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task-iam-roles.html);
  - on EC2: an instance profile (https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_use_switch-role-ec2_instance-profiles.html).
  - **What `object_store` 0.14.2 already supports** (`AmazonS3Builder::from_env`): web identity
    (`AWS_WEB_IDENTITY_TOKEN_FILE` + `AWS_ROLE_ARN`, i.e. IRSA), container credentials
    (`AWS_CONTAINER_CREDENTIALS_RELATIVE_URI` / `_FULL_URI` / `_AUTHORIZATION_TOKEN_FILE`, used by
    ECS and EKS Pod Identity) and IMDSv2 instance credentials. Nothing is hand-rolled.
  - **Lane D change.** `[live.archive] credentials = "files" | "ambient"` (and the same for the
    batch object source `S3Config`).
    - `"files"` is today's behaviour.
    - `"ambient"` builds with `AmazonS3Builder::from_env()` and sets no keys, so the crate's chain
      resolves them.
    - Validation in `ot-engine-config/src/validate.rs`: `ambient` requires empty key-file paths,
      and `files` requires both.
  - The engine role's policy is §6's (`s3:PutObject` on `arn:aws:s3:::<bucket>/live-parts/*`)
    plus `kms:GenerateDataKey` on the bucket key.
  - The API's role: Python's minio-py has IAM providers (`minio.credentials.IamAwsProvider`:
    IRSA, ECS and EC2). Read https://min.io/docs/minio/linux/developers/python/API.html (the
    credentials section) for the pinned version and cite it in the lane.
- **GCP.** Workload Identity Federation for GKE
  (https://cloud.google.com/kubernetes-engine/docs/concepts/workload-identity). It needs the native
  GCS store (`object_store::gcp::GoogleCloudStorageBuilder`, Application Default Credentials).
  GCS's S3 interoperability uses static HMAC keys, which defeats the purpose. Deferred until a GCP
  deployment exists.

---

## 9. Backpressure and failure: what happens, and what the user sees

| Situation | Today | After Lane B |
|---|---|---|
| Store slow (each PUT takes seconds) | `wait_for_capacity(2)` stalls the pump; the 256-frame queue (~10 s) fills; frames are dropped and **time shifts** (D2); the user sees nothing | Segments queue up to `max_pending_s` (120 s). At 30 s pending the user sees *"Saving the recording to the server is delayed. Your browser is keeping a backup."* Nothing is lost while the queue holds. |
| Store down for longer than the queue | A part fails after retries → **the whole upload is aborted** (D1); `SessionEnded` reports no archive; no batch pass; the user is not told | The oldest pending segment is dropped as a hole; the user sees *"Part of this recording could not be saved on the server. Keep this tab open: your browser's backup will be offered when you stop."* Captions continue (ASR reads the ring, not the store). |
| Store down at session start | `put_multipart` fails → no archive (`"the browser backup is the copy"` log) | Same rule, made visible: `archive_lost` is sent at once |
| Engine crash | Up to ~164 s + in-flight lost (D3); the sweeper completes the rest (≤ 24 h on MinIO) | ≤ 10 s + the pending queue lost; the sweeper assembles from the parts with no deadline |
| Store slow at assembly | n/a | The Celery task retries with backoff; the file stays `PROCESSING` (as it already is until the batch pass) |

**End of a session with holes:**
- `SessionEnded.archive_complete = false` and `holes` are stored on the session row.
- The batch pass runs on the assembled audio, with silence in the holes, so time stays aligned
  with the draft.
- The file detail page shows "Recording incomplete: N s missing", with an action to replace the
  recording with the browser backup. This needs `/recover` to accept an `ended` session whose
  archive is incomplete: owner decision O-4. Today it is 409.

The frontend strings land in all 12 locales (`frontend/src/lib/i18n/locales`, `npm run
check:i18n`).

---

## 10. The real bottleneck is the GPU, not storage

Live capacity is a hard slot count per engine (`engine/crates/ot-engine-live/src/slots.rs`, no
queue: a session without a slot is told `busy`).

The shipped default (`engine/config/defaults.toml` `[live] max_redecode_sessions`) is
**`{ parakeet = 2, whisper = 1 }` per engine, i.e. per card**. These counts are provisional (G0
row S6b has not measured them), and the arithmetic in the TOML comment behind them is:
- a Parakeet session re-decodes a window of up to 15 s every 1 s hop at ~170 ms per window, so
  two sessions take about a third of a 3080 Ti and leave the rest to batch;
- Whisper turbo pads every window to 30 s at 0.3–0.8 s each, so one session.

1,000 concurrent live sessions therefore need on the order of **330–500 cards**. The NVIDIA
streaming model (15 MiB VRAM per stream, batched; `max_streams = 0` today because no model is
installed) is the only thing that changes this ratio, and its residency is unmeasured (S7). On the
same 1,000 sessions, the archive costs 32 MB/s and ~100 PUT/s.

**Conclusion:** improve the archive for *durability and correctness* (D1–D5). Capacity planning
for live is a GPU question that S6b/S7 answer.

---

## 11. Migration and compatibility

- **Existing `live/<uuid>/audio.wav` objects** are files' `storage_path`. They stay as they are:
  no migration, no rewrite. Their `0xFFFFFFFF` header keeps decoding (ffmpeg reads to EOF). A
  rewrite to fix the header is not worth the risk to held files.
- **Proto.** `SessionEndedRequest` (`engine/proto/ot_engine/v1/engine.proto:1764`) gains:
  - `ArchiveLayout archive_layout = 12`, where `0 = ARCHIVE_LAYOUT_MULTIPART_WAV` is the legacy
    default so that an old engine reads as legacy;
  - `uint64 total_samples = 13`;
  - `uint32 segments = 14`;
  - `string pcm_sha256 = 15`;
  - `repeated ArchiveHole holes = 16`.

  For the segments layout, fields 4–6 (`object_key`, `bytes`, `sha256`) are set to the parts
  prefix, 0 and "". The contract `minor` version is bumped and the Python stubs regenerated (the
  drift hook enforces both). `CheckpointRequest` is unchanged: the bucket listing is the truth,
  not the checkpoint.
- **Rolling order:** API first, then engine. A new API handles both layouts. A new engine against
  an old API is refused by the contract check (`backend/app/engine_client/contract.py`), which is
  the existing rule.
- **The legacy path is kept for exactly one release:** `finalise`'s legacy branch, `sweeper`'s
  `complete_or_abort` for a `live/<uuid>/audio.wav` upload, and `archive_orphans`' abort of
  legacy uploads. A sessions-in-flight upgrade needs it until MinIO's 24 h expiry or the S3 abort
  rule clears the last legacy upload. Open the removal issue in the same PR (labelled for the next
  milestone) and name it in a `# Removed in` comment on each branch. This is a bounded drain, not
  a second permanent path (root `CLAUDE.md`: "delete the old one").
- **Compose.**
  - `minio-init`'s policy switches to `live-parts/*` in the same release as the engine. Both ship
    in one compose file, so they cannot skew.
  - `mc ilm rule add` has **no `--id` flag** and its reference page does not say that re-adding
    replaces a rule
    (https://docs.min.io/aistor/reference/cli/mc-ilm-rule/mc-ilm-rule-add/). `minio-init`
    therefore runs `mc ilm rule ls --json ot/<bucket>` first:
    - no rule with prefix `live-parts/`: add one;
    - a rule with different values: `mc ilm rule edit --id <found id>`;
    - otherwise: do nothing.

    `minio-init` runs every start, so this must not stack duplicate rules. The wave test asserts
    exactly one.
- **Fresh deployments** (`--fresh`) get the same `minio-init`, so nothing is special.

---

## 12. Lane plan

Standards that apply (root `CLAUDE.md`, user rules):
- Rust: fmt, clippy and tests as gates.
- Python: ruff, mypy, bandit; SQL only in `*_queries.py`; a query-plan test per new query; no
  transaction across the object store.
- API: no handler blocks on the store; long work goes to Celery.
- Docker: non-root; `docker compose` with a space.
- i18n in 12 locales.
- Pre-commit both tiers through `scripts/safe-precommit.sh`. Never `--no-verify`.

Lanes run light checks only (unit and contract tests, hooks on touched files). The coordinator's
wave runs the integration rows. Every lane works in `.claude/worktrees/<lane>` and uses the main
checkout's `backend/venv` and `node_modules` (no installs). Rust lanes use a per-lane
`CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>` that is `cargo
clean`ed at merge.

**Docs-first rule for every lane:** before coding, read the official pages cited in this plan
for the packages it touches, at the pinned version (`object_store` 0.14.2, minio-py as pinned in
`backend/requirements.txt`, Celery as pinned), and list them in the commit body.

### Lane A: store hygiene and proof (v0.8.0; sonnet / medium; no format change)

Files:
1. `docker-compose.yml`:
   - add `MINIO_API_STALE_UPLOADS_EXPIRY=${MINIO_API_STALE_UPLOADS_EXPIRY:-24h}` to `minio` with a
     comment quoting §7.1;
   - add it to `.env.example` (advanced tier).
2. `backend/tests/unit/test_minio_stale_upload_expiry.py` (new):
   - parses the compose default and fails if it is below `recording_max_duration`'s maximum
     allowed value plus 1 h;
   - **red first:** with no explicit setting, the test fails because the value is absent.
3. `backend/tests/integration/test_live_archive_store_live.py` (new; **pending wave run**,
   real silo MinIO, dev stack):
   - (a) the scoped engine user can PUT under `live/` and is denied outside it;
   - (b) create a multipart upload as that user with 2 parts and do not complete it; then
     `archive_recovery.complete_or_abort` completes it and the object's length is header + parts.
     This is the unproven ListMultipartUploads-by-prefix behaviour (§1.1);
   - (c) `mc admin config get` shows the configured expiry.

   It cleans up after itself (`live_file_cleanup.py` pattern).
4. Docs: `docs-site/docs/operations/engine-preview.md` (the live archive section):
   - state what is stored, where, the crash-loss window, the 24 h MinIO deadline, and the S3
     rule an AWS deployer must add, with the JSON from §7.1;
   - update `backend/app/services/live/CLAUDE.md` and the module docstrings of `persist.rs` and
     `archive_recovery.py` with the MinIO lifecycle fact;
   - open a GitHub issue "MinIO static KMS key is not for production" (§7.4) with
     `gh issue create` plus labels and the project fields (`.github/CLAUDE.md`).

Commits:
- `chore(compose): pin MinIO stale multipart expiry for the live archive`
- `test(live): prove archive recovery against the real store`
- `docs(live): document archive durability and lifecycle`

### Lane B0: contract (v0.8.0; sonnet / medium; first, small, merged before B1/B2 start coding against it)

Files:
- `engine/proto/ot_engine/v1/engine.proto`: the §11 fields, `ArchiveLayout`, `ArchiveHole`,
  contract minor bump.
- The regenerated `backend/app/engine_client/_gen/*` (use the repo's generator; the drift hook
  checks it).
- `backend/app/services/live/archive_keys.py`: the §4.1 functions.
- `engine/crates/ot-engine-live/src/persist.rs`: only the `PARTS_ROOT` / `segment_key` /
  `parse_segment_key` functions and their test.
- Cross-language golden tests:
  - `backend/tests/unit/test_live_archive_keys.py`;
  - a Rust unit test in `persist.rs` with the same three literal keys:
    `live-parts/0b2c…/000000000000.s16le`, `…/000000160000.s16le`, `…/999999999999.s16le`.
  - **Red first:** the functions do not exist.

Commit: `feat(engine): declare the segmented live archive contract`.

### Lane B1: engine segmented archive (v0.8.0 if O-1 = yes; opus / high: it owns D1/D2 correctness)

Files:
- `engine/crates/ot-engine-live/src/persist.rs`: rewrite per §4.2. **Delete** the multipart code
  and its tests. If it grows past ~300 lines, split by concern into `persist/segmenter.rs`
  (frames → segments, holes, hash) and `persist/uploader.rs` (queue, PUT, retry, events).
- `engine/crates/ot-engine-live/src/parts.rs`: the new `ArchiveOutcome`.
- `engine/crates/ot-engine-live/src/protocol.rs`: `DegradedWhat::{ArchiveDelayed, ArchiveLost}`,
  then the schema regeneration the crate uses for `live.schema.json`.
- `engine/crates/ot-engine-server/src/live.rs`: `SessionEndedRequest` mapping (fields 12–16), and
  update its two tests at `:498`/`:522`.
- `engine/crates/ot-engine-config/src/live_schema.rs` + `engine/config/defaults.toml`
  `[live.archive]`: `segment_s = 10` (validated 2..=60), `max_pending_s = 120` (≥ 2 ×
  `segment_s`), `segment_retries = 5`, `delayed_after_s = 30`. Update the validation tests in
  `engine/crates/ot-engine-config/tests/`.

Tests, all in `persist.rs`/`persist/*` with `object_store::memory::InMemory` and a failing or
slow wrapper (as `RecordingUpload` does today). Each is **red first** against today's code:
1. Keys and sizes: 25 s of frames at `segment_s=10` gives exactly three objects at sample 0,
   160000 and 320000, with bodies of 320000, 320000 and 160000 bytes (red: today there is one
   object).
2. A crash leaves complete segments: drop the session without `finish`; the first two are
   readable with `get` (red: an unfinished multipart is not readable).
3. One failed PUT: a wrapper fails the second segment permanently. The others exist,
   `holes == [(160000, 160000)]` and `complete == false` (red: today everything is aborted, D1).
4. A dropped frame keeps time: a full queue drops a span. The next segment's key is its true
   `first_sample` and the hole is reported (red: D2, today the stream is shorter).
5. A slow store never blocks `on_frame` (time-bounded `on_frame` loop with a wrapper that sleeps
   per PUT). `archive_delayed` is emitted once past `delayed_after_s`, and `archive_lost` once on
   the first drop.
6. `pcm_sha256` equals the SHA-256 of the concatenated segment bodies with zero-filled holes.
7. Revoke: no PUT after `abort` returns.
8. `PutMode::Create`: a second PUT of the same key errors and is counted, not retried forever.

Commits, one per concern: segmenter; uploader and backpressure; events and protocol; config;
server mapping.

### Lane B2: Python assembly, finalise, sweeper, orphans, erasure (v0.8.0 if O-1 = yes; sonnet / high)

Files:
- New: `backend/app/services/live/archive_assembly.py` (§4.3), `backend/app/tasks/live_assembly.py`.
- Changed:
  - `finalise.py` (dispatch assembly; legacy branch);
  - `sweeper.py` (`_abandon` uses the parts);
  - `archive_recovery.py` (`discard_engine_archive` covers both prefixes; `complete_or_abort`
    marked legacy);
  - `archive_orphans.py` (both roots, the new keep rule);
  - `sweeper_queries.py` (`kept_archive_file_uuids` + pending-assembly clause);
  - `internal_rpc/live_control.py` (map the new `SessionEndedRequest` fields into `SessionEnd`;
    revoked → discard);
  - `erasure_receipt/types.py`;
  - `core/celery_routing.py`;
  - `models/live_session.py` (doc comment of `archive`; no migration: the JSONB column holds the
    report).
- Update the `backend/app/services/live/CLAUDE.md` table rows for the archive, the sweeper,
  orphans and erasure.

Tests, **red first**:
- `backend/tests/unit/test_live_archive_assembly.py` (new):
  - the plan fills a hole with exact silence;
  - overlap is refused;
  - the header carries the true lengths;
  - the streamed body equals header + segments + silence (fake minio client capturing the
    stream);
  - a sha match gives `complete`, a mismatch gives `complete=False`;
  - idempotent re-run after the parts are deleted;
  - an unparseable key is skipped.
- `test_live_finalise.py`: the segments layout dispatches `live.assemble_archive` and not the
  pipeline; the legacy layout keeps today's behaviour; `SessionEnded` twice dispatches assembly
  once.
- `test_live_sweeper.py`: an abandoned session with parts and no `SessionEnded` is finalised and
  dispatches assembly (red: today it calls `complete_or_abort` on `live/…/audio.wav` and finds
  nothing).
- `test_live_archive_orphans.py`:
  - `live-parts/<uuid>/` of an ended session with `storage_path` set is removed;
  - it is kept while `storage_path` is NULL (pending assembly), kept while open, and kept while
    held;
  - plus a query-plan test for the changed query (the repo's query-plan test pattern; no
    `OFFSET`).
- Erasure: `live_archive_prefixes` returns both prefixes; an erasure deletes parts.
- `test_engine_live_archive_credentials.py`: the policy is `s3:PutObject` on `live-parts/*` only.
- `test_task_routes_complete.py`: the new task is routed.
- `test_hold_freeze_coverage.py`: still green with the writer moved, and no new allowlist entry.

**Pending wave run:**
- an integration test on the real store: the engine writes parts as the scoped user; kill the
  engine (stop the container, never a signal) mid-session; the sweeper assembles; the batch
  decode's sample count equals samples sent minus at most one segment plus the pending queue;
- the e2e: a live session gives a final transcript, and the parts are gone.

### Lane B3: compose and frontend (v0.8.0 if O-1 = yes; sonnet / medium)

Files:
- `docker-compose.yml`:
  - the `ot_engine_archive_policy` content becomes §6;
  - `minio-init` adds the `mc ilm rule add … --prefix "live-parts/" --expire-days 14
    --noncurrent-expire-days 1`, made idempotent by the check-then-add/edit in §11 (the root
    alias already exists in that script);
  - the comments are updated.
- `frontend/src/lib/live/generated/protocol.d.ts` (regenerated) and the event reducer
  (`transcriptModel.ts` / `stores/liveSession.ts`): handle `archive_delayed` and `archive_lost`
  with a banner. Keep the backup Blob and never discard it while `archive_lost` was seen.
- The 12 locale files.
- If O-4 = yes, the recover offer on the file page.

Tests: vitest for the reducer (an `archive_lost` event sets the flag, and the flag survives
`ended`), plus `npm run check:i18n`.

**Pending wave run:** open the live page in a browser on `DISPLAY=:11`, stop MinIO through
`./opentr.sh` mid-session, and see the banner (screenshot).

### Lane C: FLAC at assembly (later; sonnet / medium; after a measurement)

1. Measure the PCM→FLAC ratio on `benchmark/` speech with the pinned ffmpeg (test profile has
   `flac`).
2. If the gain is ≥ 30 %, add `flac` to `REQUIRED_ENCODERS` in `backend/docker/ffmpeg.sh` and to
   its guard test.
3. Assembly then renders through the engine's `Media.Render`, so Python never encodes.
4. `storage_path` ends in `.flac` with content type `audio/flac`.

Old WAV archives stay as they are.

### Lane D: workload identity (with the AWS milestone; sonnet / high)

- §8: `credentials = "files" | "ambient"` in `S3Config` and `[live.archive]`, built with
  `AmazonS3Builder::from_env()` (no hand-written credential chain); config validation tests.
- Python: a minio-py `IamAwsProvider` path behind a setting.
- Docs: the IAM policy JSON for the engine role (§6) and the bucket lifecycle (§7.1, §7.2).
- **Pending:** an AWS sandbox run.

### Sequencing

```text
A ─────────────────────────────► (merge any time; wave proves today's recovery on silo)
B0 ─► B1 (engine) ┐
   └► B2 (python) ┼─► wave: real-store kill test, e2e, i18n, browser check ─► tag
   └► B3 (compose+frontend) ┘
C, D: later milestones
```

B1, B2 and B3 run in parallel once B0 is merged: B0 fixes the keys and the proto.

### Wave verification (coordinator, once, on the merged tree)

- `scripts/safe-precommit.sh run --all-files` and `--hook-stage pre-push`.
- `./scripts/run-integration-tests.sh`, including the two new `*_live.py` tests.
- The e2e smoke.
- `cargo test -p ot-engine-live -p ot-engine-server -p ot-engine-config`.
- One manual run:
  1. `./opentr.sh start dev`;
  2. start a live session for 2 minutes;
  3. stop and restart the `ot-engine` container mid-session. `./opentr.sh restart-backend
     --only` does **not** list `ot-engine` (`scripts/lib/restart-services.sh:9`), so ask the
     coordinator for the sanctioned way (a container stop, never a signal: root `CLAUDE.md`).
     Adding `ot-engine` to that list may be part of this wave;
  4. confirm the sweeper's assembly, the decoded duration, and that `mc ls ot/<bucket>/live-parts/`
     is empty afterwards.

### Owner decisions

- **O-1.** Ship the segmented archive (B0–B3) in v0.8.0, or Lane A only in v0.8.0 and B in the
  next release? Recommended: B in v0.8.0. It removes D1/D2, which silently corrupt or lose
  recordings today.
- **O-2.** Segment length: 10 s is recommended (Chime uses 5 s). The range allowed is 2–60 s.
- **O-3.** An Opus compact tier for old recordings? Recommended: no, until someone asks for it;
  lossless is the record.
- **O-4.** Allow `/recover` to replace an `ended` session's archive when it is incomplete (holes
  reported)? Recommended: yes. It needs a legal-hold check (already first in `recover`).
- **O-5.** Storage-class transitions for assembled recordings: a cloud deployment choice,
  documented, not a default.
