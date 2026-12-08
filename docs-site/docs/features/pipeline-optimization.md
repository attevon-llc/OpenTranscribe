---
title: Pipeline Optimization
description: Deep technical details on transcription and diarization performance engineering
---

# Pipeline Optimization

OpenTranscribe invests heavily in pipeline performance engineering. This page documents the optimizations that make the transcription pipeline fast and memory-efficient, including upstream contributions to WhisperX and ongoing work on PyAnnote diarization speed.

:::warning Historical page: the v0.4 to v0.7 Python pipeline
Everything below describes the Python pipeline of v0.4.0 to v0.6.x (WhisperX, faster-whisper, in-process PyAnnote). v0.7.0 replaced it with the Rust engine, which has none of these components; the figures here are the baseline it is compared against, not the engine's performance. For the current design see [Engine](../operations/engine-preview.md) and [Hardware requirements](../installation/hardware-requirements.md).
:::

:::note Historical performance record
This page records how the **local GPU path** (the built-in Whisper model with speakers detected on this server) was made fast, with the benchmarks measured at the time. It is not a description of every pipeline. Today each file follows a plan decided before processing starts: transcription and speaker detection are chosen separately and may run on this server or with a cloud provider, and voiceprints are always computed on this server. See [Speaker Diarization](./speaker-diarization.md#where-speakers-are-detected) and [Deployment variants](../installation/deployment-variants.md#which-combinations-are-valid).

The current pipeline has **no WAV2VEC2 forced-alignment step**. Where WAV2VEC2 alignment appears below, it describes the old WhisperX baseline that was removed. (A separate Wav2Vec2-based classifier is still used for speaker gender/age attributes; it does not do alignment.)
:::

## Native Pipeline Architecture

OpenTranscribe v0.4.0 replaced the legacy WhisperX pipeline with a **native pipeline** built directly on faster-whisper's `BatchedInferencePipeline` and PyAnnote v4's speaker diarization API. (Since v0.5.0 the default engine for speaker detection on this server is the diar-native sidecar, a reimplementation of the same PyAnnote community-1 pipeline; in-process PyAnnote remains as the fallback.) This eliminates several architectural bottlenecks. The diagram shows the local GPU path:

```mermaid
flowchart TD
    Audio["Audio Input (decode_audio)"] --> Transcribe

    subgraph Transcribe["Transcription (GPU)"]
        VAD["Silero VAD\n(built into faster-whisper)"] --> Batch["BatchedInferencePipeline\nword_timestamps=True"]
    end

    Transcribe -->|"Release transcriber VRAM"| Diarize

    subgraph Diarize["Diarization (GPU)"]
        Seg["SincNet Segmentation"] --> Embed["WeSpeaker Embedding\nExtraction"]
        Embed --> Cluster["Agglomerative\nClustering (CPU)"]
    end

    Diarize --> Assign["Speaker Assignment\n(interval tree + NumPy)"]
    Assign --> Dedup["Segment Deduplication\n(vectorized)"]
    Dedup --> Result["Final Transcript"]
```

### Why We Replaced WhisperX

WhisperX was the original transcription backend but had three constraints that limited performance:

1. **WAV2VEC2 alignment bottleneck**: The forced alignment step took 389 seconds (55% of total processing time) for a 3-hour file, processing segments sequentially with 300+ separate CUDA kernel launches. Native word timestamps via cross-attention DTW eliminate this step entirely.

2. **No batched word timestamps**: WhisperX hardcodes `word_timestamps=False` in its batched pipeline (`asr.py` lines 370-372). You had to choose batched speed OR word timestamps -- not both.

3. **Monkey-patching for PyAnnote v4**: PyAnnote v4 API changes required a 465-line compatibility layer (`pyannote_compat.py`) that monkey-patched WhisperX's diarization internals. The native pipeline calls PyAnnote v4 directly.

### Benchmark Results

All benchmarks use a 3.3-hour podcast (11,893 seconds) on an NVIDIA RTX A6000 (49GB VRAM):

| Configuration | Total Time | Transcription | Alignment | Diarization | Speaker Assign |
|---------------|-----------|---------------|-----------|-------------|----------------|
| Old baseline (WhisperX + WAV2VEC2) | **706s** | 75s | 389s | 194s | 10.2s |
| WhisperX batched, alignment OFF | **304s** | 76s | skipped | 198s | 0.04s |
| **Native pipeline (production)** | **332s** | 105s | N/A | 192s | 0.5s |

The native pipeline is **2.1x faster** than the old baseline while maintaining 95.2% speaker assignment accuracy (vs ~96% with WAV2VEC2 alignment -- a negligible difference for multi-second diarization segments).

### Sequential VRAM Management

On the local GPU path, the pipeline loads models sequentially to minimize peak VRAM:

1. Load transcription model (~3-4 GB)
2. Run transcription
3. **Release transcription model VRAM**
4. Load diarization model
5. Run diarization
6. Release diarization model

Loading one model at a time keeps the transcription and diarization working sets from peaking together; the measured diarization peaks are in the patch table below, and the engine's admission budget (`engine/crates/ot-engine-core/src/admission.rs`, sized per GPU in `engine/config/profiles/`) decides how much audio may be in flight at once. The engine keeps its models resident between jobs, so no per-file model loading is paid.

## 273x Faster Speaker Assignment (Upstream WhisperX PR)

The most dramatic single optimization was replacing WhisperX's `assign_word_speakers()` function. The original implementation used an **O(n) linear scan** per word to find the matching diarization segment:

```python
# WhisperX original: O(n*m) where n=words, m=diarization segments
for word in words:
    for segment in diarization_segments:
        if segment.start <= word.start <= segment.end:
            word.speaker = segment.speaker
            break
```

The replacement measured below (and contributed upstream) used an **interval tree** for O(log n) lookups combined with **NumPy vectorized operations** for batch processing. The code that ships today goes further: it computes a words-by-turns overlap matrix with NumPy broadcasting, in chunks to bound memory, and gives each word the speaker with the most overlap (a word that overlaps no turn takes the nearest turn's speaker).

### Results

| Metric | WhisperX Original | OpenTranscribe | Speedup |
|--------|------------------|----------------|---------|
| 150 segments, 1,349 words | 10.2 seconds | 0.037 seconds | **273x** |
| Algorithm complexity | O(n * m) per word | O(n log m) total | -- |

This optimization was contributed upstream as a pull request to the WhisperX repository. The implementation is in `backend/app/transcription/speaker_assigner.py` (`assign_speakers`). It is now the single place speaker turns are merged into text for every detector (this server's engine, pyannote.ai, or a cloud provider's speakers): per word when the transcription model returns word timestamps, per segment when it returns segment timing only.

### Vectorized Segment Deduplication

The transcription pipeline produces both coarse VAD-chunked segments and fine-grained subsegments for the same time ranges. The deduplication module (`backend/app/transcription/segment_dedup.py`) handles this using vectorized NumPy operations:

1. NLTK punkt sentence splitting (takes over the sentence splitting the removed WAV2VEC2 alignment step used to provide)
2. Containment detection -- removes coarse "parent" segments covered by finer children
3. Exact text duplicate removal
4. Time+text overlap merging

**Performance**: Under 0.2 seconds for 3,000+ segments. Quality: 99.5% match to the old WAV2VEC2-aligned baseline (measured when alignment was removed).

## GPU Optimization Patches for PyAnnote

These patches applied to the **in-process PyAnnote engine** of v0.6.x only (the Rust engine is a separate implementation). They target GPU utilization in diarization, which accounts for 50-60% of total processing time in the benchmark above.

### The Problem

PyAnnote's speaker diarization has three GPU-intensive sub-stages:

1. **Segmentation** -- SincNet + LSTM sliding window over audio (~10-15s for 1 hour)
2. **Embedding extraction** -- WeSpeaker ResNet34 forward pass per chunk-speaker pair (~40-50s for 1 hour)
3. **Clustering** -- Agglomerative clustering on CPU (~5-10s)

The embedding extraction stage dominates because it runs one GPU forward pass per chunk-speaker pair. For a 4.7-hour file with 8 speakers, that means approximately **850,000 individual CUDA kernel launches** with the default `embedding_batch_size=1`.

### Patch 1: Increase `embedding_batch_size` (applied, pinned at 16)

PyAnnote defaults `embedding_batch_size=1`, meaning each chunk-speaker pair gets its own GPU forward pass. The measurement below compares the default with a batch of 32; OpenTranscribe pins 16 (`DIARIZATION_EMBEDDING_BATCH_SIZE` overrides it).

| `embedding_batch_size` | Kernel Launches (4.7h/8 speakers) | Reduction |
|------------------------|-----------------------------------|-----------|
| 1 (default) | ~850,000 | Baseline |
| 32 | ~26,500 | 32x fewer |

**Impact**: Processing speed is unchanged (within run-to-run variation), but VRAM behavior becomes **predictable and consistent** -- critical for concurrent task scheduling.

### Patch 2: `torch.cuda.empty_cache()` Between Sub-stages (measured upstream patch; not in OpenTranscribe)

Between segmentation and embedding extraction, PyTorch's caching allocator holds freed GPU memory. The tested patch inserted `torch.cuda.empty_cache()` calls between sub-stages. OpenTranscribe itself calls `empty_cache()` once after the diarization run, before it releases its GPU reservation.

```python
segmentations = self.get_segmentations(file, hook=hook)  # GPU stage 1
torch.cuda.empty_cache()  # Release cached memory
embeddings = self.get_embeddings(file, ...)               # GPU stage 2
torch.cuda.empty_cache()  # Release cached memory
hard_clusters, _, centroids = self.clustering(...)        # CPU stage 3
```

**Impact**: Negligible speed overhead (~1-5ms per call). Reduces peak VRAM for long multi-speaker files.

### Patch Results: VRAM Predictability

Combined testing of Patches 1 and 2 on an RTX A6000 (the VRAM figures are device peaks and include the PyTorch caching allocator, so they are far above the model working sets) across 5 test files (0.5h to 4.7h):

**VRAM (Device Peak)**:

| Duration | Speakers | Stock Peak | Patched Peak | Change |
|----------|----------|------------|--------------|--------|
| 0.5h | 5 | 2,991 MB | 14,634 MB | * |
| 1.0h | 5 | 19,517 MB | 14,634 MB | **-25%** |
| 2.2h | 3 | 11,309 MB | 14,634 MB | * |
| 3.2h | 3 | 2,993 MB | 2,993 MB | 0% |
| 4.7h | 8 | 25,770 MB | 14,634 MB | **-43%** |

*Stock VRAM readings vary wildly (2,991-25,770 MB) due to PyTorch caching allocator timing. The patched version shows **consistent ~14,634 MB** regardless of duration -- the key improvement for concurrent scheduling.*

**Processing Speed**: Unchanged (within +/-5% run-to-run variation).

**Result Accuracy**: Speaker counts identical in all cases. Small segment count differences (2 of 5 files) are due to PyAnnote's inherent non-determinism in VBx clustering, not the patches.

The patches and their batch-size settings belong to the v0.6.x Python pyannote path, which v0.7.0 replaced with the Rust diarizer (`engine/crates/ot-engine-diar`).
Further ideas such as pinned-memory transfers and DataLoader prefetching are not implemented.

## Warm Model Caching

The engine process keeps AI models loaded in GPU memory between jobs (it replaced the v0.6.x Python `ModelManager` singleton), so only the first job after a start pays the load.

| Scenario | Model Loading Overhead (2,500 files) |
|----------|--------------------------------------|
| Without cache (load/unload per file) | 2,500 x 15s = **10.4 hours** |
| With warm cache (first file only) | 15s + 2,500 x ~0s = **15 seconds** |

For batch imports, this saves approximately 10 hours of idle GPU time spent loading and unloading models.

## Hardware Auto-Detection

The engine selects its settings from the GPU profile in `engine/config/profiles/` (kernel tier, VRAM budget, headroom) on top of `engine/config/defaults.toml`:

| Parameter | How It Is Set |
|-----------|---------------|
| Kernel tier | Based on CUDA compute capability (`sm75` to `sm120`) |
| VRAM budget and headroom | Per-GPU profile; a card without one gets a provisional profile derived from its memory and SM count |
| Batch classes | Per-model `batching` tables in `defaults.toml` |

No manual tuning required for most deployments. See the [Performance Tuning](../operations/performance-tuning.md) guide for manual overrides.

## Related Documentation

- [Transcription Engine](./transcription.md) -- Pipeline architecture and model selection
- [Speaker Diarization](./speaker-diarization.md) -- Diarization algorithms and speaker matching
- [Performance Tuning](../operations/performance-tuning.md) -- Operational tuning for all subsystems
- [Multi-GPU Scaling](../configuration/multi-gpu-scaling.md) -- Parallel GPU worker configuration
