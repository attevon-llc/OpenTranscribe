---
title: Diarization Boundary Correction (Internals)
description: How boundary smoothing and the acoustic backchannel re-check correct speaker boundaries after diarization, and the configuration surface that controls them.
---

This page documents the architecture of the diarization boundary-correction feature
([issue #193](https://github.com/attevon-llc/OpenTranscribe/issues/193)): the two
post-processing stages, where they are wired into the pipeline, the configuration plumbing
that keeps the engine database-free, and the metrics / benchmark / regression tooling.

For the user-facing explanation, see
[Diarization Boundary Correction](../features/boundary-correction.md).

## Overview

| Stage | Default | Where it runs | What it touches |
|---|---|---|---|
| **Boundary smoothing** | On | `finalize_segments()` chokepoint (CPU) | Per-word speaker labels only — no audio, no model |
| **Acoustic re-check** | Off | `_GpuStage._run_diarization()` (GPU) | Re-embeds short disputed words and reassigns by voiceprint |

Both stages **only relabel words that already exist**. Neither adds, removes, or invents
speech.

## Stage 1 — Boundary smoothing

**Module:** `backend/app/services/diarization/boundary_resolver.py`

The core is `smooth_word_speakers(segments, cfg)`. It flattens the per-word speaker labels,
builds maximal same-speaker runs, and collapses a short "island" run of speaker B back into
speaker A when:

- both flanks are the **same** other speaker A (covers 3+ speaker cases),
- each flank is itself a genuine run (`min_flank_words`, default 3),
- there is **no real pause** at either seam (`min_silent_gap`, default 0.4 s — a pause is
  evidence of a true turn), and
- the island is short enough (`max_island_words` = 3, `max_island_duration` = 1.5 s).

A second, optional phase (`margin_threshold > 0`) also collapses a *longer* island when
every word in it is "disputed" — i.e. carries a small top1–top2 overlap margin attached by
`assign_speakers()` under the transient `_overlap_margin` key. It is disabled by default.

The function mutates the same word dicts referenced by `segments` and is **idempotent**:
re-running on already-smoothed output is a no-op.

### Config: `BoundarySmoothingConfig`

Resolved via `BoundarySmoothingConfig.from_db_env(db)` with precedence
**DB `SystemSettings` → `ENGINE_BOUNDARY_*` env → dataclass defaults**. Passing `db=None`
(the benchmark harness and unit tests do this) uses env/defaults only, so the module stays
importable in non-GPU contexts.

Defaults live in the dataclass:

| Field | Default | DB key | Env var |
|---|---|---|---|
| `enabled` | `True` | `engine.boundary_smoothing_enabled` | `ENGINE_BOUNDARY_SMOOTHING_ENABLED` |
| `max_island_words` | `3` | `engine.boundary_max_island_words` | `ENGINE_BOUNDARY_MAX_ISLAND_WORDS` |
| `max_island_duration` | `1.5` | `engine.boundary_max_island_duration` | `ENGINE_BOUNDARY_MAX_ISLAND_DURATION` |
| `min_flank_words` | `3` | `engine.boundary_min_flank_words` | `ENGINE_BOUNDARY_MIN_FLANK_WORDS` |
| `min_silent_gap` | `0.4` | `engine.boundary_min_silent_gap` | `ENGINE_BOUNDARY_MIN_SILENT_GAP` |
| `margin_threshold` | `0.0` | `engine.boundary_margin_threshold` | `ENGINE_BOUNDARY_MARGIN_THRESHOLD` |

(`acoustic_recheck_enabled`, `acoustic_cosine_margin`, `acoustic_max_word_dur` also live on
this dataclass but are consumed by Stage 2 via `EngineConfig` — see below.)

### The `finalize_segments` chokepoint

**Module:** `backend/app/services/diarization/segment_postprocess.py`

`finalize_segments(segments, smoothing_config)` is the **single** post-diarization
chokepoint that every transcription path routes through (legacy pipeline, combined engine,
split engine, multi-GPU). It runs:

```text
smooth_word_speakers (if enabled) → resegment_by_speaker → merge_consecutive_segments
```

With smoothing disabled or `smoothing_config=None` it is byte-identical to the previous
`merge_consecutive_segments(resegment_by_speaker(segments))`. Smoothing runs **before**
resegmentation, so the corrected labels drive how segments are split at speaker boundaries.

It is called from the post-processing path in `backend/app/tasks/transcription/core.py`,
which resolves the config once per file inside a DB session:

```python
from app.services.diarization.boundary_resolver import BoundarySmoothingConfig
from app.services.diarization.segment_postprocess import finalize_segments

with session_scope() as db:
    smoothing_cfg = BoundarySmoothingConfig.from_db_env(db)
result["segments"] = finalize_segments(result["segments"], smoothing_cfg)
```

## Stage 2 — Acoustic backchannel re-check

The boundary smoother cannot fix **backchannel absorption**: a short "yeah"/"mm-hmm" by the
listening speaker that diarization absorbed into the dominant speaker's turn is *not* an
island, so there is no rule-based signal. The acoustic re-check resolves it by listening to
the word again.

**Function:** `acoustic_recheck(...)` in `backend/app/services/diarization/boundary_resolver.py`.

For each candidate word it embeds the word's audio window and reassigns it to the speaker
whose centroid it is cosine-closest to. Candidates are short words
(≤ `max_word_dur`, default 1.0 s) that are *either* Phase-2 disputed (small
`_overlap_margin`) *or* fall inside a diarization overlap region — the two places absorption
happens. A word is reassigned **only** when another speaker's centroid is cosine-closer by
at least `cosine_margin` (default 0.05). It returns the number of words reassigned and
**only mutates the `speaker` field** of existing words.

### Embedding a window

**Method:** the engine's `Embed` gRPC call (`engine/crates/ot-engine-server/src/grpc/embed.rs`), which replaced the v0.6.x Python `SpeakerDiarizer.embed_window`.

It embeds an audio window with the **same** WeSpeaker model that produced the speaker
centroids (`native_embeddings`), returning a 256-d vector or `None`. Sub-second windows are
center-padded to the model's minimum embeddable length (fallback ~0.8 s) because embeddings
of very short clips are unreliable. It **never raises into the pipeline** — any failure
returns `None`, and the caller keeps the original max-overlap label.

### Wiring in the GPU engine stage

**Module:** the Rust engine's diarization stage (`engine/crates/ot-engine-diar`); the Python backend only forwards the three settings to it in `backend/app/engine_client/request_builder.py`. The pseudocode below shows the logic as originally written in Python (v0.6.x).

After `assign_speakers()`, while `audio` and `native_embeddings` are still in memory:

```python
if native_embeddings and config is not None and config.boundary_acoustic_recheck_enabled:
    from app.services.diarization.boundary_resolver import acoustic_recheck
    words = [w for s in result["segments"] for w in s.get("words", []) or []
             if "speaker" in w and "start" in w]
    try:
        acoustic_recheck(
            words, native_embeddings,
            lambda s, e: diarizer.embed_window(audio, s, e),
            overlap_regions=overlap_info.get("regions"),
            cosine_margin=config.boundary_acoustic_cosine_margin,
            max_word_dur=config.boundary_acoustic_max_word_dur,
        )
    except Exception:
        logger.exception("acoustic_recheck failed; keeping max-overlap labels")
```

The corrected labels then flow to the `finalize_segments` chokepoint in `core.py`, so the
re-checked assignment drives segmentation.

### Keeping the engine DB-free: `EngineConfig` injection

**Module:** `backend/app/engine_client/config.py`.

The engine stage must not perform database reads (it runs in GPU workers, and the multi-GPU
split serializes config across processes). The three acoustic settings are therefore carried
as plain fields on `EngineConfig`:

- `boundary_acoustic_recheck_enabled` (bool, default `False`)
- `boundary_acoustic_cosine_margin` (float, default `0.05`)
- `boundary_acoustic_max_word_dur` (float, default `1.0`)

They are resolved **once** at job-build time by `EngineConfig.from_db_with_env_fallback(db)`
(DB → env → default), and they round-trip through `to_snapshot()` / `from_snapshot()` so the
split-pipeline stages reconstruct them from pinned values without re-reading the DB.

## Configuration surface

All boundary settings are DB-backed `SystemSettings` (env is fallback only). The user-facing
toggles and their effect are in the [features page](../features/boundary-correction.md).

- **API:** `backend/app/api/endpoints/engine_roles/engine_settings.py` — `GET ""`, `POST "/update"`,
  `DELETE "/{key}"` (reset to env/default) and `GET "/metrics"`. Each value is returned with its
  `source` (`db` / `env` / `default`). The update model validates `boundary_acoustic_cosine_margin`
  in [0, 1] and `boundary_acoustic_max_word_dur` in [0.1, 5.0].
- **UI:** `frontend/src/components/settings/EngineSettings.svelte`. The advanced smoother knobs
  (`engine.boundary_max_island_words`, etc.) are DB-overridable but not shown.

Metrics, the benchmark harness and the regression test: [metrics and benchmark](./diarization-boundary-benchmark.md).
