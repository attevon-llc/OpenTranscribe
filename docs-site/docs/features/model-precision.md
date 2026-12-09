---
sidebar_label: Model precision (FP16, INT8)
---

# Model precision: FP16 and INT8

A Whisper model can be served at more than one **precision**, the number format its weights and
arithmetic use. **FP16 is the default** and stays the default. **INT8** is an opt-in, per model,
that makes the model smaller and faster at a small, measured cost in accuracy. You choose it in
**Settings → Transcription → Provider & Model → Local models**, on the row of an installed model,
or provision it from the setup script.

<div className="row margin-bottom--lg">
  <div className="col col--4">
    <div className="card padding--md">
      <h3>FP16 (default)</h3>
      <p>Every weight in 16-bit floating point. The accuracy every other precision is measured against. Use it unless you have a reason not to.</p>
    </div>
  </div>
  <div className="col col--4">
    <div className="card padding--md">
      <h3>INT8 (opt-in)</h3>
      <p>The encoder's weights in 8-bit integers, the rest FP16. Less GPU memory and faster, with a small accuracy cost. GPU engines only.</p>
    </div>
  </div>
  <div className="col col--4">
    <div className="card padding--md">
      <h3>FP32 (CPU)</h3>
      <p>A CPU-only engine computes in 32-bit floating point. It is the only precision there, so there is nothing to choose.</p>
    </div>
  </div>
</div>

## What INT8 costs and saves

The table lists every measurement made so far. A model with no row was **not measured**: the
Settings screen says exactly that and never shows an estimate.

| Model | Word error rate | Worst recording | Speed | GPU memory | Measured on |
|---|---|---|---|---|---|
| Large V3 Turbo | +0.18 points | +0.64 points | 12% faster | 450 MiB less | 2026-12-08, AMI dev (18 meetings, 9.67 h, 94,430 words), RTX 3080 Ti |
| Every other model | not measured | | | | |

How to read it: the word error rate is the share of words the model gets wrong, so +0.18 points
means about 2 more mistakes per 1,000 words, on recorded meetings. Word timing was unchanged
(median start-time error 0 ms different). Two INT8 runs gave identical results, so the difference
is real, not noise. Speed and memory are those of the whole engine job on that card.

## When to choose INT8

<div className="row margin-bottom--lg">
  <div className="col col--6">
    <div className="card padding--md">
      <h3>Good fit</h3>
      <ul>
        <li>A card with little memory (4 to 8 GB), or one shared with other models.</li>
        <li>Clear audio (dictation, podcasts, one speaker at a time), where the small accuracy cost rarely shows.</li>
        <li>Large backlogs where 12% more throughput matters.</li>
      </ul>
    </div>
  </div>
  <div className="col col--6">
    <div className="card padding--md">
      <h3>Keep FP16</h3>
      <ul>
        <li>Transcripts that must be as accurate as possible (legal, medical, published).</li>
        <li>Hard audio: overlapping speakers, far-field microphones, strong accents.</li>
        <li>Any model marked "not measured", until you have checked it on your own recordings.</li>
      </ul>
    </div>
  </div>
</div>

## Choose it in Settings

On an installed Whisper model, the **Precision** list shows the precisions this engine can serve
for it. Choosing INT8 first shows the measured trade (or "not measured") and asks you to confirm.
The engine then writes the INT8 copy of the model beside the FP16 one (a progress bar shows
**Converting** with a percentage), records the choice, and serves the model at INT8 from its next
load. The default model (the one the engine starts with) switches at the engine's next restart;
the row says so until then. Choosing FP16 again switches back the same way; the INT8 copy stays
on disk until the model is removed.

The list comes from the engine: INT8 appears only on a GPU engine whose build includes the INT8
encoder (every GPU image does). The GPU kernels have no FP32 path, so FP32 is offered only by a
CPU-only engine, where it is the only precision.

## Provision it from the setup script

`scripts/download-models.sh` writes only the FP16 copies by default. To also write the INT8 copy
of chosen models after their FP16 sets verify:

```bash
OT_ENGINE_INT8_MODELS=whisper-large-v3-turbo ./scripts/download-models.sh
# or
./scripts/download-models.sh --int8 whisper-large-v3-turbo
```

The value is a comma-separated list of engine model ids, or `all` for every installed Whisper
model. The script prints each model's measured trade (or "not measured") before it converts. The
interactive installer (`setup-opentranscribe.sh`) asks the same question, default **no**. Writing
the INT8 copy does not switch the model to it: choose INT8 for the model in Settings.

## How the trade is measured

Each row compares the same model at FP16 and at INT8 on the same engine build, card and files:
AMI dev (CC BY 4.0, Mix-Headset), the v0.7.0 decoding defaults (beam 5, Silero VAD), diarization
off, language English, scored with the repo's word-error-rate normaliser. The INT8 run is repeated
to confirm it is deterministic. The numbers live in one table,
`backend/app/core/local_asr_precision.py`; a new row replaces an old one and names its dataset,
date and card.
