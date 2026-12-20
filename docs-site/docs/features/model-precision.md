---
sidebar_label: Model precision (FP16, INT8)
---
![Model library: Precision choice with the measured trade](/img/screenshots/settings/settings-model-precision.png)

# Model precision: FP16 and INT8

![/settings > Transcription > Model library: Install, Set active, Recommended, progress](/img/screenshots/settings/settings-model-library.png)

A Whisper model can be served at more than one **precision**, the number format its weights and
arithmetic use. **FP16 is the default** and stays the default. **INT8** is an opt-in, per model,
that makes the model smaller and faster at a small, measured cost in accuracy. You choose it in
**Settings → Transcription & Speakers → Transcription → Model library**, on the row of an installed model,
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
      <p>The encoder's linear layers in 8-bit integers (weights and activations), everything else FP16. Less GPU memory and faster, with a small accuracy cost. GPU engines only.</p>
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
is real, not noise. Speed is that of the whole engine job (audio decoding, voice-activity detection and
recognition; speaker detection was off), and memory is the peak of the whole engine process on that
card, so both are relative figures, not a per-model lease. Source: the M-2A run of 2026-12-08
(FP16 224.3x, INT8 251.5x and 253.5x real time; peak 4612 MiB against 4164 and 4132 MiB).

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

`scripts/ops/download-models.sh` writes only the FP16 copies by default. To also write the INT8 copy
of chosen models after their FP16 sets verify:

```bash
OT_ENGINE_INT8_MODELS=whisper-large-v3-turbo ./scripts/ops/download-models.sh
# or
./scripts/ops/download-models.sh --int8 whisper-large-v3-turbo
```

The value is a comma-separated list of engine model ids, or `all` for every installed Whisper
model. The script prints each model's measured trade (or "not measured") before it converts. The
interactive installer (`setup-opentranscribe.sh`) asks the same question, default **no**. Writing
the INT8 copy does not switch the model to it: choose INT8 for the model in Settings.

## Every model's precision

The engine loads each model at one precision. FP16 and FP32 are each used where they fit the
model, decided by measured accuracy and speed; only Whisper's precision is a choice. The last
column names the committed constant, setting or test that holds the decision.

| Model | On a card | On the CPU | Why | Evidence |
|---|---|---|---|---|
| Whisper (every size) | FP16 (default); INT8 opt-in (encoder linear layers W8A8, FP16 elsewhere) | FP32 arithmetic from the FP16 export | The CUDA kernels have no FP32 path; INT8's measured trade is shown before it is chosen (above) | `Lane::precisions` in `engine/crates/ot-engine-server/src/models/precision.rs`; test `the_precisions_listed_are_the_lanes_and_only_for_a_native_whisper_set`; `backend/app/services/local_models/local_asr_precision.py` |
| Parakeet TDT (scriptrs) | FP16 encoder weights, FP32 accumulation | not offered | scriptrs' default; its maintainers report the same WER as FP32 on 31.6 h of FLEURS and MLS (scriptrs README, "CUDA") | `.with_precision(Precision::Fp16)` in `engine/crates/ot-engine-asr/src/parakeet/scriptrs_glue.rs`; the accuracy figure is upstream's, no committed measurement of ours |
| Nemotron streaming (live) | FP16 encoder products; `"fp32"` reproduces NeMo's streaming tokens exactly | not offered | FP16 is 1.4 to 1.9 times as fast with WER within 0.003 points (scriptrs README, streaming) | `[live.streaming] precision = "fp16"` in `engine/config/defaults.toml`; the accuracy figure is upstream's, no committed measurement of ours |
| Speaker segmentation (speakrs) | FP32 | FP32 | The shipped setting; TF32 is selectable | `segmentation_math = "fp32"` in `engine/config/defaults.toml` |
| Speaker embeddings (speakrs) | TF32 on the Ampere-and-newer profiles, FP32 on the T4 | FP32 | On the RTX 3080 Ti, TF32 agreed with FP32 to a cosine of at least 0.9999975 and ran at 475 to 498x real time against 333x, with AMI DER 0.1859 against 0.1857 | `embedding_math` in `engine/config/profiles/*.toml`; row S4 of `engine/config/profiles/rtx3080ti-12g.toml` |
| Voice activity (Silero) | FP32 products and FP32 speech head | FP32 | At FP16 the hidden state misses the 1e-4 probability bar on a long recording; FP32 meets it | `BAR` and test `on_a_long_recording_the_fp32_head_meets_the_bar_and_the_fp16_hidden_misses_it` in `engine/crates/ot-engine-vad/src/silero/host_parity.rs` |
| Text models (embeddings, reranker, toxicity) | FP16 storage, FP32 accumulation | FP32 | Meets each model's parity bar against its reference at FP16 | `Precision::Fp16` (the default) in `engine/crates/ot-encoder/src/program.rs`; tests `toxic_bert_scores_within_the_plan_threshold`, `the_ms_marco_cross_encoder_logits_within_the_plan_threshold`, `all_minilm_rows_reach_the_cosine_bar` in `engine/crates/ot-encoder/tests/device_gpu.rs` |
| PII detection (GLiNER) | FP32 | FP32 | Keeps every span probability within 2e-3 of gliner's FP32 model; at FP16 a few spans in ten thousand miss that bound | `GLINER_PRECISION` in `engine/crates/ot-engine-text/src/native/placement.rs` |
| Word alignment and voice classifier (wav2vec2) | FP16 storage, FP32 accumulation | FP32 host reference | Matches the host reference and PyTorch at FP16 | `AlignDevice` in `engine/crates/ot-engine-align/src/load.rs`; tests `device_ctc_model_matches_the_host_reference_and_pytorch`, `device_gender_model_matches_the_host_reference_and_pytorch` in `engine/crates/ot-encoder/tests/device_wav2vec2.rs` |
| Voiceprint search (live) | a half-precision copy proposes candidates, the host re-scores them in FP32 | FP32 | The scores a session sees do not change | `[live.voiceprint] device_index_above_profiles` in `engine/config/defaults.toml`; `engine/crates/ot-engine-live/src/voiceprint/device.rs` |

## How the trade is measured

Each row compares the same model at FP16 and at INT8 on the same engine build, card and files:
AMI dev (CC BY 4.0, Mix-Headset), the v0.7.0 decoding defaults (beam 5, Silero VAD), diarization
off, language English, scored with the repo's word-error-rate normaliser. The INT8 run is repeated
to confirm it is deterministic. The numbers live in one table,
`backend/app/services/local_models/local_asr_precision.py`; a new row replaces an old one and names its dataset,
date and card.
