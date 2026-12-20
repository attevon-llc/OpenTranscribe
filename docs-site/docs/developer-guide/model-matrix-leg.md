---
title: "Model matrix: pipeline leg 2e"
description: "What leg 2e proves: the smaller Whisper models and Parakeet each transcribe a known clip on the card, inside the GPU profile's memory budget."
---

Companion to [the full test matrix](./full-test-matrix.md) and [the test pipeline](./test-pipeline.md).

Every other leg transcribes with the default model (`whisper-large-v3-turbo`, FP16) only, so the
smaller Whisper models and Parakeet were never run end to end, and nothing checked a transcript
beyond "the segments are not empty". `2e` is a pipeline-only leg (`scripts/pipeline/legs.toml`; there is
no `test-matrix.sh` row): `scripts/test/smoke-on-built.sh 2e <version>` starts one fresh stack on the
`smoke-e` port block, on the granted card (default GPU 1, the 12 GB profile; one GPU slot), from the
built images, and runs `scripts/test/model-matrix-smoke.sh` against it.
`backend/tests/integration/test_engine_model_matrix.py` (marker `model_matrix`, deselected from every
gate phase so only this leg runs it) sends the committed `fox_speech.wav` ("the quick brown fox jumps
over the lazy dog") to each of `whisper-tiny`, `whisper-base`, `whisper-small`, `whisper-small.en`,
`whisper-medium`, `whisper-distil-large-v3`, `parakeet-tdt-0_6b-v2` and `parakeet-tdt-0_6b-v3` and
asserts, per model:

- the engine serves it (`/healthz`: a provisioned set that fails to start fails the case with the
  engine's own reason);
- the request succeeds: HTTP 200 on the engine's OpenAI facade (`POST /v1/audio/transcriptions`) for
  Whisper; for Parakeet, which the facade does not serve, an engine job with `asr.family` and
  `asr.model` and rerouting off (`backend/app/scripts/engine_model_probe.py`, run in the backend
  container);
- the transcript is the sentence within the model's word error bound (`scripts/lib/model_matrix.py`;
  3 of 9 words for tiny and base, 2 of 9 for the rest: set from the model class and tightened from
  the first measured run, which prints each WER);
- `/healthz` reports the profile the card gets (`rtx3080ti-12g`, `a6000-48g`, ...), every sample of
  `vram_leases` taken during and after the job fits that profile's `vram_budget_mb`, and the model
  held a lease while it served.

A model whose set is not in the host model cache is NOT MEASURED (exit 4), never a pass and never a
silent skip: the report names the sets and the repository's own provisioning command
(`OT_ENGINE_OPTIONAL_SETS=<sets> ./scripts/ops/download-models.sh`; the optional Whisper sets are left
out of a default install, the Parakeet sets are not). Models that are present still run; the verdict
is 4 until every set is provisioned. The bytes come from this host's verified engine cache or the
loopback mirror (`scripts/release-tests/lib/model-mirror.py`), never the internet before publish.

## Running it

`scripts/pipeline/ot-pipeline` schedules it as leg `2e` (modes `prep` and `round`, one GPU slot, port block
`smoke-e`). By hand: `scripts/test/smoke-on-built.sh 2e <version>`. Exit codes follow the smoke contract: 0 pass,
1 a model failed, 4 not measured. `scripts/test/model-matrix-smoke.sh --preflight` checks only the host cache and
the card's profile, and starts nothing.
