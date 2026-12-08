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

The T3 timing set (`docs/benchmark-corpus/paper_timing_t3.json`) plus the Karpathy 10-minute clip:

| File | Source | Duration |
|---|---|---|
| `karpathy_10m.wav` | main checkout `benchmark/diarization-boundary/karpathy/karpathy_kwSVtQ7dziU/` | 600.0 s |
| `IS1009a.Mix-Headset.wav` | `/mnt/nas/datasets/speech/ami/audio/` | 838.8 s |
| `ES2004a.Mix-Headset.wav` | `/mnt/nas/datasets/speech/ami/audio/` | 1049.4 s |
| `Bro011.interaction.wav` | `/mnt/nas/datasets/speech/icsi/audio/` | 2268.2 s |
| total | | 4756.4 s (1.32 h) |

Re-uploads used `ffmpeg -c copy -metadata comment=...` copies (same audio, different bytes).

## Batch: Whisper large-v3-turbo (native), one file at a time (warm)

The English default routes to Parakeet, which fails on files longer than about 10 minutes in this
tree (see "Not measured"), so the batch rows below ran with the admin's `asr_family = whisper`.

| File | Wall | RTF (audio / wall) | ASR | Diarization | VAD | Decode | Segments | Speakers |
|---|---|---|---|---|---|---|---|---|
| karpathy_10m | 7.0 s | 85.7x | 3.09 s | 1.72 s | 0.92 s | 0.55 s | 36 | 2 |
| IS1009a | 10.6 s | 79.1x | 2.84 s | 2.07 s | 1.17 s | 0.72 s | 68 | 4 |
| ES2004a | 10.3 s | 101.9x | 3.40 s | 2.59 s | 1.50 s | 0.90 s | 76 | 5 |
| Bro011 | 17.3 s | 131.1x | 7.92 s | 4.86 s | 3.14 s | 1.60 s | 117 | 7 |
| **all 4, sequential** | **45.2 s** | **105x (audio-h per wall-h)** | | | | | | |

Sequential throughput: **319 files per hour** on this set (4 files / 45.2 s).

## Batch: Whisper, all 4 files submitted together

| File | Wall | RTF | ASR | Diarization |
|---|---|---|---|---|
| karpathy_10m | 17.6 s | 34.1x | 10.87 s | 1.93 s |
| IS1009a | 16.8 s | 49.9x | 11.58 s | 3.44 s |
| ES2004a | 19.0 s | 55.2x | 13.12 s | 3.03 s |
| Bro011 | 27.2 s | 83.4x | 15.37 s | 4.99 s |
| **batch** | **34 s** (first upload start to last completion, incl. login) | **140x** | | |

Concurrent throughput: **about 424 files per hour** (4 files / 34 s). Segment and speaker counts were
identical to the sequential pass for every file.

## Batch: Parakeet (the English default), one file at a time

| File | Wall | RTF | ASR | Diarization |
|---|---|---|---|---|
| karpathy_10m (first job after stack start) | 13.5 s | 44x | 7.10 s | 1.76 s |
| karpathy_10m (warm) | 7.2 s | 83.3x | 1.45 s | 1.49 s |
| IS1009a, ES2004a, Bro011 | FAILED | - | - | - |

## Alignment (CTC forced alignment, `forced_alignment_languages = ["en"]`, Whisper)

| File | Align stage | Chunks aligned | Wall with / without alignment |
|---|---|---|---|
| ES2004a | 4.53 s | 97 of 99 (2 fallbacks) | 13.4 s / 10.3 s |
| karpathy_10m | 1.43 s | 70 of 70 | 10.1 s / 7.0 s |

The alignment stage is recorded as stage `other` (device null) in `stage-timings`.

## Diarization per file

1.49 s (600 s, 2 speakers) to 4.99 s (2268 s, 7 speakers): about 2.1-2.9 ms per audio second solo.
The speakrs community-1 model took more VRAM than its lease on this profile (engine warning: taken
9,709,813,760 B vs leased 2,718,957,568 B); a fix is in progress elsewhere.

## Comparison with the v0.7.0 baseline (`docs/engine-benchmark-results/`)

The recorded v0.7.0 numbers are on an RTX A6000 (48 GB) over the 40-file benchmark corpus, not on
the RTX 3080 Ti and not on this set, so the ratio is indicative only:

| | v0.7.0 (A6000, 40 files) | v0.8.0 preliminary (3080 Ti, 4 files) |
|---|---|---|
| Sequential (conc 1) throughput, audio-h per wall-h | 38.98 | 105 |
| Concurrent throughput | 45.93 (conc 4), best of the sweep | 140 (4 at once) |
| Per-file RTF, median, solo | 39.3x | 79-131x (94x median of 4) |

## Not measured, and why

- **Live first-word latency and N concurrent live sessions:** no stack can run a live session in this
  tree. Every shipped engine config leaves live off (`engine/config/defaults.toml` `[live] max_streams
  = 0`, re-decode sessions 0, and no GPU profile sets them), so the engine advertises no `live.*`
  feature, `/api/live/engines` reports every engine `installed: false`, and `ot-live-sim` has nothing
  to connect to.
- **Playback transcode start time:** the engine refuses every on-demand playback session with 422
  (`audio_stream_index: invalid type: null, expected u32`): the backend sends `null` for a file with no
  chosen audio stream and the engine's session body requires a number, so the API falls back to
  `delivery: progressive, playback: unavailable`. `scripts/playback-load-test.py` could not run either:
  its upload sends no MIME type and the API answers 400.
- **Parakeet on files longer than about 10 minutes:** every T3 file failed with `internal: window 5
  arrived where 4 was due` (the engine requires windows in order; the Parakeet backend delivers them
  out of order), and the retry then failed on an exhausted database pool.

Raw data: `.claude/tmp/w9b/f3/` in the main checkout (`seq.jsonl`, `seq-whisper.jsonl`,
`conc-whisper.jsonl`, `align-whisper.jsonl`) and `.claude/tmp/w9b/s2-blocker-upload.json`.
