---
title: Transcription pipeline
description: How one decision function plans a file and the Celery chain that runs the plan, from preprocessing to voiceprints.
---

Part of the [architecture overview](./architecture.md). Queue names and consumers are listed
in the generated [queue map](./queue-map.md).

Transcription and speaker detection are chosen independently, and each can run on this server
or at a cloud vendor. One pure function decides how a file is processed, and every stage
follows its answer. Which combinations each image supports is listed in
[Deployment Variants](../installation/deployment-variants.md).

## The plan: one decision point

`services/transcription/pipeline_plan.py` `resolve_pipeline_plan(PlanInputs) -> PipelinePlan` takes the
user's transcription choice, their speaker-detection choice, the deployment (full or lite),
the model's capabilities from the ASR catalog and the admin's local engine, and returns:

- **Transcription**: `local_gpu` (this server's engine, on its GPU or CPU threads, a lightweight per-file model included) or `cloud`, the
  queue it runs on, and the timing the model returns (`word`, `segment` or `none`).
- **Speaker detection**: which detector runs (`asr` = the transcription vendor's own speakers,
  `local` = this server, `pyannote_ai`, `asr_config` = another saved provider used only for
  its speakers, or `off`) and how (`inline_asr`, `inline_local`, `parallel_cloud`,
  `post_stage_local`, `post_stage_cloud`, `none`).
- **Voiceprints**: always computed on this server (`inline_native` after this server's
  engine, otherwise `embedding_stage` on the `cpu` queue). A vendor's voiceprints are never used.
- **Issues**: each with a stable code and a fixed sentence. Only `error` severity blocks.

`services/transcription/pipeline_plan_inputs.py` gathers the inputs. The same resolver answers
`GET /api/user-settings/pipeline` (the read-only pipeline view in Settings) and validates
settings changes, so what Settings shows cannot disagree with what runs.

There is no forced-alignment step and no wav2vec2 alignment model: local Whisper produces word
timestamps itself, and a cloud model that returns no timestamps is refused for every speaker
detector rather than aligned after the fact.

## The chain

`tasks/transcription/dispatch.py` resolves the plan **once** per run. A plan with a blocking
issue is refused before anything is published: the file goes to ERROR with the issue's fixed
sentence. Otherwise the plan travels in the chain context (`plan.to_context()`) and every
stage reads it from there:

```text
preprocess (cpu)
  → transcribe (engine | cloud-asr)
  → postprocess (cpu)
      → post stage: rediarize_task (cloud-asr for a vendor, gpu for this server)
      | voiceprint stage (cpu)
      | inline voiceprints (no extra task)
```

1. **Preprocess** (`cpu`): downloads the media, extracts and normalizes audio with FFmpeg,
   stages the WAV for the next stage, and reads media metadata.
2. **Transcribe** on the plan's queue:
   - `gpu`: a local file. The task submits an engine job (`engine_job`) and waits for it;
     the engine runs Whisper or Parakeet, VAD, speaker detection and, when enabled, word
     alignment, and returns the assembled transcript with per-speaker vectors. When the plan
     says `inline_local`, speaker detection is part of that same job.
   - `cloud-asr`: a cloud vendor. With `inline_asr` the vendor's own speakers are used; with
     `parallel_cloud` a cloud detector runs beside the transcription in the same task.
3. **Postprocess** (`cpu`) indexes the transcript, dispatches downstream work (summary, topics,
   speaker attributes) and hands speaker work to one of:
   - the **post stage** when the plan says `post_stage_local` or `post_stage_cloud`:
     `rediarize_task` with the plan's detector, on `cloud-asr` for a vendor (no GPU slot is
     held while the vendor works) or on the GPU queue for this server's engine. It re-splits
     the saved segments at speaker changes and then runs the voiceprint step. A vendor failure
     is not fatal: the transcript is kept and the failure is recorded.
   - the **voiceprint stage** (`embedding_stage`, `cpu`) for speakers that came from a cloud
     vendor without vectors.
   - **inline voiceprints** (`inline_native`), matched right in postprocess from the vectors
     the GPU stage returned.

Each run has exactly one completion and metering terminus: postprocess when nothing was handed
off, otherwise the stage it handed off to.

## One merge, one voiceprint interface

- **Speaker assignment** has one implementation, `services/diarization/speaker_assigner.py`
  `assign_speakers(..., granularity="word" | "segment")`, used by the GPU stage, the cloud task
  and the post stage. Segment-timed models are merged at segment granularity, so a speaker
  change inside a segment is not detected (the plan reports this as a warning).
- **Voiceprints** go through `services/speakers/voiceprint_extractor.py`:
  `extract(AudioSource(bucket, key, stream), turns) -> Voiceprints` (one 256-d pyannote
  community-1 vector per speaker), computed by `ot-engine`'s `Embed` call, which reads the
  stored recording itself. A moved segment re-embeds both speakers from their current
  segments through the same call.

## Per-file provenance

Every stage that completes a step records which provider and model ran it and where, through
one writer, `services/files/file_provenance.py` `record_stage` (stored in
`media_file.processing_provenance`). One reader, `services/files/file_provenance_view.py`
`build_processing_steps`, serves it as `processing_steps` on the file detail and file status
endpoints. Files processed before recording began are shown as not recorded, never guessed.

## Lite deployments

`deploy/compose/docker-compose.lite.yml` sets `DEPLOYMENT_MODE=lite` on every service and scales both GPU
workers (`celery-worker`, `celery-worker-gpu-scaled`) to `replicas: 0`. The plan therefore
never schedules local transcription or this server's speaker detection there: those choices are
refused with a fixed sentence (`local_asr_unavailable`, `local_diarization_unavailable`, or
`automatic_needs_speaker_provider` for Automatic with a text-only model) before any task is
published. Cloud transcription and cloud speaker detection run on `cloud-asr`, and voiceprints
are still computed locally by the voiceprint stage on `cpu`.

## Why a chain

- **GPU never idles**: While GPU processes file N, CPU preprocesses file N+1
- **Batch efficiency**: For 1000+ files, the `cpu` queue prepares multiple files ahead
- **Error isolation**: Postprocess failures don't lose transcription data (segments already saved)
- **No GPU held for cloud work**: cloud transcription and cloud speaker detection run on `cloud-asr`

## Error handling

- Each stage has its own error handler for status updates
- A chain-level `link_error` callback (`on_pipeline_error`) ensures cleanup even if a task's internal handler fails
- Temp audio is always cleaned up (in `finally` block)
