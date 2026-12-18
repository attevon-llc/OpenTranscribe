# Small media + transcript fixtures

Tiny, committed, deterministic fixtures so suites that need "a real media file" or "a completed
transcript" stop skipping — and so they run in **GitHub Actions**, where there is no GPU and real
ASR is not an option. Everything here is derived from a local source video; the sources themselves
are **deliberately not committed** (93 MB total, see below).

| File | Size | What it is |
|---|---|---|
| `sample_short.wav` | 313 KB | 10.0 s, mono, 16 kHz, 16-bit PCM. The exact format the ASR path expects after the engine's audio ingest (`engine/crates/ot-engine-audio`), so it can be fed straight to a transcriber or an upload endpoint. |
| `sample_short.mp4` | 46 KB | 5.0 s, 320×180, 15 fps, H.264 CRF 32 + 32 kbps mono AAC, `+faststart`. For upload / streaming / thumbnail / metadata-extraction tests that need a *video* container. |
| `fox_speech.wav` | 93 KB | 3.0 s, mono, 16 kHz, 16-bit PCM of a synthetic voice saying "the quick brown fox jumps over the lazy dog". `backend/scripts/e2e_watch_sources.py` imports it through a watch folder and asserts those words come back from real ASR. |
| `vp9_opus.webm` | 59 KB | `sample_short.mp4` re-encoded: 5 s, 320×180, 15 fps VP9 (profile 0, yuv420p) + 48 kHz mono Opus, with the clip's own speech (a tone would end "No speech detected" and take down every case of the shared upload fixture). The WebM case of the playback and content-type matrices remuxes it with `-c copy`: the shipped ffmpeg has no VP8/VP9/AV1 encoder (`backend/docker/ffmpeg.sh` links only what the app uses), so it cannot be generated at test time. See `tests/fixtures/ffmpeg_encoders.py`. |
| `tone.ogg` | 4 KB | 0.5 s, 16 kHz stereo Ogg Vorbis of a 440 Hz sine. The Ogg row of the content-type matrix remuxes it with `-c copy`: the pinned ffmpeg has no Vorbis encoder, native or libvorbis. |
| `tone.opus` | 1 KB | 0.5 s, 48 kHz mono Ogg Opus of the same sine. The Opus row of the matrix remuxes it; the pinned ffmpeg has no Opus encoder either. |
| `hevc_aac.mp4` | 50 KB | `sample_short.mp4` re-encoded to HEVC (libx265, 320x180, 5 s) + AAC. The HEVC row of the playback matrix: the pinned ffmpeg has no libx265, so it is committed. |
| `theora_vorbis.ogv` | 100 KB | The same clip as Theora + Vorbis (no libtheora in the pinned build). The Theora row of the playback matrix. |
| `sample_transcript.json` | 11 KB | A completed 2-speaker transcript, 7 segments, word-level timings, all inside the 10 s of the WAV. Shape derived from the code — see below. |

Total: ~520 KB.

## Used by

Verified by `rg -l "sample_short|sample_transcript" backend scripts`: among others
`backend/tests/integration/test_lite_mode_mocked_providers.py`,
`backend/tests/api/test_dedup_sharing_tenancy.py`,
`scripts/release-tests/test-lite-mode.sh`, `scripts/test/gpu-scale-smoke.sh` and `scripts/test/mock-asr-server.py`
(the mock cloud ASR reshapes `sample_transcript.json`).

## Source material (NOT committed)

Both media fixtures are cut from the same clip:

- **`test_videos/test_ai_video.mp4`** — 24 s, 1280×720 H.264, 48 kHz stereo AAC, 22 MB.

`test_videos/` is a local scratch directory holding three source videos (22–47 MB each, 93 MB
total). It is **not** in the repository and must not be added — that is the whole point of these
derived fixtures. Regenerate from the same source if a fixture ever needs to change.

## Exact ffmpeg commands used

Run from the repository root, with `test_videos/test_ai_video.mp4` present:

```bash
# sample_short.wav — 10 s from t=5s, mono / 16 kHz / s16le, metadata stripped
ffmpeg -hide_banner -v error -y -ss 5 -t 10 -i "test_videos/test_ai_video.mp4" \
  -vn -ac 1 -ar 16000 -c:a pcm_s16le -map_metadata -1 \
  backend/tests/fixtures/media/sample_short.wav

# sample_short.mp4 — 5 s from t=5s, heavily compressed, metadata stripped
ffmpeg -hide_banner -v error -y -ss 5 -t 5 -i "test_videos/test_ai_video.mp4" \
  -vf "scale=320:180,fps=15" -c:v libx264 -preset veryslow -crf 32 -pix_fmt yuv420p \
  -c:a aac -b:a 32k -ac 1 -ar 16000 -movflags +faststart -map_metadata -1 \
  backend/tests/fixtures/media/sample_short.mp4
```

`fox_speech.wav` comes from FFmpeg's `flite` source (needs an FFmpeg built with libflite, which
the backend images deliberately are not), bit-exact so a rerun reproduces the same bytes
(sha256 `3011aae524b5bcc881845ba7f36798c3f36de3ff4f6a9c66b891531dbfd86eae`, FFmpeg 6.1.1):

```bash
ffmpeg -hide_banner -v error -y \
  -f lavfi -i "flite=text=the quick brown fox jumps over the lazy dog:voice=slt" \
  -t 5 -ar 16000 -ac 1 -c:a pcm_s16le -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/fox_speech.wav
```

`vp9_opus.webm` needs libvpx and libopus, which a distro FFmpeg has and the backend images do
not. Bit-exact (sha256 `9ab9b9c389c8a0fd71e04bc5cafdc39db39ffffdd6690d678fca98f402929125`,
FFmpeg 6.1.1), from `sample_short.mp4`:

```bash
ffmpeg -hide_banner -v error -y -i backend/tests/fixtures/media/sample_short.mp4 \
  -c:v libvpx-vp9 -pix_fmt yuv420p -deadline good -cpu-used 4 -b:v 50k \
  -c:a libopus -b:a 24k -ar 48000 -ac 1 \
  -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/vp9_opus.webm
```

`tone.ogg` and `tone.opus` need libvorbis and libopus. Bit-exact (sha256 `d08c2f7f06f1e344734b746dfc655b12a01b5c9ab78d1be9cf53e5565f6b6215`
and `d6fbbedfcc0f743b25b4a2da3409d91a6e7c3ffe8381bb4f6773787699b80745`, FFmpeg 6.1.1):

```bash
ffmpeg -hide_banner -v error -y -f lavfi -i "sine=frequency=440:duration=0.5:sample_rate=16000" \
  -ac 2 -c:a libvorbis -q:a 0 -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/tone.ogg
ffmpeg -hide_banner -v error -y -f lavfi -i "sine=frequency=440:duration=0.5:sample_rate=16000" \
  -ac 1 -ar 48000 -c:a libopus -b:a 16k -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/tone.opus
```

`hevc_aac.mp4` and `theora_vorbis.ogv` need libx265, libtheora and libvorbis, which a distro FFmpeg has
and the pinned build does not. Bit-exact, from `sample_short.mp4` (sha256 `cfc20ff5d6ec7bd79ee6b5f91d089ea2d382555352a923223cdabbee78aa75dd`
and `f91d7af1bd3f8b959c22a90c609497a6c777d710d58f9b0f8595706a0a3a55d0`, FFmpeg 6.1.1, reproduced twice):

```bash
ffmpeg -hide_banner -v error -y -i backend/tests/fixtures/media/sample_short.mp4 \
  -c:v libx265 -preset medium -crf 32 -tag:v hvc1 -x265-params log-level=error:frame-threads=1:pools=1 \
  -pix_fmt yuv420p -c:a aac -b:a 32k -movflags +faststart -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/hevc_aac.mp4
ffmpeg -hide_banner -v error -y -i backend/tests/fixtures/media/sample_short.mp4 \
  -c:v libtheora -q:v 4 -c:a libvorbis -q:a 2 -map_metadata -1 -fflags +bitexact -flags +bitexact \
  backend/tests/fixtures/media/theora_vorbis.ogv
```

`-map_metadata -1` drops the source container tags, so no title/author/device strings from the
original video leak into a committed fixture (and metadata-extraction tests see a clean slate).
The `t=5s` offset was chosen after checking `volumedetect` across the clip — every 5 s window has
real audio, so there is no leading silence.

## `sample_transcript.json` — where each shape comes from

Nothing here was invented; every key exists in the pipeline or the ORM.

- **`segments[]`** is the *processed-segment* dict — the contract between
  `app/tasks/transcription/speaker_processor.py:process_segments_with_speakers` (producer) and
  `app/tasks/transcription/storage.py:save_transcript_segments` (consumer). Hence `start` / `end`
  (not the `start_time` / `end_time` column names), plus `text`, `speaker`, `speaker_id`, `words`,
  `confidence`, `is_overlap`, and on the overlap pair `overlap_group_id` / `overlap_confidence`
  (set by `mark_overlapping_segments`). A test can pass this list to `save_transcript_segments`
  directly, or map it onto `app/models/media.py:TranscriptSegment` columns itself.
- **`words[]`** uses `{"word", "start", "end", "score"}` — the normalisation
  `save_transcript_segments` in `storage.py` applies (`score` falls back to faster-whisper's `probability`). Word text keeps
  the leading space faster-whisper emits, and `"".join(w["word"] for w in words).strip() == text`
  holds for every segment, matching the frozen real inference in
  `../boundary/karpathy_10m.rawinfer.json`.
- **`speakers[]`** mirrors the `Speaker` rows `speaker_processor.create_or_get_speaker` inserts
  (the `Speaker` model in `app/models/speaker.py`): `name` is the raw diarization label, plus `display_name`,
  `suggested_name`, `suggestion_source`, `verified`, `confidence`. The two speakers are
  deliberately different: `SPEAKER_00` is verified with a `display_name`, `SPEAKER_01` is
  unverified with only an AI suggestion — so speaker-status and label-resolution paths both have
  a case.
- **`media_file`** holds the columns `storage.py:update_media_file_transcription_status` writes on
  completion (`status="completed"`, `duration`, `language`, `whisper_model`, `diarization_model`,
  `embedding_mode`, `asr_provider`, `asr_model`, `diarization_disabled`) plus the upload-time
  technical metadata for the WAV. `duration` is the speech extent (`max(end)`), which is what
  the app stores only when no container duration could be probed; since issue #969 a probed
  duration (10.0 s here) is kept.

### Two things it deliberately does **not** contain

- **`speaker_id` is `null` on every segment.** It is an integer FK assigned at insert time; a
  fixture cannot know it. Insert the `speakers` first, then map `segment["speaker"]` (equal to
  `Speaker.name`) to the new row ids — exactly the `dict[label] -> id` that
  `create_speaker_mapping` returns.
- **No display fields.** `formatted_timestamp`, `display_timestamp`, `speaker_label`,
  `resolved_speaker_name`, `computed_status`/`status_text`/`status_color` are computed at read
  time by `app/services/files/formatting_service.py` and `SpeakerStatusService` and are never stored,
  so freezing them here would only create drift.

### The transcript text is synthetic

The dialogue is hand-authored, **not** an ASR transcription of `sample_short.wav`. The clip is
single-voice narration, and the fixture needs ≥2 speakers for speaker tests, so the two could not
be made to agree. Use `sample_transcript.json` for anything shape- or speaker-driven, and
`sample_short.wav` for anything that actually runs audio through a decoder; only assert on their
correspondence if you first regenerate the transcript from a real run.

## Tracking in git

These files are tracked. The root `.gitignore` rule for runtime media is anchored (`/media/`) so it
no longer swallows this directory; confirm with
`git check-ignore -v backend/tests/fixtures/media/sample_short.wav` (no output means not ignored).
