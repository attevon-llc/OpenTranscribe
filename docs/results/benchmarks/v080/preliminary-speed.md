# v0.8.0 preliminary speed numbers (preliminary, not timing-grade)

Measured in a follow-up integration run on `integration/v0100` at `b7032e1c5` (v0.7.0 + v0.8.0 + v0.10.0), 2026-12-07,
fresh dev stack `otfresh-w9b`, engine on GPU 1 (RTX 3080 Ti 12 GB), profile `rtx3080ti-12g`.

**Conditions, read before quoting anything.** The host was quiet (no other heavy job, 1-minute load
about 9-10 on 48 cores) but there was no exclusive heavy-lock window, no preflight, one pass per
condition and no repeated passes. Dev stack (bind-mounted backend, hot reload), not the frozen system C.
Wall time is measured by the client from the start of the upload `POST` to the first poll (3 s
interval) that saw `completed`, so it includes the upload and up to 3 s of polling slack. Stage times
come from the file's own `GET /api/files/{uuid}/stage-timings` records. These numbers are not evidence
for any pre-registered hypothesis (`docs/whitepaper/preregistration.md`).

## Files (fixed set)

The T3 timing set (`docs/results/benchmark-corpus/paper_timing_t3.json`) plus a local 10-minute development clip (not redistributable):

| File | Source | Duration |
|---|---|---|
| local development clip (10 min, not redistributable) | `<local media>` | 600.0 s |
| `IS1009a.Mix-Headset.wav` | `<local media>` | 838.8 s |
| `ES2004a.Mix-Headset.wav` | `<local media>` | 1049.4 s |
| `Bro011.interaction.wav` | `<local media>` | 2268.2 s |
| total | | 4756.4 s (1.32 h) |

Rows measured on the local development clip are "local dev clip, not licensed data: not for publication"; only the AMI and ICSI rows may be quoted.

Re-uploads used `ffmpeg -c copy -metadata comment=...` copies (same audio, different bytes).

## Batch: Whisper large-v3-turbo (native), one file at a time (warm)

The English default routes to Parakeet, which fails on files longer than about 10 minutes in this
tree (see "Not measured"), so the batch rows below ran with the admin's `asr_family = whisper`.

| File | Wall | RTF (audio / wall) | ASR | Diarization | VAD | Decode | Segments | Speakers |
|---|---|---|---|---|---|---|---|---|
| local dev clip (10 min) | 7.0 s | 85.7x | 3.09 s | 1.72 s | 0.92 s | 0.55 s | 36 | 2 |
| IS1009a | 10.6 s | 79.1x | 2.84 s | 2.07 s | 1.17 s | 0.72 s | 68 | 4 |
| ES2004a | 10.3 s | 101.9x | 3.40 s | 2.59 s | 1.50 s | 0.90 s | 76 | 5 |
| Bro011 | 17.3 s | 131.1x | 7.92 s | 4.86 s | 3.14 s | 1.60 s | 117 | 7 |
| **all 4, sequential** | **45.2 s** | **105x (audio-h per wall-h)** | | | | | | |

Sequential throughput: **319 files per hour** on this set (4 files / 45.2 s).

## Batch: Whisper, all 4 files submitted together

| File | Wall | RTF | ASR | Diarization |
|---|---|---|---|---|
| local dev clip (10 min) | 17.6 s | 34.1x | 10.87 s | 1.93 s |
| IS1009a | 16.8 s | 49.9x | 11.58 s | 3.44 s |
| ES2004a | 19.0 s | 55.2x | 13.12 s | 3.03 s |
| Bro011 | 27.2 s | 83.4x | 15.37 s | 4.99 s |
| **batch** | **34 s** (first upload start to last completion, incl. login) | **140x** | | |

Concurrent throughput: **about 424 files per hour** (4 files / 34 s). Segment and speaker counts were
identical to the sequential pass for every file.

## Batch: Parakeet (the English default), one file at a time

| File | Wall | RTF | ASR | Diarization |
|---|---|---|---|---|
| local dev clip (10 min) (first job after stack start) | 13.5 s | 44x | 7.10 s | 1.76 s |
| local dev clip (10 min) (warm) | 7.2 s | 83.3x | 1.45 s | 1.49 s |
| IS1009a, ES2004a, Bro011 | FAILED | - | - | - |

## Alignment (CTC forced alignment, `forced_alignment_languages = ["en"]`, Whisper)

| File | Align stage | Chunks aligned | Wall with / without alignment |
|---|---|---|---|
| ES2004a | 4.53 s | 97 of 99 (2 fallbacks) | 13.4 s / 10.3 s |
| local dev clip (10 min) | 1.43 s | 70 of 70 | 10.1 s / 7.0 s |

The alignment stage is recorded as stage `other` (device null) in `stage-timings`.

## Diarization per file

1.49 s (600 s, 2 speakers) to 4.99 s (2268 s, 7 speakers): about 2.1-2.9 ms per audio second solo.
The speakrs community-1 model took more VRAM than its lease on this profile (engine warning: taken
9,709,813,760 B vs leased 2,718,957,568 B); a fix is in progress elsewhere.

## Comparison with the v0.7.0 baseline (`docs/results/engine-benchmarks/`)

The recorded v0.7.0 numbers are on an RTX A6000 (48 GB) over the 40-file benchmark corpus, not on
the RTX 3080 Ti and not on this set, so the ratio is indicative only:

| | v0.7.0 (A6000, 40 files) | v0.8.0 preliminary (3080 Ti, 4 files) |
|---|---|---|
| Sequential (conc 1) throughput, audio-h per wall-h | 38.98 | 105 |
| Concurrent throughput | 45.93 (conc 4), best of the sweep | 140 (4 at once) |
| Per-file RTF, median, solo | 39.3x | 79-131x (94x median of 4) |

Three more differences make this table a direction, not a ratio (added 2026-12-10):

- **Metric.** The baseline's per-file RTF is audio seconds over the file's GPU-stage seconds
  (`docs/results/engine-benchmarks/summary.md`, "Per-file RTF = audio_s / gpu_s"); the engine's is
  audio over the client's upload-to-completed wall. The baseline's throughput rows are aggregate
  over a 58 h corpus.
- **Precision.** The baseline ran faster-whisper with CTranslate2 `int8_float16` (chosen
  automatically on Turing and newer cards); the engine ran Whisper in FP16.
- **A same-card comparison exists.** On this RTX 3080 Ti with the same two AMI meetings, the
  baseline ran at 41x and 42x end to end and the engine at 106x and 88x:
  `docs/results/benchmarks/v080/same-card-baseline.md`.

**Licensed files only** (AMI and ICSI, the only sets the published numbers may use; the fourth file
of this set is a local development clip): Whisper one at a time 79.1x, 101.9x and 131.1x (median
102x; 108.8x audio-h per wall-h over the three, 4156.4 s in 38.2 s); Parakeet one at a time in the
addendum below 118x, 103x and 160x (median 118x; 131.9x over the three, 4156.4 s in 31.5 s). The
"all 4 at once" rows cannot be split by file and are not quoted in public documents.

## Not measured, and why

- **Live first-word latency and N concurrent live sessions:** no stack can run a live session in this
  tree. Every shipped engine config leaves live off (`engine/config/defaults.toml` `[live] max_streams
  = 0`, re-decode sessions 0, and no GPU profile sets them), so the engine advertises no `live.*`
  feature, `/api/live/engines` reports every engine `installed: false`, and `ot-live-sim` has nothing
  to connect to.
- **Playback transcode start time:** the engine refuses every on-demand playback session with 422
  (`audio_stream_index: invalid type: null, expected u32`): the backend sends `null` for a file with no
  chosen audio stream and the engine's session body requires a number, so the API falls back to
  `delivery: progressive, playback: unavailable`. `scripts/bench/playback-load-test.py` could not run either:
  its upload sends no MIME type and the API answers 400.
- **Parakeet on files longer than about 10 minutes:** every T3 file failed with `internal: window 5
  arrived where 4 was due` (the engine requires windows in order; the Parakeet backend delivers them
  out of order), and the retry then failed on an exhausted database pool.

Raw data: `.claude/tmp/w9b/f3/` in the main checkout (`seq.jsonl`, `seq-whisper.jsonl`,
`conc-whisper.jsonl`, `align-whisper.jsonl`) and `.claude/tmp/w9b/s2-blocker-upload.json`.

## Addendum, 2026-12-08 (commit b481a8c3f; preliminary, not timing-grade)

Same GPU (RTX 3080 Ti, GPU 1, profile `rtx3080ti-12g`), an isolated fresh stack. The host was NOT quiet: unrelated
build and test jobs kept the load average at 30-50 on 48 cores during
these runs; GPU 1 was idle apart from this stack.

### Batch: Parakeet (the English default, `asr_family=auto` → `parakeet-tdt-0_6b-v3`), T3 + local dev clip (10 min)

The out-of-order window failure recorded above is fixed: every file below completed, and the engine log has no
`arrived where` / `twice or outside` line.

| File | Audio (s) | Solo wall (s) | Solo RTF | asr (s) | diarization (s) | Segments / speakers |
|---|---|---|---|---|---|---|
| IS1009a | 838.8 | 7.1 | 118x | 1.70 | 1.86 | 62 / 4 |
| ES2004a | 1049.4 | 10.2 | 103x | 1.89 | 2.47 | 82 / 5 |
| Bro011 | 2268.2 | 14.2 | 160x | 3.59 | 4.88 | 127 / 7 |
| local dev clip (10 min) | 600.0 | 6.9 | 87x | 1.38 | 1.45 | 38 / 2 |

- One at a time: 4756.4 s of audio in 38.4 s of per-file wall = **124 audio-h per wall-h, 375 files/h** (88x / 267
  files/h counting the loop's upload and polling overhead, 54 s end to end).
- All 4 submitted together: 24.7 s batch wall = **193 audio-h per wall-h, about 583 files/h**; per-file RTF 43-110x.
- For comparison (the earlier run above, same card): Whisper solo 105x, 4 concurrent 140x.

### Playback: on-demand HLS start (engine `pipeline: gpu`, `max_sessions = 2`)

| Case | First media |
|---|---|
| H.264 MP4 / H.264 AVI (copy route) | 0.07-0.6 s |
| mpeg4 AVI, 614 s, cold session, segment 0 (3 fresh uploads) | **15.3 / 18.0 / 18.3 s** (playlist 0.3 s; init.mp4 answers 503 once, then arrives) |
| same files, cold seek to segment 34 | **14.9 / 15.8 / 20.4 s** |

- `scripts/bench/playback-load-test.py --sessions 2 --max-sessions 2` (with a local dev clip (10 min) transcription): FAILED its gates
  — both viewers died on `503` for `init.mp4` (the tool does not honour `Retry-After` on init/segment the way a player
  retries), and the transcription slowed 26 % (5.04 → 6.37 s; limit 10 %) on the loaded host. Not a usable
  measurement; the start times above come from a small client that retries 503s by `Retry-After`; the load-test tool has since been changed to do the same.

### Live (UI sessions in headless Chromium, fake mic = a local 30 s development clip looped, English)

Word lag = (arrival time − `ready`) − end time of the message's last word. First partial/final are after `ready`.

| Run | First partial | First final | Partial lag p50 / p95 | Final lag p50 / p95 | degraded |
|---|---|---|---|---|---|
| Parakeet × 1 | 0.70 s | 1.71 s | −0.04 / 0.17 s | 0.86 / 1.24 s | none |
| Whisper × 1 | 0.94 s | 4.99 s | 0.14 / 0.54 s | 1.38 / 2.04 s | none |
| Parakeet × 2 (each) | 0.84-0.85 s | 1.86-1.87 s | 0.12-0.13 / 0.33-0.34 s | 1.02-1.03 / 1.40-1.41 s | none |
| Parakeet × 2 + Whisper × 1 | P 0.84-0.87 s, W 0.98 s | P 1.86-1.89 s, W 1.99 s | P 0.12-0.15 / 0.31-0.32 s, W 0.18 / 0.55 s | P 1.02-1.06 / 1.36-1.39 s, W 1.40 / 1.97 s | none |
| Parakeet × 3 | 2 served as above; the 3rd is closed by the engine at connect | | | | |
| Whisper × 2 | 1 served; the 2nd refused by the API ("All live transcription slots are busy") | | | | |

- **Capacity:** the configured re-decode slots (parakeet 2, whisper 1) are what limits live on this card, not the GPU:
  at 2 Parakeet + 1 Whisper the lags moved by tens of milliseconds, nothing degraded, and engine VRAM stayed at
  9.29 GB of 12 GB with GPU utilisation near zero between ticks. The degradation point was NOT reached, so it is not
  measured; raising the slots to find it needs an engine config change. Recommended
  profile follow-up: measure parakeet 3-4 / whisper 2 on this card before raising the defaults.
