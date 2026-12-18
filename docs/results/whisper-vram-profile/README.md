# WhisperX batch size VRAM profile (Phase B study)

Historical (v0.6.x): this measured the Python WhisperX/pyannote pipeline, removed in v0.7.0. It is
kept as a record of the results only.

Date 2026-04-26. Hardware: NVIDIA RTX A6000 (49,140 MB NVML), CUDA 13.0, driver 580.126.20. Models
large-v3-turbo, medium and small, all `compute_type=int8_float16`, beam 5, on an 8005 s recording.
VRAM was sampled by an NVML poller every 100 ms, inside a worker that had already loaded the
diarization models (process baseline 2,039 MB: about 300 MB CUDA context plus 1,739 MB diarization).

Whisper model footprint above that baseline: large-v3-turbo 1,332 MB, medium 1,172 MB, small 564 MB.

## large-v3-turbo

| batch_size | stable_before MB | peak MB | wall_s | RTF |
|---|---|---|---|---|
| 2 | 3363 | 3893 | 106.6 | 0.013 |
| 4 | 3371 | 4341 | 86.2 | 0.011 |
| 8 | 3371 | 5269 | 75.3 | 0.009 |
| 12 | 3371 | 6197 | 72.3 | 0.009 |
| 16 | 3371 | 7125 | 73.5 | 0.009 |
| 24 | 3371 | 8981 | 72.4 | 0.009 |
| 32 | 3371 | 10837 | 71.2 | 0.009 |

## medium

| batch_size | stable_before MB | peak MB | wall_s | RTF |
|---|---|---|---|---|
| 2 | 3203 | 3829 | 209.4 | 0.026 |
| 4 | 3211 | 4181 | 142.6 | 0.018 |
| 8 | 3211 | 5045 | 106.7 | 0.013 |
| 12 | 3211 | 5973 | 97.8 | 0.012 |
| 16 | 3211 | 6869 | 89.2 | 0.011 |
| 24 | 3211 | 8629 | 84.0 | 0.011 |
| 32 | 3211 | 10389 | 83.8 | 0.011 |

## small

| batch_size | stable_before MB | peak MB | wall_s | RTF |
|---|---|---|---|---|
| 2 | 2595 | 2933 | 134.1 | 0.017 |
| 4 | 2603 | 3221 | 92.4 | 0.011 |
| 8 | 2603 | 3797 | 70.0 | 0.009 |
| 12 | 2603 | 4341 | 64.1 | 0.008 |
| 16 | 2603 | 4885 | 59.8 | 0.007 |
| 24 | 2603 | 6005 | 57.8 | 0.007 |
| 32 | 2603 | 7157 | 57.2 | 0.007 |

## Throughput plateau

| Model | Plateau batch | RTF at plateau | RTF at batch 2 |
|---|---|---|---|
| large-v3-turbo | 8 | 0.009 | 0.013 |
| medium | 24 | 0.011 | 0.026 |
| small | 24 | 0.007 | 0.017 |
