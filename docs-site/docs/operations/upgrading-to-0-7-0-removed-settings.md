---
title: "Upgrading to 0.7.0: removed settings and flags"
description: "The settings, flags, overlays and workers that 0.7.0 no longer reads, grouped by what they did, so you can clean an existing .env."
---

Part of [Upgrading to 0.7.0](./upgrading-to-0-7-0.md).

An existing `.env` keeps loading; these names are read by nothing now. The engine chooses device,
precision and batching from the card it opens ([Performance tuning](./performance-tuning.md)).

Names that are removed, grouped by what they used to do. Search your `.env` for any of them:

```text
Device, precision, batching, VRAM admission:
  TORCH_DEVICE COMPUTE_TYPE WHISPER_COMPUTE_TYPE *BATCH_SIZE DIARIZATION_MODEL DIAR_DEVICES
  DIAR_OVERLAP PRELOAD_CPU_WHISPER WHISPER_HYBRID_*
  GPU_VRAM_* GPU_STAGE_VRAM_MB_* GPU_HOST_* GPU_PER_TASK_HOST_MB GPU_OOM_MAX_HALVINGS
  GPU_POISONED_MAX_REQUEUES
GPU split and backend selectors:
  GPU_TRANSCRIBE_DEVICE_ID GPU_DIARIZE_DEVICE_ID ENGINE_GPU_SPLIT ENGINE_TRANSCRIBER_BACKEND
  ENGINE_DIARIZER_* DIAR_NATIVE_*
Speaker counts:
  MIN_SPEAKERS MAX_SPEAKERS NUM_SPEAKERS
Python media and ML tuning:
  NLTK_OFFLINE PYANNOTE_METRICS_ENABLED FFMPEG_THREADS REDACTION_DEVICE REDACTION_GPU_DEVICE_ID
  REDACTION_MIN_FREE_VRAM_GB REDACTION_PII_WORKERS REDACTION_TORCH_THREADS
  CHAT_RERANKER_TORCH_THREADS OT_WORKER_SHUTDOWN_BUDGET_S TEMP_DIR_HOST
  DOWNLOAD_ALL_OPENSEARCH_MODELS OPENSEARCH_MODELS
```

- **Governor:** the engine admits work against one VRAM budget (`gpu.vram_budget_mb`,
  `OT_ENGINE__*`).
- **GPU split:** the `gpu-split` and `diar-native` overlays and the `gpu-transcribe`, `gpu-diarize`
  and `cpu-transcribe` workers and queues are gone. One engine on one card
  (`ENGINE_GPU_DEVICE_ID`) does it all; `--with-engine` and `--no-engine` are gone.
- **Speaker counts:** the API and UI inputs are gone too; diarization finds any number of speakers.

New variables are listed in [Environment variables](../configuration/environment-variables.md).
