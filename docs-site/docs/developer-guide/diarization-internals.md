---
title: Diarization internals
description: Why the diarization pipeline clusters speakers the way it does, the cosine thresholds it uses, and how the embedding and gender models were chosen
---

Background for contributors. For what speaker detection does and how to configure it, see
[Speaker diarization](../features/speaker-diarization.md).

## Design decisions

### Why Agglomerative Hierarchical Clustering (AHC)?

The pyannote community-1 pipeline, which the engine reimplements in Rust (`engine/crates/ot-engine-diar`), groups speaker embeddings by agglomerative clustering (sklearn's `AgglomerativeClustering` in the original Python). This was chosen over several alternatives after evaluating tradeoffs across accuracy, scalability, and operational characteristics ([#144](https://github.com/attevon-llc/OpenTranscribe/issues/144)):

| Algorithm | K Required? | Handles Outliers? | Incremental? | Complexity | Verdict |
|-----------|------------|-------------------|-------------|------------|---------|
| **AHC (chosen)** | No (threshold-based) | No | No | O(n^2 log n) | Best for per-file diarization with unknown speaker count |
| K-Means | Yes | No | Limited | O(nKI) | Requires knowing speaker count in advance -- unusable for diarization |
| Spectral | Yes (or auto-tune) | No | No | O(n^3) | Cubic complexity prohibitive for long files; used internally by PyAnnote for refinement |
| DBSCAN | No (needs epsilon) | Yes | No | O(n log n) | Good for cross-file batch clustering but epsilon tuning is fragile for variable-quality audio |
| HDBSCAN | No | Yes (noise points) | No | O(n log n) | Best for periodic batch re-clustering across files; overkill for single-file diarization |

AHC with a cosine similarity distance threshold is the standard approach in speaker diarization research because it does not require pre-specifying the number of speakers (K). Instead, it merges clusters until the inter-cluster distance exceeds a tuned threshold. This matches the real-world scenario where the number of speakers in a recording is unknown. NVIDIA NeMo's speaker verification pipeline uses a similar cosine similarity threshold of 0.7 as a reference point.

For cross-file speaker management at scale, OpenTranscribe uses a hybrid approach: real-time kNN assignment via OpenSearch HNSW (O(log n) per speaker) for immediate cluster routing, with periodic HDBSCAN batch re-clustering to discover groups missed by incremental assignment.

### Cosine Similarity Thresholds

Speaker matching thresholds were calibrated against industry benchmarks from Pindrop (5B+ calls processed), NVIDIA NeMo, and internal testing:

| Threshold | Action | Rationale |
|-----------|--------|-----------|
| >= 0.75 | Auto-accept: the matching profile's name is applied | Matches OpenTranscribe's `SPEAKER_CONFIDENCE_HIGH`; conservative to prevent false merges |
| 0.65 - 0.75 | Cluster formation | Follows WeSpeaker's UMAP + HDBSCAN recipe threshold; groups likely-same speakers |
| 0.50 - 0.65 | Weak suggestion | Presented as option but not auto-applied |
| < 0.50 | Different speakers | Industry standard cutoff |

The conservative auto-accept threshold (0.75) was chosen specifically to prevent false positive merges, which are harder to recover from than missed matches. Profile coherence monitoring flags profiles where constituent embeddings have minimum pairwise similarity below 0.60, indicating a potential false merge.

### Why 256-Dimensional WeSpeaker Embeddings

pyannote 4 switched from the 512-dimensional pyannote/embedding model (v3) to 256-dimensional WeSpeaker ResNet34-LM embeddings. This was not simply a version bump -- it reflects a deliberate accuracy-performance tradeoff:

- **Accuracy**: WeSpeaker ResNet34-LM achieves state-of-the-art results on VoxCeleb benchmarks. The 256-dim space is half the size of the legacy 512-dim one while keeping state-of-the-art accuracy.
- **Speed**: smaller vectors make every comparison cheaper. (The separate 273x figure elsewhere on this page is about merging speaker turns onto words, not about embeddings.)
- **Storage**: 256-dim vectors are 50% smaller than the 512-dim embeddings used by the legacy pyannote/embedding model. At scale (30,000 speakers), the full OpenSearch index remains under 32MB.
- **L2-normalization**: All embeddings are L2-normalized before storage, which means cosine similarity reduces to a simple dot product -- enabling efficient HNSW search in OpenSearch.

The 512-dim pyannote/embedding vectors lived in the `speakers_v3` index of earlier releases. The 0.7.0 voiceprint upgrade re-computes every voiceprint into `speakers_v5` and deletes the old indices (see [Speaker diarization](../features/speaker-diarization.md)).

### Gender Classification Model Selection

Speaker attribute detection uses the `prithivMLmods/Wav2Vec2-Gender-Age-Classification` model ([#141](https://github.com/attevon-llc/OpenTranscribe/issues/141)). It classifies voice attributes only; it plays no part in word timing or alignment. This model was selected based on three criteria:

1. **Apache 2.0 licensing**: Unlike many voice classification models that use restrictive research-only licenses, this model's Apache 2.0 license permits commercial and production use without legal risk. This was a hard requirement for OpenTranscribe's open-source distribution.
2. **Language independence**: The model analyzes acoustic features (pitch, formant frequencies, timbre) rather than linguistic content, so it works across all 100+ supported transcription languages without retraining.
3. **Lightweight inference**: Runs on CPU (~1-3 seconds per speaker) as a separate Celery task on the `cpu` queue, so it never blocks GPU resources needed for transcription and diarization.

### Gender-Informed Cluster Validation

Predicted gender is used as a validation signal for speaker clusters, not as a primary clustering feature. When a speaker cluster contains members with conflicting gender predictions, the system applies a cross-gender penalty:

- **Same predicted gender**: Standard cosine similarity threshold (0.65) for cluster membership.
- **Cross-gender assignment**: Requires a higher similarity threshold to join the cluster, reducing false merges between speakers of different genders who happen to have similar acoustic profiles.
- **Minority-gender members**: If a cluster has a dominant gender prediction (e.g., 8 male, 1 female), the minority member is flagged for manual review as a potential mis-assignment.

This approach improves cluster purity without over-relying on gender prediction accuracy, which can be unreliable for children, whispered speech, or heavily processed audio.
