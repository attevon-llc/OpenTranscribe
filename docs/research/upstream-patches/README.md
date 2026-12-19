# PyAnnote v4 GPU optimization patches

Historical (v0.6.x): these patches targeted the Python pyannote pipeline, removed in v0.7.0. They are
kept as a record only. Benchmarked on an NVIDIA RTX A6000 (48 GB) and a Mac Studio M2 Max (32 GB).

| Device | Overall speedup | Embedding stage speedup | Memory | Accuracy |
|---|---|---|---|---|
| CUDA (RTX A6000) | 1.28x (718 s to 563 s across 5 files, 0.5 h to 4.7 h) | 1.44x | VRAM 7-17 GB down to a constant 5.6 GB (66-68 % less) | speakers +/-1, segments +/-1.8 % |
| MPS (M2 Max) | 1.17x (47.7 s to 40.8 s, 5 runs) | 1.21x | MPS-native FFT 4.46x faster than the CPU fallback at batch 32 | speakers match, segments +/-0.5 % |
| All devices | | | CPU RAM for long files 58.8 GB down to 39 MB (115x) | |

| Patch | Change |
|---|---|
| `01-inference-pinned-memory.patch` | pinned memory and non-blocking transfers for segmentation |
| `02-speaker-diarization-gpu-optimization.patch` | vectorized chunk extraction, memory-safe batching, adaptive batch size, TF32, CUDA stream prefetch |
| `03-speaker-verification-pinned-memory.patch` | pinned memory and non-blocking transfers for the embedding forward pass |

The phase notes beside this file hold the per-phase measurements.
