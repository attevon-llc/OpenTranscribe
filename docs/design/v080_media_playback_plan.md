# v0.8.0 plan: on-demand media playback (Jellyfin/Plex-style HLS transcode)

Status: plan, 2026-12-06. Owner request of 2026-12-06: every upload must play in the browser,
including formats the browser cannot decode. On a homelab without much object storage, transcode on
the fly like Jellyfin and Plex instead of storing converted copies. Ships in v0.8.0.

This plan **supersedes the stored-copy design of issue #1055** (milestoned v1.0.0) and the
`media.create_playback_rendition` audio-only renditions of #1054. It also replaces the #1055 split
recorded in `v080_rust_clustering_and_pull_in_plan.md` (remux in RF-M, transcode left at v1.0.0).
It builds on the engine's sandboxed FFmpeg CLI child (DR-4 design (b), lane L1D-M) and does not
add a second child.

A fresh agent can execute this file alone. Section 10 holds the lanes, file ownership and order.

---

## 0. Sources read (cite these; do not re-derive)

| Topic | Source | What we take from it |
|---|---|---|
| Jellyfin playback types | jellyfin.org/docs/general/post-install/transcoding | Direct Play, then Remux (container only), then Direct Stream (audio only), then Transcode (video). The decision comes from a client device profile. |
| Jellyfin on-demand HLS | `Jellyfin.Api/Controllers/DynamicHlsController.cs` (master) | `GetSegmentLengthsInternal`: the VOD playlist lists **every** segment up front, computed from runtime ÷ segment length, with a shorter last segment. A segment request that is not cached restarts ffmpeg (`KillTranscodingJobs` then `StartFfMpeg` at `-start_number N`) when there is no job, when the request is behind the job, or when it is more than `24 / segmentLength` segments ahead. A segment counts as ready when the next one exists or the job has exited. fMP4 uses `-hls_segment_options movflags=+frag_discont+skip_sidx`. |
| Jellyfin keyframes | `MediaBrowser.Controller/MediaEncoding/EncodingHelper.cs` `GetHlsVideoKeyFrameArguments` | libx264: `-force_key_frames:0 "expr:gte(t,n_forced*<seg>)"` plus `-sc_threshold:v:0 0`. NVENC/QSV/AMF cannot force keyframes this way, so they set `-g`/`-keyint_min` to segment × fps instead. |
| Jellyfin throttling | `MediaBrowser.Controller/MediaEncoding/TranscodingThrottler.cs` | Pauses ffmpeg when the transcode is more than `ThrottleDelaySeconds` (minimum 60 s) ahead of the download position, by writing a pause key to ffmpeg's stdin (`p`/`u` is a jellyfin-ffmpeg patch; `c` on upstream). We get the same effect from pipe backpressure (§3.4), with no stdin keys and no signals. |
| Jellyfin cleanup | `MediaBrowser.MediaEncoding/Transcoding/TranscodeManager.cs` | `PingTranscodingJob` with a kill timer: an idle job is killed and its files are deleted. |
| HLS | RFC 8216 §4.3.3.1 (`EXT-X-TARGETDURATION` ≥ every rounded segment duration), §4.3.3.5 (`PLAYLIST-TYPE:VOD` cannot change), §4.3.2.5 (every fMP4 segment needs `EXT-X-MAP`), §4.3.5.1 (`EXT-X-INDEPENDENT-SEGMENTS`), §4.3.3.4 (`EXT-X-ENDLIST`) | Playlist format, §3.3 |
| FFmpeg HLS muxer | ffmpeg.org/ffmpeg-formats.html (hls muxer) | `hls_playlist_type vod` forces `hls_list_size 0`. `temp_file` writes then renames. Segments start on keyframes unless `split_by_time` is set. We do **not** use the hls muxer (§3.4). |
| FFmpeg mp4 muxer | ffmpeg-formats.html "mov, mp4, ismv" movflags | `frag_keyframe`, `empty_moov`, `default_base_moof`, `skip_sidx`, `frag_duration` |
| FFmpeg options | ffmpeg.org/ffmpeg.html | input `-ss` (accurate seek is the default when transcoding), `-output_ts_offset`, `-force_key_frames expr:`, `-fps_mode` |
| hls.js 1.7.4 | `github.com/video-dev/hls.js/blob/master/docs/API.md`, npm `hls.js@1.7.4` (latest on 2026-12-06) | `Hls.isSupported()`, `loadSource`/`attachMedia`, `maxBufferLength` (default 30 s), `backBufferLength`, `preferManagedMediaSource` (ManagedMediaSource is the fallback when `MediaSource` is missing, which is iOS Safari 17.1+), fatal error recovery with `recoverMediaError()`. Safari without MSE plays the playlist natively when `canPlayType('application/vnd.apple.mpegurl')` is non-empty (hls.js README "Getting started"). |
| Video.js 10 | `frontend/node_modules/@videojs/html/docs/reference/components/{hls-video,hlsjs-video}.md` | The `<hlsjs-video>` element would **replace** the host `<video>` that the #1327 `PlayerHandle` seam is built around. hls.js attached to the existing `<video>` keeps that seam unchanged, so we attach hls.js directly (§8). |
| Client capability | MDN `MediaSource.isTypeSupported()` (boolean, "likely" only) and `HTMLMediaElement.canPlayType()` (`"probably"`/`"maybe"`/`""`) | §1.2 |
| NVENC in containers | docs.nvidia.com container-toolkit "docker-specialized": `NVIDIA_DRIVER_CAPABILITIES` values `compute,compat32,graphics,utility,video,display`; `video` is "required for using the Video Codec SDK"; unset means `utility,compute`; the variable **replaces** the defaults | §5 |
| nv-codec-headers | `github.com/FFmpeg/nv-codec-headers` tag `n12.2.72.0` (README: Linux driver ≥ 550.54.14). MIT-licensed headers. Tarball sha256 `dbeaec433d93b850714760282f1d0992b1254fc3b5a6cb7d76fc1340a1e47563` (computed 2026-12-06 from `archive/refs/tags/n12.2.72.0.tar.gz`). FFmpeg 8.1.4 `configure` accepts `ffnvcodec >= 12.1.14.0`. | §5 |
| Rust crates | docs.rs `m3u8-rs` 6.0.1 (writes a `MediaPlaylist` with `Vod`, `end_list`, `target_duration`, `version`; has `Map`); `mp4-atom` 0.17.1 (decodes `Moof`/`Traf`/`Tfdt`/`Moov`/`Mdhd`, `Header::read_from` reads incrementally without loading `mdat`). No maintained crate does sandboxed on-demand HLS serving. | §3 |
| tower-http | docs.rs `tower-http` 0.7.1 `services::fs::ServeFile` (Range, `Last-Modified`, conditional requests) | engine serves finished segment files |

Repo facts (measured):

- Our FFmpeg is the pinned source build in `backend/docker/ffmpeg.sh`: 8.1.4, `--disable-autodetect`, GPL-3.0, libx264 included. It has the mp4, hls and segment muxers. **It has no NVENC**: autodetect is off and nv-codec-headers are absent. Lanes test against the extracted pin at `/mnt/nvm/repos/transcribe-app/.claude/tmp/ffmpeg-8.1.4` (`LD_LIBRARY_PATH=<dir>/lib`). Never use the host's distro ffmpeg 6.1.1.
- #1055 costs (ffmpeg 7.1.5, 48-core host, 1080p30 source). x264 `veryfast` CRF 23 to 720p takes about 1.1 cores per second of media (992 CPU-s per 900 s). AAC 128k audio takes about 1.5 CPU-min per hour. NVENC halves the CPU cost, not more, because decode and scale stay on the CPU.
- Engine: `ot-engine-audio` already has `child.rs` (socketpair stdin/stdout, empty env, TERM-only supervision), `sandbox.rs` (`SandboxPolicy { cpu_seconds, address_space_mib, parent_pid, readable_files }`, Landlock read-only, seccomp), `source/` (presigned range reads with SSRF checks, `decode.allowed_hosts`) and `spool/`. L1D-M (worktree `.claude/worktrees/l1d-media`) is adding the design (b) CLI child, `decode.ffmpeg_path` and `decode.input_spool_max_mib` to `engine/config/defaults.toml`, `ot-engine-config/src/{schema,validate}.rs`.
- Engine HTTP is axum 0.8 with an internal-secret middleware for registered routes (`ot-engine-server/src/http.rs`). The engine is on the internal network only. The rootfs is read-only and `pipeline_scratch` is mounted `:ro`.
- Engine admission classes: `Live > Interactive > Bulk > Backfill` (`ot-engine-core/src/class.rs`). The VRAM governor (`ot-engine-gpu/src/governor.rs`) has `register_external(model, declared_bytes, probe)` and `pressure(bytes) -> None|Evict|Shrink`.
- Auth: community edition uses httpOnly cookies, cloud uses a bearer header (`frontend/src/lib/axios.ts`). A `<video>`, or Safari's native HLS, cannot add a header. So segment URLs carry their own short-lived credential, as presigned URLs do today (§2).
- Settings: DB-backed `SystemSettings` with a `<prefix>.*` key family read by `get_settings_map`, coded defaults, and an admin card (pattern: `services/scheduled_job_settings.py`, `api/endpoints/admin_settings.py`, `components/settings/AudioExtractionSettings.svelte`).
- SQL lives in `services/*_queries.py` modules (there is no `repositories/` dir). New queries go in `services/playback/queries.py`.

---

## 1. Decision ladder

### 1.1 Routes (per file, per viewer)

| # | Route | When | Cost |
|---|---|---|---|
| 1 | **Direct play** | The original plays in the client: the server's measured table says yes, and the client's `canPlayType` check of the stored codec string does not say no | none (presigned original, as today) |
| 2 | **Remux on the fly** (`hls_copy`: video `-c:v copy`, audio copied or AAC) | Video codec decodable by the client (H.264, also HEVC/VP9/AV1 when `MediaSource.isTypeSupported` says yes), but the container or audio is not (AVI/TS/FLV/3GP with H.264, MKV+AC-3, MOV+PCM/ALAC, MKV+FLAC/MP3 in Firefox) | about the AAC cost |
| 3 | **On-demand HLS transcode** (`hls_video`: H.264 High / AAC, height ≤ `playback.max_height`) | Video codec not decodable (MPEG-4 Part 2, WMV, MPEG-2, Theora, ProRes, HEVC without decoder) **or** route 2 not built yet | about 1.1 cores per viewer at 1080p to 720p |
| 4 | **Audio only** (`hls_audio`) | Audio originals no browser decodes (AIFF, WMA, ALAC, ADPCM, AC-3, MP2) — the full replacement. For video: only when `playback.video_transcode = off`, or when the engine has no video encoder | ~1.5 CPU-min per hour |

A non-first `audio_stream_index` (#1263) always leaves route 1, because a browser plays only the
default track.

**v0.8.0 must-have = routes 1, 3, 4.** Route 3 already makes every #1055 format play, picture and
sound, including the "picture, no sound" combinations. Route 2 is the CPU optimisation (lane PB-COPY,
follow-up). It needs a keyframe index so the up-front playlist matches the copied GOPs.

### 1.1.1 Route 2 as built (lane PB-X, `hls_copy`)

`ot-engine-playback` copies the picture (`-c:v copy`, `-tag:v hvc1` for HEVC) and encodes only the
audio, so a segment ends where the source has a keyframe instead of at `n·seg`:

- **Keyframe scan** (`keyframes.rs`, `argv::scan_args`), once per file and in the same sandboxed ffmpeg
  child: the video packets are remuxed to fragmented MP4 with `frag_keyframe`, and each fragment's `tfdt`
  is a keyframe time. Demux only, no decode. A segment starts at the first keyframe at least
  `playback.segment_s` after the previous boundary. This replaces the planned `ffprobe -show_packets`: the
  boundaries come out on the timeline the copy jobs write, so the splitter agrees with the plan by
  construction, and the child stays the one ffmpeg binary the runner starts. A source that cannot be copied
  (codec, a failed scan, keyframes more than `playback.copy_max_segment_s` apart) is **transcoded under the
  same session** (`hls_video`, its own cache key): the viewer sees no failure.
- **Timeline** (measured with ffmpeg 8.1.4 on MP4, Matroska, MPEG-TS and an MPEG-TS that starts at 10 s):
  demuxers disagree on where `-ss` lands (Matroska one keyframe early; a TS `-ss` is relative to the
  container start time) and on what ffmpeg rebases. Copy jobs therefore run with `-copyts`,
  `-seek_timestamp 1` (`-ss` is the source's own time), `-avoid_negative_ts disabled`, seek 10 ms before
  the keyframe, and the splitter drops fragments before the job's first segment and moves every fragment
  onto the plan's timeline (`tfdt - first keyframe + 1 s`, an in-place `tfdt` rewrite through mp4-atom, the
  box keeps its size). `tests/copy_invariant.rs` restarts a job at every segment of an irregular-GOP source
  in all four containers and checks start times, sync samples, init equality and a clean decode of the
  spliced stream; without `-seek_timestamp` the TS cases fail.
- **Backend:** `classify` returns `hls_copy` for H.264/HEVC/VP9/AV1 pictures that are not `direct`
  (container or sound is the problem), under both `playback.video_transcode` values: copying is not an
  encode. The profile stores `copy_mime` (`video/mp4; codecs="<picture>, mp4a.40.2"`); the session
  response carries it as `mime`, and a client whose `MediaSource.isTypeSupported(mime)` is false asks again
  with `client_codec` and gets `hls_video` (`hls_audio` with transcoding off).

### 1.2 Where the decision is made

- **Server, at preprocess:** `services/playback/decision.py` (moved from `services/playback_rendition.py`:
  `MediaProbe`, `parse_ffprobe`, `probe_media`, and the measured `_PLAYABLE_*` tables unchanged).
  `classify(probe, audio_stream_index, video_transcode) -> PlaybackRoute` (`direct | hls_video |
  hls_audio`) is pure. `codecs_mime(probe) -> str | None` builds an RFC 6381 type such as
  `video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"`. Preprocess stores the result as
  `media_file.playback_profile` (JSONB, new column):
  `{"v":1,"route":..., "mime":..., "family":..., "vcodec":..., "acodec":..., "width":..., "height":..., "fps":..., "duration":..., "audio_stream_index":...}`.
  Preprocess no longer queues an encode.
- **Client, at load:** `$lib/player/capabilities.ts`. When the route is `direct` and `mime` is set,
  `document.createElement('video').canPlayType(mime) === ''` means the client cannot play it. Linux
  Chromium HEVC is the measured case. The client then asks for an HLS session with
  `reason=client_codec`. A `<video>` `error` with `MEDIA_ERR_SRC_NOT_SUPPORTED` or
  `MEDIA_ERR_DECODE` on a direct source does the same, once per file view.
- `classify` is the only server-side rule set, and the client check can only demote a file from
  direct play. A NULL profile (a legacy row before the PB-M backfill) is treated as `direct`, which is
  today's behaviour for those rows. The client fallback covers it.

---

## 2. Who serves, auth, 404 concealment, ranges, CORS

**Decision: the backend proxies playlist, init and segment requests to the engine.** The engine
stays internal-only. The backend already owns authz, tenancy, 404 concealment, audit and revocation.
nginx needs no new location, the Vite dev proxy needs nothing, and Safari native HLS and cloud
bearer auth both work.

Rejected options:
- **The engine serves the browser directly.** That would duplicate the authz and revocation that the
  backend owns, and expose the engine port.
- **nginx `auth_request` / `X-Accel-Redirect`.** It does not exist on the dev stack (Vite), so it
  could not be tested where the tests run.

Routes (new `backend/app/api/endpoints/files/playback.py`, registered in `files/__init__.py`):

| Route | Handler does | Notes |
|---|---|---|
| `POST /api/files/{file_uuid}/playback-session` body `{"reason": "server_route"\|"client_codec"\|"media_error"\|"expired"}` | auth deps as `/stream-url` (`get_current_active_user`, `get_current_context`), `get_media_file_by_uuid` (tenant-gated, 404 concealment), `record_file_event(CONTENT_MEDIA_ACCESS, kind=KIND_PLAYBACK_SESSION)`, then `session_service.open_session(...)` | Returns `{url, playback, delivery:"hls", expires_in}` |
| `GET /api/files/{file_uuid}/hls/{token}/main.m3u8` | `async def`: verify token, then **one indexed SELECT** re-checks access (row exists, not deleted, not quarantined or taken down, owner/tenant still matches the token's user/org), then proxy | Waits up to `manifest_wait_s` while the engine prepares |
| `GET …/hls/{token}/init.mp4`, `GET …/hls/{token}/seg/{n}.m4s` | same, `n` bounded by `0 ≤ n < segment_count` from the token | `Range` passed through; engine answers 206 via `ServeFile` |

- **Token** (`services/playback/tokens.py`): `base64url(json payload) + "." + hmac_sha256(key, payload)[:32]`.
  The key is derived from `settings.JWT_SECRET_KEY` with the domain string
  `opentranscribe/playback/v1`, the pattern of `subtitles._bulk_job_signature`. The payload is
  `{f: file_uuid, u: user_id, o: org_id|null, s: session_uuid, m: route, a: audio_stream_index, h: max_height, e: exp, n: segment_count}`.
  TTL `MEDIA_URL_EXPIRE_SECONDS`, the same bearer exposure as today's presigned URLs, capped by
  `ctx.bypass.presign_ttl()` under a support grant. Compare with `hmac.compare_digest`.
- **Relative URIs:** the playlist says `init.mp4` and `seg/12.m4s`, so every request inherits the
  token path. No cookie, header or CORS preflight is needed. Under the cloud edition's cross-origin
  API, the existing `/api` CORS middleware covers these GETs; lane PB-B adds a test.
- **404 concealment:** every failure gives the same `404 {"detail":"Not found"}`: a bad or expired
  token, a file mismatch, a revoked file, a segment index out of range, or an engine 404. Only a
  real 401 on `playback-session` differs. Busy is a `503` with `Retry-After: 2` and the code
  `playback_busy`; hls.js retries it.
- **Engine restart transparency:** if the engine answers 404 for the session, the proxy re-registers
  it once from the token's parameters (a fresh presign of the original) and retries.
- Proxy: a shared `httpx.AsyncClient` (connect 2 s, read `segment_wait_s + 5`, pool limits from
  `playback.max_sessions × 4`), with `Authorization: Bearer <internal secret>` through
  `engine_client/http_auth.py`. The response is streamed (`StreamingResponse`) with `Content-Type`,
  `Content-Length`, `Content-Range`, `Accept-Ranges` and `Cache-Control: private, max-age=3600`
  (`no-store` on the playlist while preparing). Responses are never buffered whole.
- **Purge on revocation:** delete, account purge, takedown, quarantine and audio-track change call
  `engine_client.playback.purge(file_uuid)` through the Celery task `media.purge_playback_cache`
  (CPU queue, `max_retries=10`, backoff, idempotent, ERROR log on give-up). Request paths are already
  covered by the per-request DB check; the purge removes the bytes.

---

## 3. Engine: sessions, segments, seeking, throttling

New crate **`engine/crates/ot-engine-playback`** (library, `#![forbid(unsafe_code)]`). The server glue
is `engine/crates/ot-engine-server/src/http/playback.rs`. Both use the L1D-M child; neither forks
its own.

### 3.1 Engine HTTP (internal secret required; JSON; every route has a timeout)

| Method / path | Body / answer |
|---|---|
| `PUT /v1/playback/sessions/{sid}` | `{file_uuid, source_url, route: "hls_video"\|"hls_audio", audio_stream_index (null: the first track), max_height, video_encoder: "cpu"}` → `202 {state:"preparing"\|"ready", segment_count?}`. Idempotent per `sid`. Refused with `503 {"code":"playback_busy"}` at `max_sessions`. |
| `GET /v1/playback/sessions/{sid}/main.m3u8` | waits ≤ `manifest_wait_s` for `ready`, then the playlist; else `503 Retry-After: 2` |
| `GET /v1/playback/sessions/{sid}/init.mp4` | the rendition's init segment |
| `GET /v1/playback/sessions/{sid}/seg/{n}.m4s` | cached: `ServeFile`. Otherwise ensure a job (§3.3) and wait ≤ `segment_wait_s`. `503 Retry-After: 2` on timeout. |
| `DELETE /v1/playback/sessions/{sid}` | ends the job; the cache stays |
| `DELETE /v1/playback/files/{file_uuid}` | ends every session of the file, deletes `cache/<file_uuid>/`; `204` even when absent |
| `GET /v1/playback/status` | sessions, jobs, cache bytes (admin status panel later; metrics now) |

Session lifecycle: `preparing` (spool the source, then probe) → `ready` → `idle` (no request for
`session_idle_s`, job ended) → `gone` (`session_ttl_s` after the last request). The table is bounded:
`max_sessions` active jobs and `max_sessions × 8` registered sessions, with LRU eviction of idle
ones.

### 3.2 Source and probe

- The child has no network. The source is fetched by the parent with `ot_engine_audio::source`
  (presigned URL, `decode.allowed_hosts`, SSRF checks, bounded retries) into
  `cache/<file_uuid>/source` (mode 0600). Single-flight per file, capped by `playback.source_max_mib`.
  The whole source is spooled because every seek restarts ffmpeg with input `-ss`, which needs a
  seekable input. This is DR-4 design (b)'s spool, kept in the playback cache so that sessions share
  it. A future `ot-demux` custom-AVIO relay (DR-4 design (a)) would remove the copy.
- Probe: `ffprobe` through the same sandboxed child (read-only spool) gives duration, fps, and the
  video and audio streams. `segment_count = ceil(duration / segment_seconds)`; the last segment is
  `duration - (count-1)·seg` (Jellyfin `GetSegmentLengthsInternal`).

### 3.3 Jobs: one ffmpeg per active session, restarted on seek (Jellyfin model)

A request for segment `n` of session `s`:
1. `cache/<file>/<rkey>/seg-<n>.m4s` exists: serve it.
2. Otherwise **(re)start** `s`'s job at `n` when any of these holds (the Jellyfin rules, table-tested):
   `s` has no job; `n < job.next`; `n - job.next > restart_gap_segments` (default 4, = 24 s ÷ 6 s).
   Otherwise wait for the running job. Restarting ends the old child (close the channel, then
   SIGTERM) before spawning the new one.
3. Segments are written `seg-<n>.m4s.tmp` then `rename`d (atomic). A rename onto an existing file is
   skipped, because segments are deterministic for a rendition key (`rkey`, below), so jobs of
   different sessions on the same `rkey` share the cache safely.
4. Segment `n` is complete when the splitter sees the first fragment of bin `n+1`, or EOF.

`rkey = hex(sha256(file_uuid, route, audio_stream_index, max_height, encoder, PIPELINE_VERSION))[:16]`.
`PIPELINE_VERSION` is bumped whenever the argv changes.

### 3.4 Output: ffmpeg writes ONE fragmented-MP4 stream to the child's stdout; the parent cuts segments

Why not ffmpeg's hls muxer: it would need a writable directory inside the sandbox (Landlock write,
`RLIMIT_FSIZE`), and throttling would need stdin pause keys (a Jellyfin ffmpeg patch) or
SIGSTOP/SIGCONT, which the TERM-only supervisor does not offer. With a pipe:
- **Throttling is backpressure.** The parent reads stdout only while
  `job.next - last_requested(s) < ahead_segments` (default 10 = 60 s, above hls.js's default
  `maxBufferLength` of 30 s). When it stops reading, ffmpeg blocks on `write` and uses no CPU. This
  is Jellyfin's throttle with no keys or signals.
- The sandbox stays read-only (`readable_files = [source]`). The output goes to the socketpair the
  child already has.

**Splitter** (`ot-engine-playback/src/splitter.rs`, `mp4-atom` 0.17.1): read top-level boxes with
`Header::read_from`. `ftyp+moov` is the init: store it as `init.mp4` on the rendition's first run.
On a restart, compare its `stsd` entries with the stored init. A mismatch counts
`ot_engine_playback_init_mismatch_total` and fails the job. Each `moof` (+`mdat`) gives
`tfdt.baseMediaDecodeTime / mdhd.timescale` = its start `t`, and it is appended to bin
`floor(t / segment_seconds + ε)`. A bin is flushed when a fragment of a later bin arrives. Bounds: a
box larger than `max_box_mib` (64) or a bin larger than `max_segment_mib` (64) ends the job with
`protocol`.

**argv** (`ot-engine-playback/src/argv.rs`, pure, snapshot-tested), with `T = n·seg`:

```text
ffmpeg -nostdin -hide_banner -loglevel error -threads <threads_per_session>
  -ss <T> -i <source>
  # hls_video:
  -map 0:v:0 -map 0:a:<a>? -sn -dn -map_metadata -1 -map_chapters -1
  -c:v libx264 -preset veryfast -crf 23 -profile:v high -level:v 4.1 -pix_fmt yuv420p
  -vf "scale=-2:'min(<max_height>,ih)':flags=bicubic" -fps_mode cfr
  -force_key_frames "expr:gte(t,n_forced*<seg>)" -sc_threshold 0
  -c:a aac -aac_coder fast -b:a 128k -ac 2 -ar 48000
  -output_ts_offset <T>
  -f mp4 -movflags +frag_keyframe+empty_moov+default_base_moof+skip_sidx pipe:1
  # hls_audio: replace the video block with  -vn -map 0:a:<a>  and use
  #   -frag_duration 1000000 instead of frag_keyframe (1 s fragments, binned by tfdt: no drift)
```

- Input `-ss` seeks accurately when transcoding, so the first output frame is at exactly `T`. The
  encoder sees timestamps from 0, so `force_key_frames` puts keyframes at `T + k·seg`, which is
  segment-aligned because `T` is a multiple of `seg`. `-output_ts_offset` is added by the muxer, so
  `tfdt` equals the playlist position. This is simpler than Jellyfin's
  `-copyts -start_at_zero -avoid_negative_ts disabled`, and it is **verified by the invariant test in
  §9, not assumed**. If the test disproves it, the lane switches to Jellyfin's flags and says so in
  the commit.
- `-threads`, `nice` (`playback.nice`, default 10, set in the child before seccomp, via a `nice` field
  added to `SandboxPolicy`), `RLIMIT_CPU = max(120, (duration - T) × cpu_rt_factor)` (default 3.0)
  and `RLIMIT_AS = playback.address_space_mib` (default 3072; measured by the lane on the 1080p
  fixture) are the per-session CPU and memory bounds.

### 3.5 Playlist (`ot-engine-playback/src/playlist.rs`, `m3u8-rs` 6.0.1)

```text
#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:<seg>
#EXT-X-PLAYLIST-TYPE:VOD
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA-SEQUENCE:0
#EXT-X-MAP:URI="init.mp4"
#EXTINF:6.000,
seg/0.m4s
…
#EXTINF:<last>,
seg/<count-1>.m4s
#EXT-X-ENDLIST
```

If `m3u8-rs` cannot write `EXT-X-INDEPENDENT-SEGMENTS`, the lane appends that one tag itself, with a
test, rather than hand-writing the whole playlist.

### 3.6 Concurrency and fairness

- `playback.max_sessions` (default 2) caps concurrent jobs, across all users. A refusal is
  `playback_busy`, and the player says so.
- Transcription is never starved. Playback children run at `nice` 10 against decode children at 0.
  The CPU path holds no VRAM lease at all. NVENC (§5) is follow-up and must pass
  `governor.pressure(bytes) == Pressure::None`. Load test L-1 (§9) is the gate.

---

## 4. Cache

- Location: a new named volume **`playback_cache`**, mounted read-write on `ot-engine` at
  `/scratch/playback` (`docker-compose.yml`). The rootfs stays read-only. Fresh stacks get their own
  volume automatically (project-scoped).
- Layout: `/scratch/playback/<file_uuid>/source`, `/scratch/playback/<file_uuid>/<rkey>/{init.mp4,seg-<n>.m4s}`.
- Bounds (engine TOML `[playback]`): `cache_max_gib = 20`, `cache_min_free_gib = 5` (statvfs),
  `cache_idle_ttl_s = 3600` per file directory. A sweeper runs every 60 s and evicts LRU file
  directories (last access tracked in memory) that have no active session until the cache is under
  90 % of the cap. A source larger than the cap is refused with `playback_too_large`, and the player
  offers the download.
- **The cache does not survive a restart.** It is wiped at engine start. That is simpler and
  privacy-safe: no bytes of a file deleted while the engine was down survive. The cost is a
  re-spool after a restart.
- Purge: `DELETE /v1/playback/files/{uuid}` (§2). Delete, account purge, takedown, quarantine and
  audio-track change queue `media.purge_playback_cache`. The erasure receipt does not need a new
  location, because the cache is ephemeral, bounded by TTL, and purged on erasure; PB-B documents
  this in `services/erasure_receipt/CLAUDE.md`.

---

## 5. Encoders

- **v0.8.0 must-have: CPU only.** libx264 `veryfast` CRF 23 and AAC, both in the pinned build. This
  works unchanged on CPU-only and lite hosts, since the engine runs there too. If the engine is
  unreachable, `/stream-url` returns the original with `playback:"unavailable"`, and the player says
  so and offers the download.
- **NVENC (lane PB-NV, follow-up unless the owner says today):**
  1. `backend/docker/ffmpeg.sh`:
     - Fetch nv-codec-headers `n12.2.72.0` with the sha256 above; `make install PREFIX=/usr/local`
       in the build stage only. The headers are MIT, the codec library is dlopened at run time, and
       there is no `--enable-nonfree`, so the build stays GPL-3.0.
     - Add `--enable-ffnvcodec --enable-nvenc`.
     - **No** `--enable-cuda-llvm`/`scale_cuda` and **no** nvdec in v0.8.0. #1055 measured decode
       and scale on the CPU at a 2× saving; a full GPU pipeline is a measured follow-up.
     - `REQUIRED_ENCODERS` keeps the CPU set. A new `BUILT_OPTIONAL_ENCODERS=(h264_nvenc)` is
       checked by `verify` for presence in the build. It is never required at run time, because hosts
       without a driver fall back to CPU.
     - Update `tests/unit/test_ffmpeg_required_encoders.py`.
  2. `docker-compose.engine-gpu.yml`: `NVIDIA_DRIVER_CAPABILITIES=compute,utility,video` (the
     variable replaces the defaults, per NVIDIA's docs).
  3. Sandbox profile `GpuEncode`:
     - Landlock read-write on `/dev/nvidiactl`, `/dev/nvidia-uvm`, `/dev/nvidia<N>`, and read on the
       driver library directory.
     - seccomp adds `ioctl` and the `mmap` flags the driver needs, from a table with one reason per
       syscall, as `sandbox.rs` already does.
  4. Governor: lease `nvenc-playback`, `register_external(declared = playback.nvenc_session_mib`
     (default 256, measured)). Only when `pressure(bytes) == None` and fewer than
     `nvenc_max_sessions` (default 2) are open; consumer GeForce drivers cap concurrent NVENC
     sessions, per NVIDIA's Video Encode and Decode support matrix, which the lane re-checks. The
     lease is held for the session and released when the job ends. A refusal falls back to x264
     silently.
  5. NVENC argv: `-c:v h264_nvenc -preset p4 -tune ll -rc vbr -cq 26 -g <seg·fps> -keyint_min <seg·fps> -strict_gop 1 -no-scenecut 1 -forced-idr 1` (Jellyfin sets GOP, not `force_key_frames`, for NVENC). The encoder goes into `rkey`.

- **GPU first, CPU per session (PB-X2, PB-X3).** `ot-engine-playback/src/pipeline.rs` chooses the
  pipeline once per session (module docs hold the table). Two refusals happen before the job starts:
  a codec or pixel format NVDEC lacks, and a picture outside NVDEC's size range for its codec
  (`Fallback::NvdecLimits`; NVIDIA's NVDEC Video Decoder API Programming Guide, "NVDEC Capabilities":
  H.264 48x16 to 4096x4096, HEVC 144x144 to 8192x8192, VP9 and AV1 128x128 to 8192x8192; the probe now
  reports the size, and an unknown size is not trusted to NVDEC). A job that fails after it started (an
  NVDEC refusal the table missed, an NVENC session that dies) re-runs on the CPU pipeline:
  `Playback::produce` and `render_status` call `fall_back`, which counts `Fallback::GpuJobFailed`,
  deletes the failed rendition's directory (a pipeline is part of the cache key, so GPU output is never
  served as CPU output), and marks the file so its next sessions go straight to the CPU. A child that
  exits non-zero now ends its stdout with an I/O error (`ot-engine-playback/src/child.rs`), which is
  what makes a child that dies at start visible at all. Known edge: a viewer who already holds the GPU
  rendition's init segment gets CPU segments under a new init; the player's media-error path
  (`reason=media_error`) opens a fresh session, which starts on the CPU.

---

## 6. Settings (DB-backed `SystemSettings`, admin UI)

| Key | Values | Default | Lane |
|---|---|---|---|
| `playback.video_transcode` | `auto` (route 3 when needed) / `off` (undecodable video plays audio only, route 4) | `auto` | PB-B + PB-F (must) |
| `playback.max_height` | `480` / `720` / `1080` | `720` | PB-B + PB-F (must) |
| `playback.storage_mode` | `on_demand` / `pre_render` | `on_demand` | PB-PRE (follow-up) |
| `playback.video_encoder` | `auto` (NVENC when free) / `cpu` | `auto` | PB-NV (follow-up) |

The backend side is `services/playback/settings.py`, on the `scheduled_job_settings` pattern, with
coded defaults in `core/constants.py`, plus the existing admin settings endpoint. The UI is
`frontend/src/components/settings/PlaybackSettings.svelte`, registered where
`AudioExtractionSettings` is. Resource bounds (cache size, sessions, threads) are deployment
facts, so they live in the engine TOML, not the DB.

**`pre_render` (PB-PRE, follow-up).** It runs the same session pipeline unthrottled from segment 0
at `Backfill` priority: `POST /v1/playback/renders` → engine cache. The Celery task
`media.pre_render_playback` (CPU queue, low priority) uploads `init.mp4`, `seg/*.m4s` and `main.m3u8`
to `<storage_path>.hls/`, and sets `playback_path = <storage_path>.hls/main.m3u8`. The §2 proxy
serves those objects from storage instead of the engine. There is one format, one argv and one player
path, with no second encoder. File cleanup deletes the prefix. No per-object revocation tags are
needed, because segments are never presigned to the browser.

As built (PB-PRE): `playback.storage_mode` is in `services/playback/settings.py` with its coded default
in `core/constants.py`; `media.pre_render_playback` (CPU queue, `CPUPriority.MAINTENANCE`) does one step
of `pre_render_service.advance` per run and retries itself every 15 s while the engine renders (at most
960 times), because asking `GET /v1/playback/renders/{sid}` is what drives the engine's job. The finished
render is read back through the session routes and stored under `<storage_path>.hls/`, playlist last,
and `playback_path` is set only then. `POST /api/admin/playback/pre-render` queues
`media.backfill_pre_render_playback` (id-cursor pages, idempotent); a new file is queued when its
profile is stored. Every deleter of `playback_path` goes through
`pre_render_storage.delete_playback_artifact`, which removes the whole prefix. Serving the stored
objects from the proxy instead of the engine is not built yet (the engine cache still serves).

---

## 7. Migration and deletions (no duplicate paths)

- Alembic (PB-B): `backend/alembic/versions/v<next>_add_media_playback_profile.py` adds
  `media_file.playback_profile JSONB NULL`. Take the next free `vNNN` at merge time (head today:
  `v479_add_voiceprint_upgrade.py`). Follow `backend/alembic/CLAUDE.md`. `playback_path` stays; it is
  NULL under `on_demand` and used by `pre_render` later.
- Legacy `.playback.m4a` (PB-M): the Celery task `media.retire_legacy_playback_renditions` is
  dispatched from `app/startup/maintenance.py`, like the thumbnail migrations. For each row it
  probes and stores `playback_profile`, deletes the object (`minio_service.delete_file`) and NULLs
  `playback_path`. It pages by id cursor (`WHERE playback_path LIKE '%.playback.m4a' AND id > :c
  ORDER BY id LIMIT 100`, served by the partial index `uq_media_file_playback_path`), is idempotent,
  and exits when no rows remain. `media.backfill_playback_profiles` does the same for rows with NULL
  `playback_profile` (low priority).
- **Deleted in PB-B** (grep every symbol first: celery string names, `__all__`, tests, allowlist,
  docs):
  - `backend/app/tasks/playback_rendition.py`.
  - From `backend/app/services/playback_rendition.py`: `RENDITION_*`, `rendition_object_name`,
    `build_encode_command`, `encode_audio_rendition`, `resolve_playback`, `PlaybackNeed` and the
    module itself. Survivors move to `services/playback/decision.py`.
  - The `media.create_playback_rendition` entries in `core/celery.py`, `core/celery_routing.py` and
    `core/task_replay.py`.
  - `_dispatch_playback_rendition_if_needed` in `tasks/transcription/preprocess.py`, which becomes
    `_store_playback_profile`.
  - Rendition text in `tasks/README.md`, `services/CLAUDE.md` and `models/media.py`'s comment.
  - `backend/tests/api/test_playback_rendition.py` is rewritten as `test_playback_decision.py` (the
    measured matrix kept) plus `test_playback_session_api.py`, together with their
    `audit-allowlist.txt` lines.
- `audio_track.py` keeps its playback_path reset (pre_render) and also queues the purge.

---

## 8. Frontend

- `frontend/package.json`: `"hls.js": "1.7.4"` (exact, like `@videojs/html`). Only PB-F installs, once
  (the lockfile exception), and runs `knip`.
- `$lib/player/hlsSource.ts`, the only importer of hls.js. Its attach function is
  `attachHls(media, url, {startPosition, onFatal}) → {destroy()}`:
  - It loads hls.js lazily with `await import('hls.js')`, a separate chunk, so the bundle cost is
    paid only by HLS views. `npm run build` shows the chunk.
  - When `Hls.isSupported()`, it creates `new Hls({maxBufferLength: 30, backBufferLength: 60, startPosition})`
    and calls `loadSource` then `attachMedia`.
  - Otherwise, when `media.canPlayType('application/vnd.apple.mpegurl')`, it sets `media.src = url`.
  - Otherwise it reports a fatal error.
  - Fatal `MEDIA_ERROR`: `recoverMediaError()` once.
  - Fatal `NETWORK_ERROR` (a 404 from an expired or revoked token, or exhausted retries): `onFatal`,
    which re-opens the session once with `reason:"expired"` at `currentTime`.
- `$lib/player/capabilities.ts`: `cannotPlay(mime)` (§1.2).
- `$lib/api/mediaUrl.ts`:
  - `PlaybackMode` becomes `'original'|'transcoded'|'converted'|'audio_only'|'unavailable'`.
  - New `delivery: 'progressive'|'hls'` and `mime`.
  - New `openPlaybackSession(fileId, reason)`. The URL cache keeps HLS URLs until `expires_in`.
  - The existing `createUrlRefresher` refreshes HLS by re-opening the session.
- `components/VideoPlayer.svelte` and `components/fileDetail/FilePlayer.svelte`:
  - The `<source>` element stays for progressive. For `hls`, no `<source>`; `attachHls` runs on
    the bound element, and `hotSwapVideoSource` handles the HLS case through re-attach at
    `currentTime`.
  - `playsAsAudio` covers `converted` and `audio_only`.
  - New states: `preparing` (from attach to the first `canplay`: spinner plus
    `videoPlayer.preparingPlayback`), `busy` (`playback_busy` after hls.js retries:
    `videoPlayer.playbackBusy` and a retry button), `unavailable` (`videoPlayer.playbackUnavailable`,
    with the download link) and a `transcoded` notice (`videoPlayer.transcodedNotice`).
    `audioOnlyPreview` stays for route 4 of a video.
  - Light and dark parity.
- The search mini-player (`lib/mediaSearch/previewMedia.ts`) uses `attachHls` too, if it fits in
  PB-F; otherwise it is follow-up.
- i18n: 4 player keys plus about 6 settings keys (`settings.playback.*`), in **all 12 locales**
  (`npm run check:i18n`). `ar` is RTL-checked.
- Frontend types for the new API come from the generated OpenAPI (`lib/api/generated/openapi.d.ts`,
  regenerated by PB-B's contract step).

---

## 9. Tests (red first; lanes run light tests only, waves run the rest)

**Fixture matrix:** `backend/tests/api/test_playback_rendition.py::FIXTURES` (the #1044/#1054
matrix), moved to `backend/tests/fixtures/playback_matrix.py` and extended with the #1055 rows:

- MKV+AC-3, MKV+FLAC, MKV+MP3, MOV+PCM, MOV+ALAC.
- ProRes MOV (`prores_ks`).
- Theora OGV, if the pinned build has a Theora encoder; check `tests/fixtures/ffmpeg_encoders.py`.
  If it does not, use a small committed fixture, as WebM does.
- HEVC MP4: a committed fixture, because there is no libx265.

Each row records its expected route.

| Layer | Test (lane) | Red-first proof |
|---|---|---|
| decision | `test_playback_decision.py`: every matrix row gets the expected route from **real ffprobe output**; codec mime strings; `audio_stream_index>0` (PB-B) | rows for "picture, no sound" expect `hls_video` (fails on today's `NONE`) |
| tokens | tamper, expiry, cross-file, cross-user, support-grant TTL cap (PB-B) | verify before implementation |
| API | `test_playback_session_api.py` (PB-B):<br>• session open audits<br>• **404 identical** for nonexistent, no access, deleted, quarantined and bad token<br>• out-of-range segment → 404<br>• proxy streams `Range` → 206<br>• engine 404 → one re-register<br>• busy → 503 + `Retry-After`<br>The engine is faked at the HTTP boundary with `httpx.MockTransport` (httpx docs). | written against the route before it exists |
| purge | delete / account purge / takedown / quarantine / audio-track change queue `media.purge_playback_cache` (PB-B) | |
| migration | PB-M: legacy row → object deleted, column NULLed, profile set; idempotent second run; cursor paging over 250 rows | |
| engine unit | `ot-engine-playback` (PB-E):<br>• playlist math (last partial segment, `TARGETDURATION` rounding, RFC 8216 tags)<br>• argv snapshot per route<br>• Jellyfin restart rules, table-driven<br>• splitter on recorded fMP4 bytes (bins, size bounds, protocol errors)<br>• throttle: with the existing `fake_child` test bin, no read beyond `ahead_segments`<br>• idle kill<br>• cache LRU, cap, TTL, start-up wipe, purge<br>• `busy` at `max_sessions`<br>• routes refuse without the secret | each before its impl |
| engine invariant (real pinned ffmpeg, light: tiny fixtures) | for the H.264 1080p-like, MPEG-4 AVI and audio-only fixtures, run from 0, then restart at segment 5:<br>• `tfdt` of segment `n` = `n·seg` ± 1 frame<br>• every segment's first video sample is a sync sample<br>• restart init `stsd` == first init<br>• `init + segs` concat decodes with ffprobe and no errors<br>• A/V start skew < 50 ms<br>(PB-E) | **this is where §3.4's `-output_ts_offset` claim is proven or replaced** |
| sandbox | the playback child cannot open a socket, cannot write the filesystem, cannot read outside its source (extend `tests/bin/sandbox_probe.rs`) (PB-E) | |
| frontend | vitest (PB-F):<br>• `hlsSource` with `vi.mock('hls.js')`: native fallback, `recoverMediaError` once, `onFatal` re-open once<br>• `capabilities`<br>• player state transitions and i18n parity<br>• settings card | |
| **e2e (pending wave run)** | `backend/tests/e2e/test_media_playback.py` extended (PB-T):<br>• for **every** matrix row, in Playwright **Chromium and Firefox**: open the file page, wait for `playing`<br>• **picture**: `videoWidth>0` and a canvas sample of the current frame not all-black<br>• **sound**: Chromium `webkitAudioDecodedByteCount>0`, Firefox `mozHasAudio`<br>• seek to 70 %: playing within 10 s, `currentTime` within one segment<br>• HEVC row: Chromium routes to HLS by the client check<br>• expired token: playback continues after re-open | |
| **load L-1 (wave)** | `scripts/playback-load-test.py` (PB-T): `--sessions N` viewers pull segments at 1× pace (with seeks) while one baseline-3 transcription runs on GPU 1. It records the transcription wall time vs. alone, segment wait p50/p95, CPU, and refusals at N > `max_sessions`. Gate: the transcription slows ≤ 10 %, p95 wait ≤ 6 s at N = `max_sessions` | |

Wave run (coordinator, once, on the merged tree):
- `./opentr.sh rebuild-backend` plus an engine image build, then `./opentr.sh start dev`.
- `scripts/run-integration-tests.sh`.
- `cargo test --workspace --locked`.
- e2e playback matrix on both browsers.
- L-1.
- `scripts/safe-precommit.sh run --all-files`, and again with `--hook-stage pre-push`.

---

## 10. Lanes

Common rules for every lane:
- Own worktree under `.claude/worktrees/<lane>`, branch `v080/<lane>`, cut from the integration
  branch.
- Shared deps (`backend/venv` symlink, `scripts/link-shared-node-modules.sh`, sccache with a
  per-lane `CARGO_TARGET_DIR` that is cleaned on merge).
- Hooks on touched files only.
- Light tests only, no stack/e2e/GPU.
- One commit per concern, conventional single scope.
- Never push or merge.
- Read the official docs in §0 for every package touched, and cite the pages in commits.

| Lane | Scope (owned files) | Depends on | Model / effort | v0.8.0 |
|---|---|---|---|---|
| **PB-E** engine playback | `engine/crates/ot-engine-playback/**` (new); `ot-engine-server/src/http/playback.rs` + router registration; `[playback]` in `engine/config/defaults.toml`, `ot-engine-config/src/{schema,validate}.rs`; `SandboxPolicy.nice` in `ot-engine-audio/src/sandbox.rs`; `docker-compose.yml` `playback_cache` volume on `ot-engine`; workspace `Cargo.toml` (`m3u8-rs`, `mp4-atom`, exact pins, `cargo deny`) | **L1D-M merged** for the CLI child and the config files: start the crate now against `child::spawn`/`SandboxPolicy` as merged, and rebase the config/sandbox commits onto L1D-M | opus / high (critical path) | **must** |
| **PB-B** backend | `services/playback/{decision,tokens,session_service,settings,queries}.py`, `engine_client/playback.py`, `api/endpoints/files/playback.py`, `single_file.py` stream-url, preprocess profile store, alembic revision, purge task + call sites (`file_cleanup_service`, `account_purge`, `takedown_service`, `media_revocation`, `audio_track`), the §7 deletions, OpenAPI regen, `core/constants.py` defaults, nested CLAUDE.md updates | engine HTTP contract §3.1 (fixed here; no code dependency) | sonnet / high | **must** |
| **PB-F** frontend | `package.json`/lock (hls.js), `$lib/player/{hlsSource,capabilities}.ts`, `$lib/api/mediaUrl.ts`, `VideoPlayer.svelte`, `fileDetail/FilePlayer.svelte`, `settings/PlaybackSettings.svelte` + registration, 12 locale files | PB-B's response shapes §2/§8 (fixed here) | sonnet / high | **must** |
| **PB-M** migration | `tasks/playback_migration.py` (both tasks), celery registration/routing, `startup/maintenance.py` dispatch | PB-B commit 1 (`services/playback/decision.py`, `queries.py`) | sonnet / medium | **must** |
| **PB-T** tests | `tests/fixtures/playback_matrix.py` (+ committed HEVC/Theora fixtures if needed), `tests/e2e/test_media_playback.py`, `scripts/playback-load-test.py` (header, `--help`) | none to write; it runs in the wave | sonnet / medium | **must** (e2e + L-1 pending wave run) |
| PB-NV NVENC | §5 items 1–5 | PB-E merged | sonnet / high + opus review | follow-up (owner may pull in) |
| PB-COPY remux | route 2: demux-only keyframe scan (`ffprobe -show_packets`, cached), keyframe-derived bins, `-c:v copy` argv, client `isTypeSupported` check | PB-E merged | sonnet / high | follow-up |
| PB-PRE pre-render | §6 `pre_render`, storage-mode setting, admin backfill action | PB-E + PB-B merged | sonnet / medium | follow-up |

Order today:
1. PB-E, PB-B, PB-F and PB-T start at once. PB-M starts after PB-B's first commit.
2. L1D-M merges, and PB-E rebases.
3. The coordinator merges PB-B, PB-F, PB-M and PB-T as they finish (`--no-ff`), then PB-E.
4. One wave (§9).
5. Reds go back to one lane.

If PB-E is not green by about 16:00, the minimum fallback is still a shippable tree: PB-B can keep
a feature flag, `engine_playback_available()` from Capacity features (`playback.v1`), so
`/stream-url` answers `unavailable` instead of a broken HLS URL. Do not merge PB-B's deletions
without PB-E: the old audio-only path is removed only when the new one is merged.

Commit messages:
- PB-E: `feat(engine): serve on-demand HLS playback from the sandboxed decoder`.
- PB-B: `feat(backend): stream undecodable media through engine HLS sessions`, then
  `refactor(backend): remove stored audio-only playback renditions`.
- PB-F: `feat(frontend): play HLS playback sessions with hls.js`.
- PB-M: `feat(backend): retire legacy playback renditions`.
- PB-T: `test(e2e): play every upload format with picture and sound`.

After the wave, the coordinator re-milestones #1055 to v0.8.0, comments with a link to this plan and
closes it when the wave is green.

---

## 11. Open decisions for the owner

1. NVENC (PB-NV) today, or a follow-up? Recommended: follow-up. x264 works on every host.
2. A cache cap of 20 GiB on the new `playback_cache` volume, wiped at every engine restart: OK?
3. Delete legacy `.playback.m4a` objects automatically on upgrade? Recommended: yes.
4. At most 2 concurrent transcode sessions by default (about 1 core each at 720p)?
5. `pre_render` (PB-PRE) after v0.8.0, or must it ship today?
