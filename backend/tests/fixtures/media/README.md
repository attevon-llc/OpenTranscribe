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

## How they were made

The exact ffmpeg commands and the provenance of each `sample_transcript.json` shape are in the
[testing guide](../../../../docs-site/docs/developer-guide/testing.md#available-fixtures)
("How the media fixtures were made" and "How the transcript fixture shapes were chosen").
`-map_metadata -1` keeps source container tags out of every committed fixture.

## Tracking in git

These files are tracked. The root `.gitignore` rule for runtime media is anchored (`/media/`) so it
no longer swallows this directory; confirm with
`git check-ignore -v backend/tests/fixtures/media/sample_short.wav` (no output means not ignored).
