---
title: Test fixtures and harness notes
description: How the committed media and transcript fixtures were made, exactly, and how the summary evaluation harness handles concurrency.
---

Part of [Testing](./testing.md).

## How the media fixtures were made

Run from the repository root, with a local source clip at `test_videos/test_ai_video.mp4` (not committed):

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

## How the transcript fixture shapes were chosen: `sample_transcript.json`

Nothing here was invented; every key exists in the pipeline or the ORM.

- **`segments[]`** is the *processed-segment* dict — the contract between
  `app/tasks/transcription/speaker_processor.py:process_segments_with_speakers` (producer) and
  `app/tasks/transcription/storage.py:save_transcript_segments` (consumer). Hence `start` / `end`
  (not the `start_time` / `end_time` column names), plus `text`, `speaker`, `speaker_id`, `words`,
  `confidence`, `is_overlap`, and on the overlap pair `overlap_group_id` / `overlap_confidence`
  (set by `mark_overlapping_segments`). A test can pass this list to `save_transcript_segments`
  directly, or map it onto `app/models/media.py:TranscriptSegment` columns itself.
- **`words[]`** uses `{"word", "start", "end", "score"}`, the shape the engine returns and
  `save_transcript_segments` in `storage.py` stores. Word text keeps the leading space the engine emits
  between words, and `"".join(w["word"] for w in words).strip() == text` holds for every segment,
  matching the frozen real inference in `../boundary/karpathy_10m.rawinfer.json`.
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


## Summary evaluation concurrency

`scripts/bench/run-summary-eval.sh --concurrency N` (also `benchmark_summary.py run --concurrency N`) runs
up to N summaries at once. The default is 1, strictly sequential, so new runs stay comparable with
old ones. The test vLLM accepts 16 sequences (`--max-num-seqs`) and each summary holds up to 4 slice
calls, so 3 to 4 is the useful range there; higher only queues (see
[Performance Tuning](../operations/self-hosted-llm.md#llm-throughput)).

- Only cells of the same arm and run block overlap. The harness patches the arm's rule text into the
  app module, so two arms are never in flight together, and each block keeps its seeded arm order.
- Records are appended as each cell finishes, so within an arm their order in `records.jsonl` is
  completion order. `--resume` and `--retry-errors` behave exactly as before.
- `meta.json` and `runinfo.json` record `concurrency`. Per-cell `wall_s` and call `latency_s` are
  **not comparable** with a sequential run when it is above 1 (`runinfo.json` sets
  `latency_comparable: false`); `seconds_per_summary` is wall clock over cells, so it is the figure
  that stays meaningful.
- `replay-merge` honours the same `--concurrency` (`run-summary-eval.sh` passes it through). All
  `old`-rule merges run together, then all `new`-rule merges, for the same reason: the rule text is a
  patched module global. Each finished row is appended to `replay.jsonl` immediately and a rerun
  skips rows already there, so an interrupted replay keeps its work; `replay_summary.json` is
  computed from that file at the end.

## Reference outputs (not in git)

The model-parity reference outputs (the frozen results of the pinned v0.7.0 image that the Rust engine is
compared with) live outside git, in one folder of the main checkout: `benchmark/model_parity/`. The variable
`MODEL_PARITY_WORK` overrides the folder; every script reads it and stops with one line naming it when the
folder does not exist (create it once with `mkdir -p`). The Rust tests read the same variable and the same
default. Engine models come from `MODEL_CACHE_DIR/engine`.

Every file is rebuilt from the pinned v0.7.0 image by one committed command per sub-folder. The oracle,
encoder, spaCy and PII commands run through `scripts/bench/run-in-v070.sh` (CPU, no network); `inputs` and
`hf-home` are built on the host (the model fetch needs the network):

| Sub-folder | Rebuild command |
|---|---|
| `inputs` | `python3 scripts/bench/model_parity/build_sets.py` |
| `hf-home` | `HF_HUB_OFFLINE= python3 scripts/bench/model_parity/fetch_models.py` |
| `oracle` | `scripts/bench/model_parity/run-model-parity.sh --all --side oracle` (runs `scripts/bench/model_parity/oracle_*.py` in the image) |
| `encoder-real` | `scripts/bench/encoder_oracle/real_refs.py` and `wav2vec2_refs.py` (`real`, `real-ctc`), `--out $MODEL_PARITY_WORK/encoder-real[/gender or /align-en]` |
| `encoder-relpos` | `scripts/bench/encoder_oracle/relpos_refs.py real --out $MODEL_PARITY_WORK/encoder-relpos` |
| `gliner-refs` | `scripts/bench/encoder_oracle/gliner_refs.py --out $MODEL_PARITY_WORK/gliner-refs` |
| `spacy` | `scripts/bench/spacy_oracle/dump_tokens.py` and `dump_pipeline.py` (the commands are in their headers) |
| `pii-patterns` | `scripts/bench/pii_oracle/dump_patterns.py` |
| `gliner-real` | `scripts/bench/pii_oracle/dump_patterns.py --gliner real` |

Each script's header gives the exact arguments; `--help` prints them.

The demo seed bundle used by the visual baselines has its own home, `benchmark/demo-seed-bundle` in the main
checkout (it holds `manifest.json`). `DEMO_SEED_BUNDLE` overrides it; with the variable unset and no bundle
there, `scripts/test/e2e/update-visual-baselines.sh` stops before it starts a stack.
