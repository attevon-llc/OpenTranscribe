# v0.8.0: speaker clustering in Rust, the speaker bank, and later-milestone speed work to pull in

- **Date:** 2026-12-05. Planning pass only: no code, no build, no GPU run, no commit, no change to
  any GitHub issue or milestone. A fresh implementation agent can execute each lane in §A.7 from
  this file plus the files it names.
- **Replaces in part:** lane **RF-C** and the clustering half of **RF-R5** in
  `docs/design/v080_rust_full_pipeline_plan.md` ([FP] §7.3, §3.1 rows 16–17, §3.4 `Cluster`, §5.2
  set **CLU**). What replaces what: §A.8. Everything else in [FP] stands.
- **Cited, not repeated:** [FP] `v080_rust_full_pipeline_plan.md` (lane rules §7.0, legs §5.3, VRAM
  §6, owner answers §10.1) · [COV] `v080_rust_model_coverage_plan.md` (inventory rows 6, 7, 22–24)
  · [M0] `v080_open_issues_and_m0_schedule.md` (host rules §1, baseline-3 §4, I12) · [TR]
  `v080_tracker.md` (model and effort policy) · [W1] `v080_opt_wave1_plan.md` (F4, F5, §7) · [W3]
  `v080_opt_wave3_plan.md` (L3-I2) · [WE] `v080_opt_waveE_plan.md` · [W4]
  `v080_opt_wave4_plan.md` (L4-C, L4-G) · [W2] `v080_opt_wave2_plan.md` (L2-F, the Python engine
  client) · [W5] `v080_opt_wave5_wave6_plan.md` · [CR] `v080_cleanroom_engine_design.md` (X7) ·
  [UP] `v080_upstream_proposals.md`.
- **Evidence tags:** **[M]** measured or inspected by this pass on this host · **[S]** read in
  source at the path given · **[E]** estimate · **[U]** not verified, with who verifies it.

---

## 0. Summary

1. **Two clusterings, two answers.** *Within-file* diarization clustering (which chunks of one
   recording are the same voice) already runs in Rust inside speakrs and is the same algorithm
   v0.7.0's default engine ran; it **stays in speakrs, on the CPU**, and this plan adds proof,
   speaker-count hints and one correctness check. *Cross-file* clustering (which speakers of
   different recordings are the same person) is Python (torch + scipy) today; it **moves to the
   engine** as a new CPU crate `ot-cluster` plus a `Cluster` RPC, with a GPU kernel only for the
   pairwise-similarity pass.
2. **Algorithms do not change at the first gate.** Within-file: pyannote community-1's recipe
   (centroid-linkage AHC at Euclidean 0.6 → PLDA → VBx with Fa 0.07, Fb 0.8 → constrained
   assignment). Cross-file: complete-linkage AHC at raw cosine 0.75 per tenant partition. Parity
   with v0.7.0 is gate one; any threshold or linkage change is a later, measured owner decision.
3. **What is new in the design:** (a) cross-file clustering computed as *connected components of
   the threshold graph, then dense complete linkage per component*, which gives exactly the flat
   clusters of the v0.7.0 function without an N×N matrix, so it scales past the ~20k speakers
   where v0.7.0 runs out of memory; (b) every similarity decided in f64, so CPU, GPU and any tile
   size give the same partition; (c) speaker-count hints honoured in the Rust path (v0.7.0's
   native engine ignored them; only PyAnnote, which v0.8.0 deletes, honoured them); (d) one
   finding to settle with real data: speakrs' flat-cluster cut is not scipy's rule when centroid
   linkage produces inversions (§A.3.3).
4. **The speaker bank (§A.4, lane RC-0) comes first.** Embeddings, reference labels and v0.7.0's
   diarization outputs for the labelled voice sets are computed **once**, stored as safetensors
   plus JSONL under the main checkout's `benchmark/speaker_bank/`, pinned by a committed sha256
   manifest, keyed so a new model or producer adds a key set and never overwrites one. Every
   clustering lane and leg reads the bank; nothing re-runs v0.7.0 or re-derives labels.
5. **Seven lanes** (RC-0 … RC-6), **five short legs** (BK-1, BK-2, C-1, C-2, C-3) and one
   one-time full export (BK-3), sequenced into [FP]'s waves F0–F4 (§A.7, §A.8). Small sets first: three whole files for within-file
   (baseline-3) and eight AMI test meetings with recurring participants for cross-file.
6. **Part B:** of the 39 open issues in later milestones or unmilestoned, pull in **#624** and
   **#882** whole, **#1384** whole, and **parts of #1055 and #1385**; leave the rest (§B).
7. **Eight owner decisions** (CD-1 … CD-8, §C), each with a recommendation; none blocks RC-0.

---

# Part A: speaker clustering

## A.1 Current-state map

### A.1.1 Within-file (diarization) clustering

| Engine | Where it runs | Clustering code | Numerics | Hints (num/min/max speakers) |
|---|---|---|---|---|
| **v0.7.0 default: diar-native sidecar** (`docker-compose.diar-native.yml`; `backend/app/transcription/diarizer_native.py`) | Rust, out of process; speakrs **0.5.0** vendored and patched (`/mnt/nvm/repos/diar-native/vendor/speakrs`, `Cargo.toml:26`), ONNX Runtime for the two nets | `vendor/speakrs/src/clustering/{ahc,plda,vbx}.rs`: L2-normalise → condensed Euclidean → `kodama::linkage(Method::Centroid)` → flat cut at 0.6 → PLDA (128-d) → VBx → weighted centroids → constrained assignment [S] | AHC f32; PLDA and VBx f64 | ignored with a warning (`diarizer_native.py:553`; issue #572 blocker 3; diar-native#15 D1) [S] |
| **v0.7.0 failover: in-process PyAnnote fork** (`pyannote_audio-4.0.5.dev18+ge3924b4fc` in `backend/venv`; the de-facto engine under `gpu-scale`/`gpu-split`, #572) | Python, torch | `pyannote/audio/pipelines/clustering.py` `VBxClustering.__call__` (lines 939–1050): `filter_embeddings` → normalise → `scipy linkage(method="centroid")` on a (GPU-computed) condensed pdist → `fcluster(threshold, "distance")` → `self.plda` → `cluster_vbx(Fa, Fb, maxIters=20)` → keep `sp > 1e-7` → **KMeans when the count violates num/min/max** (lines 1004–1024) → `cdist` → `constrained_argmax` [S] | scipy linkage in f64; VBx numpy f64 | **honoured** (KMeans, `n_init=3, random_state=42`) |
| **v0.8.0 engine: speakrs 0.8.1 native CUDA** through `ot-engine-diar` | Rust, in the engine. GPU half `run_inference_only` on the runner thread, CPU half `speakrs::pipeline::post_inference` on the CPU pool (`engine/crates/ot-engine-diar/src/speakrs_backend.rs:76-93, 188-200`; [W1] F5) [S] | `/mnt/nvm/repos/speakrs` @ `f359ab1`: `src/pipeline/clustering.rs:19-160` (training set, AHC, PLDA, VBx, keep `pi > 1e-7`, weighted centroids, assignment), `src/clustering/ahc.rs:43-71` (`kodama`, `Method::Centroid`, f32), `src/clustering/vbx.rs:65-75` (Fa 0.07, Fb 0.8, 20 iterations, epsilon 1e-4, smoothed init 7.0), `src/clustering/plda.rs:9-21` (f64) [S] | AHC f32 with a cancellation guard (`ahc.rs:131-146`); PLDA, VBx and centroid sums f64 (`pipeline/types/speakers.rs:44`) | **none** ([CR] X7; `ot-engine-diar/src/types.rs:128-129` "logged and ignored"; the proto already carries the three fields, `engine.proto:273-277`) [S] |

Facts that fix the design:

- The recipe's parameters are pyannote's, not ours: `speaker-diarization-community-1@3533c8cf`
  `config.yaml` sets `clustering: VBxClustering`, `threshold: 0.6`, `Fa: 0.07`, `Fb: 0.8`,
  `embedding_exclude_overlap: true` [M: cached under `models/huggingface/hub/`].
- speakrs' clustering modules are `pub(crate)` (`src/lib.rs:499`, `src/clustering.rs`); the only
  public entry is `pipeline::post_inference(artifacts, config, &plda)`, and
  `InferenceArtifacts`' fields and constructor are `pub(in crate::pipeline)`
  (`src/pipeline/types/data.rs:154-170`). `DiarizationResult` exposes `segmentations`,
  `embeddings`, `hard_clusters` and `speaker_centroids()` publicly (`data.rs:274-291`,
  `speakers.rs:35`) [S]. So an outside crate can read results but cannot cluster stored
  artifacts or change the clustering without a speakrs change.
- Problem size. The training set is one row per (chunk, local speaker) that passes the
  clean-frame filter. Measured upstream of us: **N = 10,023** rows for a 4.7 h, 8-speaker file,
  scipy centroid linkage ≈ 12 s at that N, and a torch GPU Lance–Williams port was *slower*
  (14.2 s on an A6000) (`pyannote/audio/pipelines/clustering.py:190-192, 245-252`) [S]; the
  diar-native patch note records 64.5 s at N = 21k for the scalar distance loop before the
  blocked Gram form (`vendor/speakrs/src/clustering/ahc.rs:52-55`) [S]. A 2-hour meeting at a
  1 s step is 7,200 chunks × 3 local speakers = 21,600 slots at most; scaling the measured row
  count by duration gives **≈ 4,300 training rows [E]**, i.e. a condensed f32 matrix of ≈ 37 MB
  (N = 10k: 200 MB; the 21.6k ceiling: 933 MB).

### A.1.2 Cross-file clustering and matching

| Step | Today | Code | Space and threshold |
|---|---|---|---|
| Per-speaker voiceprint of a file | the diarizer's own L2-normalised 256-d centroid, or the `Embed` window rule (repeat-fill under 10 s, even 10 s tiles above, mean of unit vectors) | `tasks/transcription/embeddings.py:29-100, 254-360`; `ot-engine-diar/src/embed.rs` (port of `native_embedding_client.fit_to_window`) [S] | raw vectors, cosine |
| Upload-time placement | OpenSearch kNN of the new speaker against **cluster centroids**, join the best above the bar, else a singleton cluster; cross-gender joins need a higher bar; centroid recomputed as a weighted mean (verified members ×2) | `clustering/assignment.py:27-160`, `opensearch_service/clusters.py:136-190`, `clustering/centroids.py:83-190` [S] | raw cosine 0.75 (`thresholds.py:5`), cross-gender 0.85; converted with `utils/cosine_space.py` at the OpenSearch boundary |
| Profile and speaker matching | OpenSearch kNN (HNSW, `cosinesimil`, `ef_construction 128`, `m 24`) against profiles and other speakers; bands HIGH 0.75 / MEDIUM 0.50 | `opensearch_service/{matching,profiles}.py`, `speaker_matching/*`, `indices.py:70-75`, `core/constants.py:36-38` [S] | raw cosine after conversion |
| **Re-cluster All** (`batch_recluster`) | Phase 1 group by verified profile; **Phase 2**: unlabeled speakers per tenant partition → full cosine matrix → **scipy `linkage(method="complete")`** → `fcluster(t = 1 − threshold, "distance")`; then cannot-link and gender evictions, cluster records, Phase 2.5 singleton → profile-cluster kNN, separation scores | `clustering/recluster.py:183-317`, `clustering/similarity.py:33-161, 247-295`, `clustering/recluster_groups.py`, `recluster_profiles.py` [S] | cosine distance `1 − cos`, cut at 0.25 |
| Phase 2 matrix | **FP16 torch GEMM on `cuda:0` when n ≥ 500**, FP32 on the CPU below; the full N×N f32 similarity, then an N×N distance, then scipy's f64 condensed copy | `similarity.py:66-135`, `core/queues.py:122-138` (`SPEAKER_CLUSTERING_GPU_MIN_SPEAKERS = 500`) [S] | — |
| Pairwise similarity helper | torch cosine on two vectors | `services/similarity_service.py:35-60` [S] | — |
| Live lookup (planned) | GPU-resident index + `topk` kernel | [W4] L4-G; `ot-engine-gpu/src/topk.rs`, area `topk` built [S] | bands as batch |

Facts that fix the design:

- Only one clustering algorithm exists in `backend/app`: complete-linkage AHC in
  `similarity.py` (`rg` finds no HDBSCAN, spectral, DBSCAN or KMeans there) [M].
- v0.7.0's Phase 2 is **not one function of its input**: below 500 speakers it compares FP32
  similarities, at 500 and above FP16 ones (about 1e-3 of error against a 0.75 bar), and the row
  order is the OpenSearch scroll order of `iter_speaker_embeddings`, so tie-breaks can move
  between runs [S: `similarity.py:66-73, 218-223`].
- v0.7.0's Phase 2 memory is ≈ `8·N² + 8·N²/2` bytes at peak (two f32 squares, one f64
  condensed): ≈ 4.8 GB at 20k speakers, 30 GB at 50k [E from the code]. Its docstring plans for
  15k. A per-tenant partition of an organization library (100k files × 5 speakers) cannot be
  re-clustered at all today.
- The upload-time path (nearest *centroid* ≥ 0.75) and the batch path (*complete* linkage:
  every pair ≥ 0.75) are different rules with the same number. v0.8.0 keeps both as they are
  (parity first); the bank makes the difference measurable (§A.5.2 row X-4).

### A.1.3 Similarity spaces in play (name the space at every call site)

| Space | Definition | Used by | Rule |
|---|---|---|---|
| raw cosine | `a·b / (‖a‖‖b‖)`, [−1, 1] | every app threshold (0.75, 0.85, 0.70, 0.50), the engine | the **only** space the `Cluster` contract speaks |
| OpenSearch `cosinesimil` score | `(1 + cos) / 2`, [0, 1] | `_score` read, `min_score` written | convert with `utils/cosine_space.py` both ways (issue #674); the engine never sees it |
| cosine distance | `1 − cos`, [0, 2] | cross-file linkage heights | internal to `ot-cluster` |
| chord (Euclidean on unit vectors) | `sqrt(2 − 2·cos)` | within-file AHC; **0.6 here means cos ≈ 0.82** | internal to speakrs; never compared with a cosine threshold |

---

## A.2 Standards and primary sources the design follows

- **pyannote community-1** is the reference for within-file: the pipeline config above; the
  pipeline description in Bredin, *pyannote.audio 2.1 speaker diarization pipeline: principle,
  benchmark, and recipe* (Interspeech 2023); the powerset segmentation in Plaquet and Bredin,
  *Powerset multi-class cross entropy loss for neural speaker diarization* (Interspeech 2023);
  source `pyannote/audio/pipelines/clustering.py` (the fork in `backend/venv`).
- **VBx**: Landini, Profant, Diez, Burget, *Bayesian HMM clustering of x-vector sequences (VBx)
  in speaker diarization: theory, implementation and analysis on standard tasks*, Computer
  Speech & Language 71 (2022), arXiv:2012.14952; reference code BUTSpeechFIT/VBx. AHC is its
  initialisation, PLDA its feature space. **PLDA**: Ioffe, *Probabilistic Linear Discriminant
  Analysis* (ECCV 2006).
- **Agglomerative clustering algorithms**: Müllner, *Modern hierarchical, agglomerative
  clustering algorithms* (arXiv:1109.2378). `kodama` 0.3.0 implements them (README: "heavily
  based on the work of Daniel Müllner"; `src/lib.rs:586-600`: MST for single, nearest-neighbour
  chain for complete/average/weighted/Ward, the generic algorithm for centroid/median) [S:
  `~/.cargo/registry/.../kodama-0.3.0`]. scipy's `linkage` and `fcluster` documentation define
  the oracle's semantics.
- **Complete linkage for linking speakers across recordings** is established practice, not a
  local habit: Ghaemmaghami, Dean, Sridharan, van Leeuwen, *A study of speaker clustering for
  speaker attribution in large telephone conversation datasets*, Computer Speech & Language
  (2016), and the same group's ICASSP 2012 paper, report complete linkage ahead of single
  linkage and of retraining-based agglomeration for the linking stage. It bounds a cluster's
  worst pair, which is the property the app's comment asks of it (`thresholds.py:4`).
- **Spectral clustering and HDBSCAN** are not used by v0.7.0 and are not introduced: spectral
  needs the speaker count or an eigengap heuristic and an N×N eigendecomposition; HDBSCAN's
  density notion needs several observations per identity, and most identities in a library
  have one to a few. Either would be an unmeasured departure from the parity gate.
- **Metrics**: DER and JER as scored by `scripts/score_diar_parity.py` (pyannote.metrics; JER
  from the DIHARD II evaluation plan); B-cubed precision and recall (Bagga and Baldwin 1998;
  Amigó et al., *A comparison of extrinsic clustering evaluation metrics based on formal
  constraints*, Information Retrieval 2009); purity and coverage as pyannote.metrics defines
  them; adjusted Rand index (scikit-learn 1.9.1, already in `backend/venv`).

---

## A.3 End-state design

### A.3.1 Within-file: stay in speakrs, on the CPU

**Decision (CD-1).** Keep `speakrs::pipeline::post_inference` as the one implementation. Reasons:
it is the community-1 recipe, checked against pyannote fixtures upstream
(`fixtures/pipeline_*.npy`, `ahc.rs` test `cluster_matches_python_fixture`); it is the same code
lineage as v0.7.0's default engine (0.5.0 → 0.8.1: the AHC differs only in checked config and
the upstreamed blocked distance, `diff` of the two `ahc.rs` files [M]); a second copy in our tree
would break "never two paths" and "never hand-roll what a library does".

**GPU or CPU.** CPU. The distance matrix is ≈ 37 MB of f32 for a 2-hour meeting and already
computed as blocked Gram products on scoped threads; the linkage is a sequential,
data-dependent merge loop, and the one measured GPU port of it was slower than scipy
(§A.1.1). PLDA and VBx are 128-d f64 loops over a few thousand rows, 20 iterations. The cost
is visible already: `DiarTimings.cluster` (`types.rs`). Leg C-3 records it on the existing 4.7 h
ladder file; **a kernel lane for linkage opens only if clustering exceeds 25% of that file's
diarization wall time** (CD-1). The cheaper lever, if it does, is the `cuda-fast` 2 s step
(half the rows, a quarter of the pairs), which is a configuration, not code.

**Numerics.** Unchanged: f32 embeddings and AHC, f64 PLDA/VBx/centroid sums. One difference
from pyannote to measure rather than assume: scipy runs the centroid Lance–Williams update in
f64, kodama here in f32. C-1 reports how many AHC labels differ when the *same* stored rows go
through both; f64 linkage in the local branch is the fix only if that number is not zero and
DER moves.

**Determinism.** speakrs' distance blocks are identical across worker counts (its own test
`blocked_distances_are_identical_across_worker_counts`). GPU embeddings are not bit-stable run
to run (2.86e-4 centroid delta CUDA vs CUDA, `backend/app/transcription/CLAUDE.md`), which is
why the bank stores them once instead of regenerating them (§A.4).

**Changes this plan makes (lane RC-3, on a local speakrs branch).** Owner rule of 2026-12-05:
changes to avencera crates are made on a local branch of the clone at `/mnt/nvm/repos/speakrs`,
built through a Cargo `[patch]` and named build contexts, upstream texts drafted and held.

1. **Speaker-count hints (CD-2).** Semantics exactly as diar-native's own spec S-T9b
   (`/mnt/nvm/repos/diar-native/docs/DETAILED_SPECS.md:91-104`), which transcribes pyannote
   lines 1004–1024: after VBx, `found = kept speakers`; if `num` is set and differs, or
   `found < min`, or `found > max`, then `target = num` or `clamp(found, min, max)`; re-cluster
   the *same* filtered, L2-normalised training rows with k-means (k-means++ seeding, fixed
   seed); centroids are per-cluster means; assignment is unconstrained argmax (pyannote disables
   constrained assignment when the count is forced); otherwise nothing changes. Plumbing:
   `PipelineConfig` gains an optional speaker-count constraint; `ot-engine-diar::DiarOptions`
   gains `num/min/max`; `jobs/diar_only.rs:93-95` forwards instead of warning. Bit parity with
   scikit-learn's KMeans is not a goal (S-T9b says so); the gates are the cluster count and DER.
2. **A public constructor for stored artifacts**, so `post_inference` can run on bank tensors
   (`InferenceArtifacts::from_parts(layout, segmentations, embeddings)` with the existing
   `try_new` checks). This is what makes the 2×2 swap of §A.5.1 possible.
3. **The flat-cut rule (§A.3.3)**, changed only if the bank shows it matters (CD-5).

### A.3.2 Cross-file: `ot-cluster` and the `Cluster` RPC

**Split of work.** Python keeps everything that is database, OpenSearch, tenancy and privacy
policy: the service modules, tenant partitioning (one engine call per partition, so the engine
can never link across tenants), consent filters, cannot-link and gender evictions, cluster
records. The engine computes: normalisation, similarities, components, linkage, flat labels,
and the per-cluster geometry the Python code recomputes today (`min_similarity`,
mean-to-centroid). `services/clustering/similarity.py` loses torch and scipy;
`SPEAKER_CLUSTERING_GPU_MIN_SPEAKERS` and the GPU routing in `core/queues.py:122-138` are
deleted (the re-cluster task no longer needs a GPU worker).

**Algorithm (same flat clusters as v0.7.0, without the N×N matrix).**

1. Sort rows by the caller's id (bytes, ascending). Normalise each vector in f64; a zero or
   non-finite vector becomes a singleton and is reported (v0.7.0 clamps its norm and gets the
   same singleton).
2. **Threshold graph.** Compute similarities in blocks and feed every pair with
   `cos ≥ threshold` to a union-find. Nothing is stored but the union-find (O(N) memory).
3. **Components.** Every flat cluster of complete linkage at cut `t` is a clique of the graph
   `{d ≤ t}` (its merge height is its largest pairwise distance), so it lies inside one
   connected component, and every merge below `t` joins two clusters of one component. Running
   complete linkage on each component alone therefore yields the same flat clusters as running
   it on everything, up to exact ties.
4. **Per component:** build the condensed distance `1 − cos` (each entry an f64 dot rounded
   once to f32, the value type scipy receives in v0.7.0), run
   `kodama::linkage(Method::Complete)` (nearest-neighbour chain, O(n²)), cut with the scipy
   rule of §A.3.3 at `(1 − threshold) as f32`. Complete linkage does no arithmetic on heights
   (it takes maxima), so the heights are exact matrix entries. Components are independent and
   run on the CPU pool in parallel.
5. **Labels** are numbered by each cluster's smallest id, so the reply does not depend on any
   library's internal numbering.

**Exactness across devices (the reason for the guard band).** The block pass may be FP32 on the
CPU or F16-operand/FP32-accumulate on the GPU; neither is trusted at the threshold. A pair is
accepted outright when its coarse similarity is ≥ `threshold + ε`, rejected below
`threshold − ε`, and **recomputed as an f64 dot** inside the band. ε = 1e-4 for the FP32 pass
(a 256-term f32 dot of unit vectors errs by about 1.5e-5 at worst [E]) and 2e-3 for F16
operands (each operand is off by at most 2⁻¹¹ relative, so the dot by at most about 2⁻¹⁰ [E]).
The partition is then a pure function of the input vectors and the threshold: the same on the
CPU, on the GPU, for any tile size and thread count. A unit test proves the band bounds on the
host reference; leg C-3 counts the pairs that fell in the band.

**Ties.** With exactly equal distances, complete linkage has more than one valid result
(A–B = B–C below the cut, A–C above it). The rule is: id-sorted input, kodama's deterministic
order. A test permutes the request order and requires an identical reply.

**Sizes, and where the GPU helps.**

| N (one partition) | Pair work (N²·256/2 mul-adds) | CPU block pass [E] (8 threads, ~100 GFLOP/s) | v0.7.0 peak memory [E] | This design's memory |
|---|---|---|---|---|
| 1,000 | 1.3e8 | milliseconds | 12 MB | union-find + components |
| 20,000 | 5.1e10 | ≈ 0.5–2 s | ≈ 4.8 GB | 20 MB of vectors + the largest component's condensed f32 |
| 100,000 | 1.3e12 | ≈ 15–60 s | ≈ 120 GB (cannot run) | 100 MB + largest component |
| 500,000 | 3.2e13 | ≈ 5–25 min | cannot run | 512 MB + largest component |

The linkage never benefits from the GPU (§A.3.1). The block pass does once a partition reaches
the tens of thousands, and a library that size exists as soon as one organization shares a
library (every file's unlabeled speakers are one partition). So:

- **CPU path (RC-4), always available**: blocked f32 Gram products as speakrs does
  (`ahc.rs:77-155` is the pattern; `ndarray` with `matrixmultiply` is already in the tree
  through speakrs) feeding the union-find. This is the lite/CPU build's path at any N.
- **GPU path (RC-5)**: tiles of `1,024 × 16,384` scores (64 MB of f32, the budget [FP] §6
  already reserves for "clustering tiles") from a cudakit `MatmulPlan`, reduced on the device by
  a new two-entry kernel area **`pairs`** in project `ot-engine` (sibling of `topk`):
  `pairs_count_ge` (per row, how many columns `j > i` score ≥ `threshold − ε`) and
  `pairs_emit_ge` (write `(i, j, score)` at the prefix-summed offsets). The host unions the
  emitted pairs and rechecks the band. Lease class `backfill`. Enabled above
  `cluster.gpu_min_vectors`, a value **set from leg C-3's measured crossover**, not chosen.
- **Bounds**: `cluster.max_vectors` 1,000,000 and `cluster.max_component` 32,768 (a condensed
  f32 of 2.1 GB) [E, both config]. A larger component fails the call with a named reason; v0.7.0
  fails far earlier. Whether the F16 `MatmulPlan` accepts these shapes without a new plan kind is
  [U: RC-5 reads cudakit guide §5–§6].

**Contract** (`engine/proto/ot_engine/v1/engine.proto`, feature `speakers.cluster`):

```proto
// On the existing Embed service (same role: speakers), client-streamed so no message exceeds 4 MB.
rpc Cluster(stream ClusterChunk) returns (ClusterReply);
message ClusterChunk {
  ClusterOptions options = 1;          // first chunk only
  repeated bytes ids = 2;              // opaque, 1..16 bytes each, unique
  bytes vectors_f32le = 3;             // ids.len × dim × 4 bytes
}
message ClusterOptions {
  uint32 dim = 1;                      // 256
  double min_raw_cosine = 2;           // RAW cosine in [-1, 1]; never an OpenSearch score
  Priority priority = 3;
  repeated string required_features = 4;
}
message ClusterReply {
  repeated uint32 labels = 1;          // aligned with the request's id order
  repeated ClusterGeometry clusters = 2;   // label, size, min pairwise cosine, mean cosine to centroid
  ClusterDiagnostics diagnostics = 3;      // n, components, largest component, band pairs, backend, seconds
}
```

The RPC stores nothing (no job cache entry, so erasure and [M0] I4 are untouched) and never logs
a vector. Thresholds outside [−1, 1], a wrong `dim`, duplicate ids and an oversize call are
`INVALID_ARGUMENT` / `RESOURCE_EXHAUSTED`.

**Both deployment shapes ([FP] §10.1).** All-in-one: the same process serves `Cluster` on its
CPU pool and, above the crossover, one `backfill` GPU lease. Scaled: an engine started with the
speakers role only, on a CPU node or a GPU node. Leg C-2 runs one request against both shapes
and requires identical replies. How a role set is spelled is [FP]/RF-T1's decision [U].

**Matching stays where it is in v0.8.0.** Upload-time placement and profile matching keep
OpenSearch HNSW (it is the index of record and carries the tenant filters); live lookup gets the
GPU index of [W4] L4-G. What v0.8.0 adds is the proof that the approximate index decides like a
brute-force scan (issue #624, pulled in by §B, lane RC-6).

### A.3.3 The flat-cut rule: a difference to settle with real data

scipy's `fcluster(Z, t, criterion="distance")` forms a cluster where the **largest merge height
anywhere in the subtree** is ≤ `t`. speakrs walks from the root and labels a whole subtree as
soon as **that node's own height** is ≤ `t` (`src/clustering/ahc.rs:210-250`, the test at line
225; line 192 of the same file in v0.7.0's vendored 0.5.0) [S]. For a monotone dendrogram the two agree. Centroid linkage is
not monotone, and with an inversion they differ:

- Three points with A–B = 1.0 and C at 0.8746 from the A–B centroid: scipy 1.18.1 returns three
  clusters at `t = 0.9` and `t = 0.95`; the root-height rule returns one [M: run in
  `backend/venv`, CPU].
- On vectors where inversions are frequent the two rules give different partitions at the same
  threshold [M: same session, a constructed case, not a data set].

What is **not** known: how often this occurs at 0.6 on real training rows, and whether VBx
(which only uses AHC as its start) erases the difference [U]. speakrs' one pyannote fixture
passes, and v0.7.0's native engine has always had the speakrs rule, so the effect on shipped
DER is small or nil. The plan: `ot-cluster` implements the scipy rule (it is the oracle's rule
and, for complete linkage, the two coincide); RC-2 lands the three-point case as a red-first
unit test of that function; leg C-1 counts label differences between the two rules on the
bank's stored training rows and scores DER both ways; CD-5 decides whether the local speakrs
branch changes. This is also the first hypothesis to test for [M0] I12 (DER 0.28 vs 0.15,
unexplained), because it is the only place found where the Rust path and the pyannote path
apply different rules to the same numbers.

### A.3.4 Crates and layering

```text
engine/crates/ot-cluster/            NEW (RC-2). CPU only, #![forbid(unsafe_code)], CUDA-banned set.
  src/normalise.rs                   f64 norms; zero / non-finite handling
  src/condensed.rs                   condensed index maths; f64-accumulated cosine distance
  src/linkage.rs                     kodama wrappers (Complete; Centroid for the oracle tests)
  src/flat.rs                        the scipy `distance` criterion (subtree maximum); canonical labels
  src/components.rs                  union-find; `PairSink` trait the block passes write to
  src/gram.rs                        blocked CPU Gram pass with the guard band (RC-4)
  src/geometry.rs                    centroid, min pairwise cosine, mean cosine to centroid
  src/cluster.rs                     `cluster_complete(ids, vectors, threshold, &mut impl PairSource)`
engine/kernels/ot-engine-kernels/src/pairs.rs   NEW (RC-5) `pairs_count_ge`, `pairs_emit_ge`
engine/crates/ot-engine-gpu/src/pairs.rs        NEW (RC-5) host reference, launcher, parity test
engine/crates/ot-engine-server/src/speakers/cluster.rs   NEW (RC-4) the RPC, admission, bounds
engine/crates/ot-engine-diar/examples/diar_bank.rs       NEW (RC-0) the Rust bank producer
/mnt/nvm/repos/speakrs  branch ot/v080-clustering        (RC-3) hints, artifact constructor, [flat cut]
```

`ot-cluster` depends on `kodama` (exact pin; MIT; the crate speakrs already brings into the
lock file) and `ndarray`; nothing internal. `ot-engine-server` → `ot-cluster`. Add both to
`engine/crates/ot-engine-server/tests/layering.rs` `allowed_internal()` and to the CUDA-banned
set in the same commit ([FP] §3.3 rule).

---

## A.4 The speaker bank: compute once, export durably

Owner requirement: voice-dataset embeddings, their labels and v0.7.0's outputs are computed
**once** and never recomputed or relabelled.

### A.4.1 What exists already (reused, not reinvented)

| Existing piece | Where | Reuse |
|---|---|---|
| Recording inventory with audio sha256, duration, split, reference RTTM | `docs/benchmark-corpus/parity_{ami_test16,icsi_s8,karpathy,full}.json`; `/mnt/nas/datasets/speech/MANIFEST.tsv` | the bank's recording list and `recording_sha256`; no new inventory |
| Reference builder with verify-by-default against a committed sha256 list | `scripts/parity/build_word_refs.py` → `benchmark/parity_refs/`, `docs/benchmark-corpus/parity_refs{,_karpathy}.sha256` | the bank's verify pattern, flag names and output root, copied in behaviour |
| Hypothesis and reference schemas, DER/JER scorer, gate | `scripts/parity/{schema,diar_metrics,report}.py`, `scripts/score_diar_parity.py`, `scripts/parity_gate.py`, `scripts/export_hypotheses.py` | every stored diarization output is also an `ot-parity-hyp/v1` file, so the scorer reads the bank directly |
| The only embedding dump formats in the repo | `ot-embed-windows/v1` (`docs/benchmark-corpus/embed_drift_windows.json`) and `ot-embed-vectors/v1` (JSON float lists; `tools/engine-spikes/py/embed_reference.py`, `spike-diar/src/{windows,drift}.rs`) | the window fields (`id, recording_id, wav, speaker, start_s, end_s`) are a subset of a bank row; the JSON vector file is superseded (no provenance, text floats) |
| Stage-array names for the diarization pipeline | speakrs `fixtures/pipeline_{segmentation_data,embeddings_data,train_embeddings,train_chunk_idx,train_speaker_idx,ahc_clusters,plda_features,plda_phi,vbx_gamma,vbx_pi,hard_clusters}.npy` | the bank's tensor names |
| safetensors on both sides | Rust `safetensors =0.8.0` in `engine/Cargo.toml` and the mmap reader `ot_whisper::st`; Python `safetensors 0.8.0` in `backend/venv`; the WN oracle's `reference.safetensors` + `MANIFEST.sha256` (`scripts/wn_oracle/wn_common.py:62-80`) | the vector container |
| GPU guard, main-checkout lookup, host lock | `scripts/wn_oracle/leg-common.sh` (`leg_check_gpu`, `leg_main_checkout`, `leg_step`), [M0] §1 | sourced by the one command |

Checked and absent [M]: no `.npz`, `.npy`, `.parquet` or pickle embedding dump under
`benchmark/`; no speaker-clustering metric anywhere (`backend/tests/eval/harness/recurrence.py`
scores action-item groups); `pyarrow` is not installed in `backend/venv`.

### A.4.2 Format

- **Vectors: safetensors**, one file per (key set, recording). No pickle anywhere (unsafe to
  load, tied to a Python version, unreadable from Rust). `.npy` was the alternative; safetensors
  wins because both sides already pin it, one file holds all named tensors of a recording, and
  its header carries string metadata (`key_id`, `schema`).
- **Rows: JSONL**, one line per vector. Parquet would add `pyarrow` to the venv and an
  Arrow/Parquet crate to the engine for a few thousand rows per recording; JSONL needs only the
  standard library and `serde_json`. (124k turn rows of all of AMI and ICSI are ≈ 40 MB of
  JSONL [E].)
- **Schema ids:** `ot-speaker-bank-key/v1`, `ot-speaker-bank-rows/v1`,
  `ot-speaker-bank-labels/v1`, registered in `scripts/parity/schema.py` beside the existing
  ones.

Layout (main checkout, under the git-ignored `benchmark/`; a worktree reads it by absolute
path, as it does `benchmark/parity_refs`):

```text
/mnt/nvm/repos/transcribe-app/benchmark/speaker_bank/
  labels/<dataset>/<recording_id>.labels.jsonl      reference turns, written once, producer-independent
  sets/<key_id>/KEY.json                            the key document (below)
  sets/<key_id>/<dataset>/<recording_id>.safetensors
  sets/<key_id>/<dataset>/<recording_id>.rows.jsonl
  sets/<key_id>/<dataset>/<recording_id>.rttm       system producers only
  sets/<key_id>/<dataset>/<recording_id>.hyp.json   ot-parity-hyp/v1 (turns), system producers only
docs/benchmark-corpus/speaker_bank.sha256           COMMITTED: sha256sum lines for every file above
docs/benchmark-corpus/speaker_bank_keys.json        COMMITTED: every KEY.json, keyed by key_id
```

**Labels file** (one line per reference turn; derived once from the reference RTTM through the
existing loaders): `dataset, split, recording_id, recording_sha256, turn_id, start_s, end_s,
ref_speaker` (the RTTM label), `participant_id` (global and namespaced: `ami:FEE005`,
`icsi:me011`, `karpathy:Andrej`; `earnings21:<file>:<n>` with `global: false`),
`overlap_s` (seconds of this turn overlapped by another speaker), `clean_spans` (the
non-overlapped sub-spans), `reference_rttm_sha256`, `acceptance_only` (true for Karpathy: never
a tuning input).

**KEY.json** (identity fields are hashed; provenance fields are recorded but not hashed):

| Field | Identity? | Content |
|---|---|---|
| `producer` | yes | `reference` · `v070-pyannote` · `v070-native` · `rust-speakrs` |
| `kind` | yes | `chunk` · `turn` · `speaker` |
| `embedding_model` | yes | name, repository, revision, **sha256 of the weight file(s)** |
| `segmentation` | yes | `reference-rttm@<labels schema>` or the segmentation model's name, revision, weights sha256, plus PLDA file sha256s for `chunk` |
| `policy` | yes | `policy_version`, `sample_rate_hz 16000`, `window_s`, `step_s`, window rule (`tile_to_10s`, repeat-fill, `max_tiles 60`), `min_turn_s`, overlap handling, pooling, `normalisation` (`none` or `l2`), `dtype`, math mode (`fp32`/`tf32`), execution mode |
| `stages_available` | no | which tensors this producer can expose |
| `code_commit`, `tool_version`, `host`, `gpu`, `created_utc`, `licence`, `attribution` | no | provenance; AMI/ICSI CC BY 4.0 attribution line from `/mnt/nas/datasets/speech/README.md` |

`key_id` = first 16 hex of sha256 over the canonical JSON (sorted keys) of the identity fields.
**A change of extraction behaviour must bump `policy_version`**; a unit test pins the canonical
bytes of the current policy so an edit that changes them without a bump fails.

**Tensors by kind:**

| Kind | Rows | Tensors | Purpose |
|---|---|---|---|
| `chunk` | one recording's diarization internals | `segmentation_u8 [chunks, frames, 3]`, `embeddings [chunks, 3, 256] f32` (as the model emits, NaN where pyannote has NaN), `chunk_start_s [chunks] f64`, `train_chunk_idx`, `train_speaker_idx`, `ahc_clusters`, `plda_features f64`, `plda_phi f64`, `vbx_gamma`, `vbx_pi`, `hard_clusters [chunks, 3] i32`, `centroids [k, 256] f32` | within-file clustering parity without re-running any model |
| `turn` | one vector per reference turn ≥ `min_turn_s`, from its clean spans, under the window rule | `vectors [n, 256] f32`, `window_count [n] u16`, `quality [n] f32` (mean pairwise cosine of the windows) | cross-file clustering with exact labels; re-poolable into any speaker-level vector later without recomputation |
| `speaker` | one vector per (recording, speaker) | `vectors [n, 256] f32` | what the app stores. Two producers: `reference` (pooled from that speaker's reference turns: the Wave E re-embed shape) and system (the diarizer's centroids, each row carrying the reference participant it overlaps most, the overlap seconds and the mapping purity) |

`rows.jsonl` line: `row` (index into the tensor), `kind`, `key_id`, `dataset`, `split`,
`recording_id`, `recording_sha256`, `start_s`, `end_s`, `speech_s`, `ref_speaker`,
`participant_id`, `sys_speaker`, `turn_id`, `flags`.

A producer that cannot expose a stage omits the tensor and says so in `stages_available`:
`v070-native` (the sidecar returns turns and centroids only) stores RTTM, hyp and `centroids`;
`rust-speakrs` stores `segmentation_u8`, `embeddings`, `chunk_start_s`, `hard_clusters`,
`centroids` (speakrs keeps AHC labels and gamma private); `v070-pyannote` stores everything,
the intermediate stages being recomputed on the CPU from the hooked embeddings with the fork's
own functions (`filter_embeddings`, `linkage`, `self.plda`, `cluster_vbx`), which is how
speakrs' fixtures were made.

### A.4.3 Keying, reuse, immutability

- Cache key of one file = `(recording_sha256, key_id)`; `key_id` covers producer, kind,
  segmentation id, model sha256 and policy. `export` computes **only missing keys**.
- **Never overwrite.** A file listed in `speaker_bank.sha256` is immutable: `export` skips it
  when its digest matches and **exits 1** when it does not. A new model, policy or producer is a
  new `key_id` directory beside the old one, so v0.7.0, Rust and any future model stay
  comparable. Removing a key set is a hand action plus a manifest commit, never a tool flag.
- **Verify is the default action** (as `build_word_refs.py`): `bank.py verify` recomputes every
  digest, names each file that differs, is missing or is unlisted, and exits 1. Every consumer
  (the scorers, the Rust tests that read bank files, the legs) calls the same check first and
  refuses a mismatch. `--write-manifest` appends lines for new files only.
- GPU embeddings are not bit-reproducible, so the committed digest pins **the one exported
  artifact**, which is the point. Loss of the directory is loss of the baseline: mirror it
  (CD-6).

### A.4.4 Location and size

Per hour of audio [E]: `embeddings` 3,600 × 3 × 256 × 4 B = 11.1 MB; `segmentation_u8` ≈ 6.4 MB
(589 frames per chunk [U: RC-0 reads the real frame count]); the rest ≈ 2.5 MB. About **20 MB
per hour per `chunk` key set**.

| Set | Audio | `chunk` per producer [E] | `turn` rows (≥ 1 s) | `speaker` rows |
|---|---|---|---|---|
| B3 (Karpathy, ES2004a, IS1009a) | 1.63 h | 33 MB | ≈ 1.4k [E] | 10 |
| XS-8 (ES2004a–d, IS1009a–d) | 4.06 h [M] | 81 MB | ≈ 2.3k [E] | 32 |
| AMI, 171 meetings | 99.96 h | 2.0 GB | 55,381 [M] (30,713 at ≥ 3 s) | 682 [M], 190 participants |
| ICSI, 75 meetings | 71.69 h | 1.4 GB | 68,482 [M] (28,841 at ≥ 3 s) | 490 [M], 59 participants |
| Earnings-21, 44 calls | 39.26 h [M] | 0.8 GB | from its RTTMs | 466 [M], file-local ids |
| **All four, three producers** | 212 h | **≈ 9 GB** | ≈ 130 MB of vectors per key set | ≈ 1.7 MB |

`/mnt/nvm` has 386 GB free and the NAS 35 TB [M], so the bank lives in the main checkout's
`benchmark/speaker_bank/`; the NAS is the mirror, not the home.

**Earnings-21 has no audio on this host** [M: `…/earnings/speech-datasets-c05ab6fd…/earnings21/`
holds `rttms/`, `transcripts/`, metadata and no `media/`]; its speakers are file-local, so it
serves within-file DER only. It joins the bank when its audio is fetched (CD-6), after Rust
works.

### A.4.5 The v0.7.0 side (so parity never re-runs v0.7.0)

For the same recordings the bank stores, per v0.7.0 engine:

- **`v070-pyannote`**: the app's own `SpeakerDiarizer` (`backend/app/transcription/diarizer.py`)
  from the baseline commit **a213e319d** ([M0] §4), run with a pyannote `hook` that captures
  segmentations and embeddings; RTTM, hyp, centroids and every `chunk` tensor.
- **`v070-native`**: the v0.7.0 diar-native sidecar through the app's `NativeSpeakerDiarizer`
  client; RTTM (overlapping and exclusive), hyp, centroids, `num_speakers`. This is what a
  default v0.7.0 install produced.
- Both run **in the v0.7.0 backend image** (the environment that shipped: Python 3.13, the fork,
  torch), not the host venv, through the existing gate-container mechanism
  (`scripts/lib/gate-container.sh`) with `scripts/speaker_bank/` bind-mounted; exact invocation
  is RC-0's to settle and record [U]. The image keeps this reproducible after [W3] deletes the
  Python path from the tree.
- The through-the-app v0.7.0 transcripts of baseline-3 stay where [M0] puts them
  (`scripts/export_hypotheses.py`); the bank records their path and sha256 in
  `speaker_bank_keys.json` instead of copying them.

### A.4.6 One command

```bash
# verify what is on disk against the committed manifest (default; exit 1 on any mismatch)
python3 scripts/speaker_bank/bank.py verify
# what would be computed (nothing runs): missing (recording, key) pairs per producer
python3 scripts/speaker_bank/bank.py plan --set small
# compute only the missing keys; GPU producers take the host lock and refuse GPU 0
scripts/speaker_bank/run-bank.sh --set small --producers reference,v070-pyannote,v070-native,rust-speakrs --gpu 1
```

Sets are named lists of recording ids in `docs/benchmark-corpus/speaker_bank_sets.json`
(committed): `small` = B3 ∪ XS-8 (10 recordings, 4.9 h), `ami-test16`, `ami`, `icsi`, `all`.
`run-bank.sh` sources `scripts/wn_oracle/leg-common.sh`, sets
`CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1`, takes `flock -s ~/host-coord/heavy.lock`
with `nice -n 19` and an `overlap.owner` line ([M0] §1), runs `verify` before and after, and
prints the manifest lines to commit.

---

## A.5 Validation (existing scorers, existing labelled files; small first)

No synthetic data, no new audio fixtures, no multi-hour run before Rust works. Lanes run only
CPU unit tests; the legs below are the coordinator's, on GPU 1.

### A.5.1 Within-file

Set **B3** (three whole files: Karpathy 66.5 min, AMI ES2004a 17.5 min, IS1009a 14.0 min), the
same three as baseline-3; then **AMI test-16** and **ICSI s8** once B3 is green.

| Row | What | Command (inputs are bank files) | Gate |
|---|---|---|---|
| W-1 | v0.7.0 numbers, both engines | `python3 scripts/score_diar_parity.py --hyp benchmark/speaker_bank/sets/<v070 key>/… --ref benchmark/parity_refs --out docs/benchmark-results/v080/bank/scores_diar_b3_v070_{native,pyannote}.json` | recorded once; they are the `baseline` of the new `bank.b3.*` rules RC-1 adds to `parity_thresholds.json` (the existing `diar.*` rules keep reading [M0]'s through-the-app Tier S file) |
| W-2 | Rust engine (`rust-speakrs` key) | the same scorer, then `python3 scripts/parity_gate.py --scores … --family diar --key-prefix bank.b3.` | `der_collar_0.25` and `jer` within `max_delta_abs 0.005` of W-1's native row (the tolerance the existing `diar.*` rules use) |
| W-3 | **2×2 swap**: Python embeddings → Rust clustering, and Rust embeddings → Python clustering | `python3 scripts/speaker_bank/swap.py --emb <key A> --cluster {rust,pyannote}`; the Rust side is `cargo run -p ot-engine-diar --features cpu --example diar_bank -- cluster --artifacts <file>` (needs RC-3 item 2) | hard-cluster agreement after optimal label mapping ≥ 99.5% of active (chunk, speaker) slots [E, provisional: first run records the value, the limit is then set as [FP] §3.1 does]; DER of each cell reported |
| W-4 | flat-cut rule (§A.3.3) | `swap.py --ahc-rule {scipy,root-height}` on the stored `train_embeddings` | count of differing AHC labels per file; DER both ways; feeds CD-5 |
| W-5 | f32 vs f64 linkage | the same tool, `--linkage-dtype` | count of differing labels; feeds §A.3.1 |
| W-6 | hints | forced `num_speakers` 2 and 6 on ES2004a (4 speakers), `min 5`, `max 3` | exactly the requested count; unforced output byte-identical to W-2 |
| W-7 | clustering cost on a long real file | `benchmark/test_audio/4.7h_17044s.wav`, engine timings `infer` vs `cluster` | recorded; the 25% rule of CD-1 |

Karpathy rows are reported and gated but never used to choose a threshold.

### A.5.2 Cross-file

Speaker identities recur in the corpora: the AMI test split is 16 meetings with 16 participants,
15 of them in four meetings and one in three (63 speaker–meeting pairs) [M]; all of AMI is 190
participants over 682 pairs; ICSI 59 over 490 [M].

Set **XS-8** first (ES2004a–d and IS1009a–d: 8 meetings, 8 participants, 32 speaker vectors),
then AMI test-16 (63), then AMI + ICSI (1,172 speaker vectors; and the `turn` rows as a
real-data stand-in for a large library: 124k labelled vectors at ≥ 1 s).

| Row | What | Inputs | Gate |
|---|---|---|---|
| X-1 | **Rust equals v0.7.0** on identical vectors | bank `speaker` and `turn` tensors → (a) v0.7.0's `compute_similarity_groups` run with `CUDA_VISIBLE_DEVICES=` (its FP32 CPU branch at any n), (b) `Cluster` | identical partition (ARI 1.0); any difference must be a listed pair whose f32 and f64 similarities straddle the threshold |
| X-2 | what the FP16 branch changed in v0.7.0 | the same vectors through v0.7.0's FP16 arithmetic (emulated on the CPU with numpy `float16`, no GPU) | reported: pairs and clusters that differ; justifies dropping the branch |
| X-3 | quality against participant labels | `python3 scripts/score_cluster_parity.py --labels …/rows.jsonl --hyp <labels file> --out scores_cluster_<system>.json` | B-cubed precision/recall/F (item- and speech-weighted), purity, coverage, ARI, cluster count vs participants, singleton rate; Rust ≥ v0.7.0 on each (they are equal when X-1 holds) |
| X-4 | upload-time rule vs batch rule | the same vectors placed one by one by nearest centroid ≥ 0.75 (numpy re-statement of `find_or_create_cluster`'s rule), in recording order | reported, not gated: the size of the inconsistency of §A.1.2 |
| X-5 | request-order independence and device independence | X-1's request shuffled; CPU path vs GPU path; all-in-one vs speakers-only engine | byte-identical replies |
| X-6 | scale on real vectors | `turn` rows subsampled by recording to N = 1k, 10k, 30k and all 124k; wall time, peak RSS, band pairs, CPU vs GPU | recorded; sets `cluster.gpu_min_vectors`; memory at 124k ≤ 2 GB |
| X-7 | threshold sensitivity (information for a later owner decision) | sweep 0.60–0.90 on **AMI train/dev participants only** | a curve; no default changes in v0.8.0 (CD-3) |

`score_cluster_parity.py` is new (RC-1) but built from existing parts: the `ot-parity-score/v1`
document and `report.score_document` (`family: cluster`), `parity_gate.py` rules under
`cluster.*` in `parity_thresholds.json`, scikit-learn for ARI. B-cubed is about twenty lines
with no maintained implementation in the venv; that is the only hand-written metric and it is
tested against the worked example of Amigó et al.

### A.5.3 Legs (coordinator; GPU 1; shared lock unless noted)

| Leg | After | What | Time [E] |
|---|---|---|---|
| **BK-1** | RC-0 merges, **while a v0.7.0 stack is still up** | `run-bank.sh --set small --producers reference,v070-pyannote,v070-native`; commit the manifest (`docs(benchmark): pin the speaker bank small set`). `v070-native` needs a running v0.7.0 diar-native sidecar on GPU 1: use [M0]'s baseline stack (phase A), before the dev stack is upgraded | 20 min |
| **BK-2** | RC-0's Rust producer builds | `run-bank.sh --set small --producers rust-speakrs` | 10 min |
| **C-1** | BK-2, RC-1, RC-3 | rows W-1 … W-7 | 30 min |
| **C-2** | RC-4 | rows X-1 … X-5 on XS-8 and AMI test-16 (BK-1/BK-2 extended to `ami-test16` first: +9 h of audio, once) | 30 min |
| **C-3** | RC-5 | X-6, and W-7's timing row under the **exclusive** lock ([M0] §1) | 30 min |
| **BK-3** | Rust works end to end (C-1 and C-2 green) | `run-bank.sh --set all`: AMI and ICSI for every producer, once; then X-3 and X-6 at full size | 3–6 h of GPU, one time, shared lock, in an agreed window |

A red goes back to one lane with the leg's JSON ([FP] §5.3).

---

## A.6 Standing code standards that apply, and how each is checked

| Standard | Applies to | Check |
|---|---|---|
| Rust gates (fmt, clippy `-D warnings`, doc, test, deny; no `unwrap`/`expect`/`panic`; `forbid(unsafe_code)`) | `ot-cluster`, the server module; `unsafe` only in the `pairs` launcher with `// SAFETY:` | `scripts/engine-cargo-hook.sh fmt|clippy|test|doc|deny` on touched crates |
| Exact dependency pins, docs read first | `kodama`, `ndarray`, `safetensors`, tonic streaming | pins in `engine/Cargo.toml` with the docs.rs page in a comment; `Docs:` trailer per commit |
| API rules: handlers never block, bounds and timeouts everywhere | the `Cluster` RPC (CPU pool, not the async runtime; `max_vectors`, `max_component`, deadline); the Python caller keeps running inside the existing Celery task | contract tests in RC-4; `test_engine_client_*` in RC-6 |
| Python gates (ruff, mypy, bandit, scripts-mypy guard), no pickle | `scripts/speaker_bank/`, `scripts/parity/` additions | `scripts/safe-precommit.sh run --files <paths>`; a unit test fails on any `pickle`/`np.load(allow_pickle=True)` in the package |
| Shell rules | `run-bank.sh` | shellcheck hook |
| Cosine-space discipline | RC-6 | `test_cosine_conversion_discipline.py`, `test_speaker_threshold_cosine_space.py` extended: the value sent to the engine is raw cosine |
| No dead code, one path | RC-6 deletes the torch/scipy branch and the GPU routing in the same lane that switches the caller | `test_batch_recluster_characterization.py` stays green; an AST test that `services/clustering` imports neither torch nor scipy |
| Database rules | none: no schema or query change | — |
| i18n | none: no new user-facing copy (the hint fields exist) | — |

---

## A.7 Lanes

Every lane follows [FP] §7.0 (worktree under `.claude/worktrees/<lane>` on `v080/<lane>` cut from
`release/v0.8.0`; own `CARGO_TARGET_DIR`; light CPU checks only; red first; one concern per
commit; hooks on touched files; no GPU, stack, compose or full suite; report with commits,
red evidence, pending legs and a cleanup line). Upstream rule for RC-3: work on a local branch
of `/mnt/nvm/repos/speakrs`, no push, no PR, no issue; draft the held PR text.

### RC-0: the speaker bank tool (sonnet / high) — start now

- **Goal:** §A.4 as code: `bank.py {verify,plan,export,ls}`, `run-bank.sh`, the four producers,
  the labels exporter, the Rust producer and reader.
- **Files:** `scripts/speaker_bank/{bank.py,keys.py,labels.py,store.py,producers/{reference,v070_pyannote,v070_native}.py,run-bank.sh}`;
  `scripts/parity/schema.py` (three schema ids); `docs/benchmark-corpus/speaker_bank_sets.json`
  (and empty `speaker_bank.sha256`, `speaker_bank_keys.json`);
  `engine/crates/ot-engine-diar/examples/diar_bank.rs` (subcommand `export`; `cluster` is added by
  RC-3) with a small `bank` module for the safetensors/JSONL layout; `backend/tests/unit/test_speaker_bank_*.py`.
- **Read first:** `scripts/parity/build_word_refs.py` (verify-by-default, manifest handling),
  `scripts/parity/{schema,diar_metrics}.py`, `scripts/wn_oracle/{wn_common.py,leg-common.sh}`,
  `tools/engine-spikes/py/embed_reference.py` and `spike-diar/src/{windows,drift}.rs` (what is
  superseded), `engine/crates/ot-engine-asr/examples/asr_file.rs` (example-binary pattern),
  `ot-engine-diar/src/{embed.rs,speakrs_backend.rs}`, speakrs `src/pipeline/types/{data,speakers}.rs`,
  `backend/app/transcription/{diarizer.py,diarizer_native.py}`,
  `backend/app/services/native_embedding_client.py`; the safetensors format page and
  docs.rs/safetensors/0.8.0; `/mnt/nas/datasets/speech/README.md` (licence and attribution).
- **Tests (CPU, red first):** `key_id` changes when any identity field changes and not when a
  provenance field does (red: `code_commit` inside the hash); the policy's canonical bytes are
  pinned (red: edit the window rule without bumping `policy_version`); `export` refuses to
  overwrite a listed file whose bytes differ (red: silent overwrite); `verify` names a
  corrupted, a missing and an unlisted file and exits 1 (red: a flipped byte passes); labels
  from `ES2004a.rttm` round-trip to the same turn count and carry `ami:` participant ids (red:
  local labels); a row file whose `row` indexes exceed the tensor is rejected; Rust reads a
  file Python wrote and the reverse, bit-equal (two committed format fixtures, ≤ 100 kB: six real ES2004a
  reference turns as rows, with placeholder integer-valued vectors, because the round trip tests
  the container and not a model);
  no pickle import in the package.
- **Opt-in CPU smoke (not in the default suite):** `reference` and `v070-pyannote` producers on
  the existing 30 s `clip30.wav` of the Karpathy fixture.
- **Pending legs:** BK-1, BK-2.
- **Commits:** `feat(parity): add the speaker bank key, row and label schemas` ·
  `feat(scripts): export and verify the speaker bank` · `feat(scripts): add the v0.7.0 and
  reference bank producers` · `feat(engine): write and read speaker bank files from the
  diarization example` · `docs(benchmark): describe the speaker bank`.

### RC-1: cluster scorer and swap tool (sonnet / high) — start with RC-0 (disjoint files)

- **Goal:** `scripts/score_cluster_parity.py`, `scripts/parity/cluster_metrics.py`,
  `scripts/speaker_bank/swap.py` (rows W-3 … W-5, calling the fork's own clustering functions
  for the Python cells), `cluster.*` rules in `docs/benchmark-corpus/parity_thresholds.json`,
  the numpy re-statement for X-4, the FP16 emulation for X-2.
- **Read first:** `scripts/score_diar_parity.py`, `scripts/parity/{report,cli_common}.py`,
  `scripts/parity_gate.py`; Amigó et al. 2009 §5 (B-cubed, the worked example); scikit-learn
  `adjusted_rand_score` and pyannote.metrics purity/coverage docs;
  `pyannote/audio/pipelines/clustering.py:939-1050`.
- **Tests (red first):** B-cubed on the paper's worked example (red: precision and recall
  swapped); a perfect partition scores 1.0 on every metric and all-singletons scores recall
  below 1 (red: a metric that cannot fail); weights by speech seconds change the score on a
  two-cluster case built from six ES2004a rows; the gate exits 2 on a missing metric.
- **Commits:** `feat(parity): score speaker clusters against participant labels` ·
  `feat(scripts): swap embeddings and clustering between producers` · `feat(parity): gate
  cluster scores`.

### RC-2: `ot-cluster` core (sonnet / high) — wave F1

- **Start condition:** BK-1 done (the golden is built from bank rows).
- **Goal:** the crate of §A.3.4 except `gram.rs`: normalise, condensed maths, kodama wrappers,
  the scipy flat-cut rule, union-find components, `cluster_complete` over a `PairSource`, canonical
  labels, geometry.
- **Read first:** docs.rs/kodama/0.3.0 (`linkage`, `Method`, `Dendrogram`, `Step`); scipy
  `linkage` and `fcluster` reference pages; Müllner 2011 §2–§3; speakrs `src/clustering/ahc.rs`
  (pattern and the rule it differs on); `backend/app/services/clustering/similarity.py:136-161`.
- **Tests (CPU, red first):** flat cut on the three-point inversion equals scipy's `[1,2,3]` at
  0.9 (red: the root-height rule gives one cluster); complete-linkage labels and merge
  heights equal committed scipy goldens: the condensed cosine-distance matrix of the 32 XS-8
  `speaker` vectors (496 f32 values; distances only, no voice vector enters git) with scipy's
  labels at five thresholds (red: cut at `threshold` instead of `1 − threshold`); an `#[ignore]`d
  test that reads the bank's vectors by path runs in leg C-2 and **fails**, not skips, when the
  bank is absent; the component
  decomposition equals the single dense run on the same input (property test over random
  thresholds on real rows); request-order permutation gives identical labels (red: unsorted
  ids); zero and NaN vectors become flagged singletons; condensed index maths at n = 2, 3 and
  the bound.
- **Commits:** `feat(engine): add the cluster crate with complete linkage and the scipy flat
  cut` · `feat(engine): cluster by threshold-graph components`.

### RC-3: speakrs branch: hints, stored-artifact clustering, flat cut (opus / high) — wave F1

- **Goal:** §A.3.1 items 1–3 on branch `ot/v080-clustering` of `/mnt/nvm/repos/speakrs`; the
  `[patch]` entry and build context; `DiarOptions` and the job path forward the hints;
  `diar_bank cluster` subcommand; held PR texts appended to [UP] as U13 (speaker-count
  constraint) and U14 (artifact constructor; flat-cut rule if CD-5 says so).
- **Read first:** `/mnt/nvm/repos/diar-native/docs/DETAILED_SPECS.md:91-104`;
  `pyannote/audio/pipelines/clustering.py:1004-1050`; speakrs
  `src/pipeline/{clustering.rs,config.rs,post_inference.rs,types/data.rs}`,
  `src/clustering/ahc.rs:177-250`; scikit-learn KMeans user guide (k-means++);
  docs.rs for `linfa-clustering` (evaluate it against a short Lloyd loop inside speakrs, and
  justify the choice against upstream's dependency policy and its `ndarray` version [U]);
  the scriptrs `[patch]` precedent in the tree.
- **Tests (CPU, red first, in the speakrs branch and in `ot-engine-diar`):** forced counts on
  speakrs' own `pipeline_*.npy` fixtures give exactly k clusters (red: the constraint ignored);
  unforced output is byte-identical to the unpatched crate on those fixtures (red: any drift);
  `from_parts` rejects mismatched extents; the job path forwards `num/min/max` (red: today's
  warn-and-drop test inverted).
- **Pending legs:** C-1.
- **Commits (speakrs branch):** `Add an optional speaker-count constraint` · `Build inference
  artifacts from stored arrays`. **(this repo):** `build(engine): build speakrs from the local
  clustering branch` · `feat(engine): honour speaker-count hints in diarization` ·
  `docs(design): draft the held speakrs clustering proposals`.

### RC-4: the `Cluster` RPC and the CPU path (sonnet / high) — wave F2 (RF-C's slot)

- **Goal:** `gram.rs` (blocked f32 pass, guard band, f64 recheck), the proto messages and
  feature `speakers.cluster`, the server module with admission and bounds, engine metrics
  (`ot_engine_cluster_seconds{backend,n_bucket}`, band pairs, largest component), Python stubs
  regenerated (`scripts/gen-engine-proto.sh`).
- **Start condition:** RC-2 merged; RF-T1's proto commit merged (one writer of `engine.proto`
  at a time).
- **Read first:** [FP] §3.4 and §10.1 (roles); tonic client-streaming docs for the pinned
  version; `ot-engine-server/src/grpc/` (Embed handler pattern), `ot-engine-proto/src/lib.rs`
  `FEATURES`; speakrs `ahc.rs:77-155` (blocked Gram pattern).
- **Tests (CPU, red first):** the guard band: a pair whose f32 similarity is on the wrong side
  of the threshold is decided by the f64 recheck (red: band width 0); results identical for
  block sizes 64, 1,024 and N (red: block-dependent edges); a 4 MB-bounded stream of 10k
  vectors round-trips; a threshold outside [−1, 1] is `INVALID_ARGUMENT` and the field is
  named `min_raw_cosine` (the Python side, RC-6, pins that 0.75 is sent, never the 0.875
  OpenSearch score); oversize and
  duplicate-id requests fail with the named codes; nothing about the vectors reaches the log.
- **Pending legs:** C-2.
- **Commits:** `feat(engine): compute threshold-graph pairs on the CPU with an exact band` ·
  `feat(proto): add the speaker Cluster call` · `feat(engine): serve speaker clustering`.

### RC-5: the `pairs` kernel and the GPU path (opus / high) — wave F2/F3

- **Goal:** kernel area `pairs` (`pairs_count_ge`, `pairs_emit_ge`) with a host reference and
  kernel parity test, the tile runner over a `MatmulPlan`, the `backfill` lease, the
  `cluster.gpu_min_vectors` switch.
- **Start condition:** RC-4 merged; CD-4 answered.
- **Read first:** `engine/kernels/ot-engine-kernels/src/topk.rs` and `ot-engine-gpu/src/topk.rs`
  (the sibling: two-pass design, contract wording, parity test shape); cudakit `docs/guide.md`
  §2–§6; `docs-site/docs/developer-guide/engine-kernels.md`; [FP] §7.0 rule 3 (kernel builder).
- **Tests (CPU, red first):** the host reference against a scalar loop on bank rows; ties and
  `-0.0`; rows with zero and with more than one tile of pairs; offsets from the prefix sum
  (red: off-by-one at a tile edge). Device parity is the leg's.
- **Pending legs:** E-leg build of project `ot-engine` area `pairs`; C-3.
- **Commits:** `feat(kernels): add threshold pair counting and emission` · `feat(engine): run
  the cluster pair pass on the device`.

### RC-6: Python rewire and the match decision-parity fixture (sonnet / medium) — wave F4

- **Goal:** `services/clustering/similarity.py::compute_similarity_groups` calls `Cluster`
  through the engine client ([W2] L2-F) with ids sorted and the raw threshold; torch and scipy
  leave the module; `SPEAKER_CLUSTERING_GPU_MIN_SPEAKERS` and the size-based GPU routing in
  `core/queues.py` are deleted; `similarity_service.py` becomes numpy ([W3] L3-I2's row);
  **issue #624 items 1–2**: an integration test that indexes bank `speaker` vectors into a
  `--fresh` stack's speaker index and requires `find_matching_speaker`,
  `find_matching_clusters` and `find_matching_profiles` to return the same top match and band
  as a brute-force numpy scan, plus a latency table at 1k / 10k / 100k documents (bank `turn`
  rows).
- **Start condition:** RC-4 merged, C-2 green, L2-F merged.
- **Tests:** `test_batch_recluster_characterization.py` unchanged and green on a fake engine
  client that runs the committed goldens (red: labels misaligned with `ordered_ids`); AST test
  that `app/services/clustering` imports neither torch nor scipy; cosine-space tests extended;
  the #624 integration test is listed as "pending wave run".
- **Commits:** `refactor(backend): cluster unlabeled speakers through the engine` ·
  `refactor(backend): compute pairwise voiceprint cosine with numpy` · `test(speakers): pin
  kNN match decisions to a brute-force scan`.

---

## A.8 Sequencing, and what replaces RF-C

```mermaid
flowchart LR
  RC0[RC-0 bank tool] --> BK1[BK-1 small export v0.7.0] --> BK2[BK-2 small export Rust]
  RC0 --> RC1[RC-1 scorer + swap]
  RC2[RC-2 ot-cluster core] --> RC4[RC-4 Cluster RPC, CPU]
  RC3[RC-3 speakrs branch: hints, artifacts] --> C1[C-1 within-file]
  BK2 --> C1
  RC1 --> C1
  RC4 --> C2[C-2 cross-file] --> RC6[RC-6 Python rewire + #624]
  RC4 --> RC5[RC-5 pairs kernel] --> C3[C-3 scale + timing]
  C1 & C2 --> BK3[BK-3 full datasets, once]
```

| Wave ([FP] §7.2) | Clustering lanes | Notes |
|---|---|---|
| **F0** (running) | **RC-0** now; **RC-1** when a slot is free | CPU only; disjoint from RF-A (`scripts/model_parity/`). RF-A's set **CLU** becomes a pointer to bank set ids: RF-A adds no vector generation of its own. Keep the ≤ 7 coding agents rule: RC-0 takes RF-P1's conditional slot if two WN lanes are coding |
| **F1** | **RC-2**, **RC-3** | Neither depends on the `nn` kernels. RC-3 must land before [W3]'s diarization deletions (L3-D*, L3-E) so hints are never without an implementation, and before L3-I1/RF-G touch `DiarOptions` (coordinate the struct) |
| **F2** | **RC-4** (RF-C's slot), then **RC-5** | After RF-T1's proto commit |
| **F3** | RC-5 finishes; legs C-2, C-3 | |
| **F4** | **RC-6** beside RF-R1/RF-R5 | RF-X's package removal (torch, scipy) needs RC-6 merged |

Against work already planned: BK-1 runs **before** [M0]'s I12 triage and feeds it (W-4 is its
first test); Wave E's re-match ([WE] LE-B) and [W4] L4-G's bands are unchanged by this plan and
gain the bank as their labelled check; [W3] L3-I2's rows for `clustering/similarity.py` and
`similarity_service.py` are executed by RC-6 instead.

**What replaces RF-C and RF-R5 as written:**

| [FP] text | Replaced by |
|---|---|
| RF-C "FP32 cosine GEMM in tiles (cudakit `MatmulPlan` with TF32 off; CPU fallback), condensed distances, `kodama` complete, `fcluster(distance)` equivalent; parity with scipy on CLU" | RC-2 + RC-4 (CPU, exact, component-wise, no N×N matrix) and RC-5 (GPU pair pass); the condensed matrix exists per component only |
| §3.1 row 16 metric "identical cluster labels; merge heights \|Δ\| ≤ 1e-6" | identical partition (X-1) with straddling pairs listed; heights are not compared across the two decompositions |
| §3.4 `Cluster` "bounded at 50,000 vectors per call" unary | client-streamed, `max_vectors` 1,000,000, `max_component` 32,768 |
| §5.2 set **CLU** "generated once, stored outside git" | the speaker bank (§A.4), with a committed manifest |
| RF-R5 "`clustering/similarity.py` → `Cluster`; `similarity_service.py` → numpy" | RC-6; RF-R5 keeps the media rewires and the remaining torch helper deletions |
| §3.1 row 5 "done (L1-E); M0" for within-file | plus RC-3 (hints, stored-artifact clustering) and legs C-1 |

---

# Part B: later-milestone backend speed work that belongs in v0.8.0

Source: `gh issue list --repo attevon-llc/OpenTranscribe --state open --limit 500` on 2026-12-05
(119 open: v0.7.0 53, v0.8.0 27, v0.9.0 6, v0.10.0 7, v0.11.0 5, v0.12.0 4, v0.13.0 7, v1.0.0 8,
unmilestoned 2) [M], `gh issue view` on each candidate, and
`docs-site/docs/developer-guide/roadmap.md`. Read-only: nothing was moved. The owner moves
milestones.

## B.1 Recommended to pull in

| # | Title (short) | Now in | Why it fits now | What it takes | Risk | Recommendation |
|---|---|---|---|---|---|---|
| **624** | Profile speaker-matching kNN at scale; decision-parity fixture | v0.12.0 | Its two measurable items need exactly what this plan builds: labelled real vectors (the bank) and an exact scorer to compare HNSW with. Wave E re-matches every speaker of every library in v0.8.0, so a kNN that decides differently from a scan would be found by users, not by us | RC-6's third commit (items 1–2). Item 3 (audit of `_propagate_profile_assignment` under bulk rename/merge/split) is a review, done by the F4 exit reviewer with the same fixture | Low. It may expose filtered-kNN recall misses, which is the point; a fix would be a follow-up | **Pull in** (all three items) |
| **882** | Port assign / smooth / segments / words to Rust behind golden fixtures | v1.0.0 | Mostly done already: `engine/crates/ot-engine-assemble` (assign, smooth, resegment, dedup, clamp, sentences, Punkt) with `tests/goldens.rs` was built by L2-D. The issue's "two implementations, two repos' CI" exception is void: diar-native is archived (D1) and [W3] deletes the Python copies | Restate acceptance as "golden fixtures byte-identical in the engine's CI; Python copies deleted by W3; the centroid-match row is served by the engine's `Embed`/index paths"; close when W3 merges. No new lane | None beyond W3's own | **Pull in and close with W3** |
| **1384** | Record where transcript chunking settings come from | none | RF-N moves chunk sentence splitting into the engine and RF-R4 changes the embedding provider, so every index is rebuilt or re-validated in v0.8.0; the versioned-index run record (#1232 A, v475) is the place to store chunk size, overlap, splitter and their source. Doing it later means a second pass over the same record | A small lane after RF-N (sonnet / medium): fields on the durable run record, the settings page line, a warning when current values differ from the index's. No migration beyond the run record's JSON [U: RF-N confirms] | Low | **Pull in** |
| **1055** (part) | Transcode undecodable video for playback | v1.0.0 | RF-M builds `Media.Rendition` on the sandboxed FFmpeg child. The issue's step 2 (remux `-c:v copy -c:a aac` for "picture plays, sound does not") costs the same CPU as the audio preview that already ships and is one more rendition profile in the code RF-M writes anyway | Add the remux profile and its size cap to RF-M's brief; `resolve_playback` prefers it. The opt-in x264/NVENC transcode (step 3) stays out: about one core-hour per hour of video, and NVENC needs the `video` driver capability on the one GPU that transcription needs | Low for remux (storage ≈ 1× the original, hence the cap). The transcode would compete with the pipeline for the card | **Split: pull the remux step into RF-M; leave the transcode at v1.0.0** |
| **1385** (part) | Load framework follow-ups | none | [W5] (local load and soak, the GA gate) is in v0.8.0 and needs two of the five items to judge the engine: OpenSearch k-NN stats in the load overlay (RC-6's latency table reads the same counters) and fault injection during load (engine restart, worker loss) | Fold those two into [W5]'s lanes. Leave the realistic dataset builder, Grafana dashboard, the multi-GPU overlay (GPU 2 is not ours) and Kubernetes runs | Low; no soak runs before Rust works (owner rule) | **Split: milestone the issue v0.8.0 for those two items, or file them as a W5 sub-issue** |

## B.2 Related, but should stay where they are

| # | Title (short) | In | Why it stays |
|---|---|---|---|
| 48 | Native Apple Silicon (Metal/CoreML) | v1.0.0 | Our kernels are CUDA; the stack is Docker on Linux, where neither MPS nor CoreML is reachable (#572's own correction). A second kernel backend is its own project |
| 879 | M2 Max engine bake-off | v1.0.0 | Needs hardware this host does not have |
| 283, 888 | Desktop app; desktop capability map | v1.0.0 | Depends on #48 and an in-process engine build |
| 864 | Helm chart | v1.0.0 | The engine's role split ([FP] §10.1) is what a chart will deploy, but Wave 6 (AWS, [W5]) is v0.8.x and the chart must wait for the role set to settle. Add a note on the issue that the chart models engine roles and keeps `replicaCount: 1` for the backend |
| 550 | Corpus-level speaker personas | v0.12.0 | A feature on top of profiles and an LLM; nothing in the engine changes its cost |
| 1252 | Speaker-pivoted fused search | v0.11.0 | Waits on document ingestion (#552) |
| 1132 | Voiceprint consent, retention, export | v0.9.0 | Policy and UI. Wave E already keeps the privacy invariants; nothing here gets cheaper inside the engine work. The bank holds only public-corpus vectors |
| 775 | exiftool CVEs (accepted risk) | v0.9.0 | Decided three times; its reopening trigger is a Debian fix. RF-X is the moment to re-check the image scan, not to replace the metadata reader [U: whether the sandboxed `ffprobe` covers the fields exiftool supplies] |
| 795 | Image signing and SBOM | v0.9.0 | Do it once, after RF-X has fixed the final image set (one backend image, the engine image) |
| 561 | Post-processing plugin hooks | v0.13.0 | An extension API over a pipeline that v0.8.0 is still reshaping; design it on the finished stage graph |
| 1136 | Capture system/tab audio in the browser recorder | v1.0.0 | Frontend capture; live (#69) does not depend on it |
| 46, 564, 797, 1150, 1347, 365, 560, 563, 565, 378–382, 562, 516, 546, 547, 552, 20, 98, 574, 796 | features, providers, compliance | later | Not backend speed, throughput, media or indexing work |

## B.3 Open in the v0.7.0 milestone, but touched by the engine (outside the question; noted so they are not built twice)

| # | Note |
|---|---|
| 1263 (choose the audio track to transcribe) | The engine contract already carries `audio_stream_index` on jobs and `Embed` (`engine.proto:158, 705, 781`). If it has not shipped in v0.7.0, implement it on the engine path only, not in the Python decoders W3 deletes |
| 1206 (duplicated transcription config defaults, shadowed env vars) | The engine config and the pipeline plan replace most of these reads; resolve it against the v0.8.0 config, or the cleanup is redone |
| 1328 (partial index for voice-made identities), 1337 (query review) | Wave E's re-match and RC-6's fixture load the speaker tables hardest; the index is worth having before the GE rehearsal |
| 1378 (object-storage HTTP pool smaller than concurrency) | The engine reads sources itself; the Python pool matters less after L2-F, but the fix is small and independent |

---

# C. Owner decisions (recommendation first)

| # | Question | Recommendation |
|---|---|---|
| **CD-1** | Keep within-file clustering inside speakrs on the CPU (no second implementation, no linkage kernel) unless leg C-3 shows clustering above 25% of diarization wall time on the 4.7 h file? | **Yes.** It is the community-1 recipe and v0.7.0's own code lineage; the only measured GPU linkage was slower than scipy |
| **CD-2** | Honour `num/min/max_speakers` in the Rust path in v0.8.0 (local speakrs branch, pyannote's KMeans semantics)? The alternative is removing the upload fields, since v0.8.0 deletes the only engine that honoured them | **Yes, honour them** |
| **CD-3** | Cross-file re-cluster keeps complete linkage at raw cosine 0.75, computed exactly; the FP16 branch is dropped; a different threshold or linkage only after the bank's AMI train/dev sweep, as its own decision? | **Yes** |
| **CD-4** | Build the `pairs` GPU kernel in v0.8.0 (RC-5) even if this host's libraries stay under the CPU crossover? | **Yes.** Rule 1 asks for our own kernels where the GPU helps, an organization-wide partition is where it does, and the kernel is a two-entry sibling of `topk`. The switch value comes from C-3 |
| **CD-5** | If W-4 shows speakrs' flat-cut rule differs from scipy's on real rows: change the local branch to scipy's rule? | **Yes if DER and JER on B3 and AMI test-16 are not worse; otherwise keep and document.** v0.7.0-native has the speakrs rule, v0.7.0-PyAnnote the scipy rule, so either choice is "parity" with one of them |
| **CD-6** | Mirror the bank to `/mnt/nas/opentranscribe-benchmarks/speaker_bank/` after each export (a write on the NAS), and fetch Earnings-21's audio (39 h, CC BY-SA 4.0) for within-file rows later? | **Mirror: yes. Earnings audio: after Rust works**; its speakers are file-local, so it adds DER rows only |
| **CD-7** | The v0.7.0 producer for chunk-level artifacts is the in-process PyAnnote fork at a213e319d (the only v0.7.0 engine that exposes them); the default native engine is stored as RTTM and centroids only. Acceptable as "the v0.7.0 baseline"? | **Yes.** Both are stored; gates read the native row for DER and the PyAnnote artifacts for stage parity |
| **CD-8** | Part B: move #624, #882 and #1384 into v0.8.0; split #1055 (remux now) and #1385 (two W5 items now)? | **Yes** as §B.1 |

---

# D. Estimates and items not verified

- All timing, memory and size figures in §A.3.2, §A.4.4 and §A.5.3 are [E] until legs BK-1 and
  C-3 record them. The 4,300-row figure for a 2-hour meeting scales one upstream measurement.
- [U] How often centroid-linkage inversions change the flat cut at 0.6 on real rows, and whether
  it explains any of I12 (C-1, W-4).
- [U] Whether speakrs' chunk layout equals pyannote's for the same audio (needed by W-3's
  Python-embeddings → Rust-clustering cell); RC-3 checks `chunk_start_s` equality and reports.
- [U] diar-native 0.5.0's execution mode and step in the v0.7.0 stack (recorded in the
  `v070-native` key by RC-0).
- [U] The exact gate-container invocation for the v0.7.0 producers (RC-0).
- [U] cudakit `MatmulPlan` operand types for the pair pass (RC-5); if only F16/BF16, ε = 2e-3
  applies as designed.
- [U] `linfa-clustering` against the pinned `ndarray` 0.17.2 (RC-3).
- [U] The engine's role-set spelling (RF-T1).
- [U] Frames per segmentation chunk (589 assumed) for the size table (RC-0).
- The paper citations in §A.2 were checked by title, authors and venue through a web search for
  VBx and for the complete-linkage speaker-attribution study; the others are standard references
  quoted from memory and should be confirmed by the lane that cites them in code comments.

# E. Sources

- **This repository (worktree `release/v0.8.0`):**
  `backend/app/services/clustering/{CLAUDE.md,similarity.py,recluster.py,recluster_groups.py,recluster_profiles.py,assignment.py,centroids.py,thresholds.py}`,
  `backend/app/services/speaker_matching/{CLAUDE.md,thresholds.py}`,
  `backend/app/services/diarization/CLAUDE.md`, `backend/app/transcription/CLAUDE.md`,
  `backend/app/services/opensearch_service/{clusters,matching,profiles,indices}.py`,
  `backend/app/tasks/transcription/embeddings.py`, `backend/app/utils/cosine_space.py`,
  `backend/app/core/{queues.py,constants.py}`, `backend/app/services/similarity_service.py`,
  `engine/crates/ot-engine-diar/src/{lib,backend,speakrs_backend,load,embed,types}.rs`,
  `engine/crates/ot-engine-assemble/{src,tests}`, `engine/crates/ot-engine-gpu/src/topk.rs`,
  `engine/kernels/manifest.toml`, `engine/proto/ot_engine/v1/engine.proto`, `engine/Cargo.toml`,
  `scripts/score_diar_parity.py`, `scripts/parity_gate.py`, `scripts/export_hypotheses.py`,
  `scripts/parity/{build_word_refs,schema,diar_metrics,report}.py`,
  `scripts/wn_oracle/{wn_common.py,leg-common.sh}`, `scripts/lib/gate-container.sh`,
  `tools/engine-spikes/py/embed_reference.py`, `tools/engine-spikes/crates/spike-diar/src/`,
  `docs/benchmark-corpus/{parity_ami_test16.json,parity_thresholds.json,embed_drift_windows.json,parity_refs.sha256}`,
  the `docs/design/v080_*.md` plans cited in the header.
- **Upstream clones (read-only):** avencera/speakrs `f359ab1` (0.8.1):
  `src/clustering/{ahc,vbx,plda}.rs`, `src/pipeline/{clustering,config,post_inference}.rs`,
  `src/pipeline/types/{data,speakers}.rs`, `src/lib.rs`, `fixtures/`, `CHANGELOG.md`;
  attevon-llc/diar-native `2da475c`: `vendor/speakrs/src/clustering/ahc.rs`,
  `docs/DETAILED_SPECS.md`, `Cargo.toml`; `kodama` 0.3.0 (`README.md`, `src/{lib,method}.rs`).
- **Python environment (`backend/venv`):** `pyannote/audio/pipelines/clustering.py`
  (4.0.5.dev18+ge3924b4fc); scipy 1.18.1 (`linkage`, `fcluster`, run for §A.3.3); scikit-learn
  1.9.1; safetensors 0.8.0; `models/huggingface/hub/models--pyannote--speaker-diarization-community-1/snapshots/3533c8cf…/config.yaml`.
- **Data (read-only):** `/mnt/nas/datasets/speech/{README.md,MANIFEST.tsv,ami,icsi}`,
  `/mnt/nas/opentranscribe-benchmarks/earnings/…/earnings21/`,
  `/mnt/nvm/repos/transcribe-app/benchmark/{diarization-boundary,parity_refs,test_audio}`.
- **Papers and documentation:** Landini et al., VBx, arXiv:2012.14952 and BUTSpeechFIT/VBx;
  Ghaemmaghami et al., Computer Speech & Language 2016 (ScienceDirect S0885230816300638) and
  ICASSP 2012 (DOI 10.1109/ICASSP.2012.6288841); Müllner, arXiv:1109.2378; Bredin, Interspeech
  2023; Plaquet and Bredin, Interspeech 2023; Ioffe, ECCV 2006; Amigó et al., Information
  Retrieval 2009; Bagga and Baldwin 1998; the pyannote/speaker-diarization-community-1 model
  card; scipy `cluster.hierarchy` reference; docs.rs for kodama 0.3.0 and safetensors 0.8.0;
  the safetensors format documentation.
- **GitHub (read-only):** issues #48, #550, #561, #572, #624, #775, #795, #864, #882, #1055,
  #1132, #1180, #1206, #1231, #1252, #1263, #1328, #1337, #1378, #1384, #1385 of
  attevon-llc/OpenTranscribe.
