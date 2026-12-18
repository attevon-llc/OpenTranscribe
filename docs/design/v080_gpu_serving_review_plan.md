# v0.8.0 GPU serving: throughput, shared model serving and packages: review and plan

Status (2026-12-09): partly merged into the December release (`integration/dec-next`); the plan body is unchanged.
Merged: R1 to R4 and R6 (RES-A), M3, M4 and R5 (`1856531d8`), the per-host tune file (`268527494`), VAD and decode overlap
(`a7405ad49`). Not merged: W1 to W7, M1 and M2 (lane GS-W), and the GPU session steps 1 to 7 have not been run.
Written (2026-12-08, host local time) from the `int-next` tree at
`e9468e60e`, the vendored `scriptrs-0.5.1` / `speakrs-0.8.1` / `cudakit-0.3.0` /
`cudakit-cudarc-0.19.10` sources, the local clones under `/mnt/nvm/repos/{scriptrs,speakrs,cudakit}`,
and the measured results in the main checkout's `.claude/work/` (`m2a`, `m2b`, `m3`, `m4`, `gpu0`,
`realapp`, `streaming-parity`) and `docs/results/benchmarks/v080/`. No GPU, container or stack was
used for this review. Line numbers are those of `e9468e60e`; re-check them before editing.

It builds on `docs/design/v080_live_latency_review_plan.md` (live latency; lanes LIVE-M, LIVE-S,
LIVE-X in flight) and does not repeat it. Where this plan touches live, it says only what that
plan does not.

Evidence tags: **[measured]** = a number in a results file named beside it; **[code]** = read in
the named file during this review; **[doc]** = read on the cited page during this review (the
fetch tool summarises pages, so quotes are near-verbatim); **[estimate]** = derived here from
measured numbers and shapes, formula given; **[unverified]** = from memory, check before relying
on it.

## Top 5 findings, ranked by expected gain x certainty

1. **In the default pipeline (Parakeet + diarization) most GPU time is speakrs' embedding
   network, and it runs untuned.** Diarization is about 500-560x real time on the RTX 3080 Ti
   against about 2,200x for Parakeet (measured on the A6000, which runs this pipeline at the
   3080 Ti's speed) [measured], so it is roughly 70-80 % of that pipeline's GPU time
   [estimate], and 85-95 % of diarization's GPU time is the embedding trunk [measured, GPUM]. The
   engine is wired for speakrs' tune file (config key, compose env, load check) but no step ever
   writes it: `models/engine/tune/` is empty and `tune_cuda` is called only by a spike [code].
   speakrs ships built-in recipes for the T4, A100, RTX 4060 Ti / 4090 / 5060 Ti / 5090 only
   [code, doc]; the 3080 Ti, A6000, A10G and L4 run class defaults with no FP16 trunk layers.
   Upstream's own recipes report 7-12 % from the FP16 trunk on Ampere / Ada class cards and 1.67x
   on the T4 against FP32 [code: recipe summaries]. speakrs' `cuda-fast` mode (2 s step, 1.9x on
   upstream's benchmark at +0.4 pp DER on VoxConverse [doc]) has never been measured here.
   Expected: +5-15 % diarization speed from the tune file (medium certainty on size, no accuracy
   policy change), and up to about +60 % pipeline throughput from `cuda-fast` as an opt-in if AMI
   DER stays inside the existing `diar.*` bound.
2. **Native Whisper computes word timing by replaying every window one token per decode step.**
   After the beam search, the best hypothesis is fed again, teacher-forced, one token per step,
   in a 5-row group of the same lane [code: `lane/driver.rs` `retire_replay`, `lane/replay.rs`].
   CTranslate2, whose `align` this reproduces, runs it as one forward pass over the whole
   sequence, batched across segments [doc: `whisper.cc` v4.8.4; faster-whisper 1.2.1
   `find_alignment`]. Decode steps are 52 % of turbo's GPU kernel time [measured, quantization
   plan 1.1] and far more for the deep-decoder models (whole-job speed: medium 118x against
   turbo 216x [measured, m4]; large-v3 at batch 3 about 58x once its wait and load are taken off
   [measured, realapp]). Expected: about 20-25 % less GPU time per window for turbo and 40 %
   or more for medium / large [estimate]; measure the replay share first (two counters), then
   build a one-pass alignment.
3. **A job's wall time is mostly CPU, and its stages run strictly one after another.** Decode
   finishes, then the Silero scan runs, then ASR starts; `VadPool::scan` refuses a recording
   still being written although `VadScan::advance` was built for a growing spool [code]. Quiet
   host: VAD 0.9-3.1 s and decode 0.55-1.6 s per file against ASR 1.4-3.6 s (Parakeet)
   [measured]. Loaded host: the VAD is 80-90 % of a job's wall [measured, GPUM]. Compressed
   input decodes at 208-257x per decoder [measured, S8], slower than every GPU stage. No GPU
   kernel work on ASR can shorten this; overlapping decode, VAD and planning can, with identical
   results. Expected: 25-45 % less wall per file [estimate]; no change to saturated throughput.
4. **Shared serving loses more to policy than to kernels.** All [measured, realapp] and [code]:
   a model switch waits the full `admission.load_wait_s` (30 s) whenever a never-loaded model
   needs room an idle model holds (the waiver needs a measured load time); a lane leased small
   stays small (medium.en at batch 1 beside an idle 3.2 GB model: 46x against 118x); a workspace
   allocation that fails at run time fails the job instead of evicting an idle model; live
   Nemotron lost the first 30 s of every session waiting for idle batch models; 3.1 GB stayed
   with the process after everything but speakrs was evicted; Whisper's feed is one FIFO across
   classes, so live and interactive windows wait behind a long bulk backlog [code]. Ollama, Ray
   Serve and Triton have no minimum residency that makes a waiting request wait on an idle model
   [doc]. Also: native Whisper cannot load on a T4 (the sm_75 "unfused path" the comments name
   does not exist [code]), and every profile but the 3080 Ti's leaves the device PCM arena off,
   so mel features round-trip through the host there [code].
5. **There is no package to adopt; the remaining GPU work is hygiene inside our own crates.**
   The engine already has what CTranslate2, NeMo, Triton and vLLM publish: FP16 tensor-core
   GEMMs through cuBLASLt with tuned, batch-invariant algorithms, an encoder at 80-90 % of the
   card's FP16 peak [measured], a FlashAttention-2-style tensor-core encoder attention kernel,
   CUDA graphs for decode steps, device-side beam search, a continuous-batching decode lane,
   batched label-looping TDT decoding on the device, a Triton-style batcher and class queue.
   TensorRT, ONNX Runtime, Riva / NIM, CUTLASS, MPS, MIG, NVDEC, cuBLASLt epilogues and INT8 as a
   default were each evaluated and are not recommended (section 3). What is left: `ot-whisper`
   copies through pageable memory everywhere (the plan's own G5 gate asks for zero pageable
   transfers), the device thread does host work between checks (the GPU is busy 78 % of the ASR
   stage [measured]), and CUDA's memory-pool counters, which would replace the hand-kept lease
   numbers that were wrong four times in three days, are unused.

---

## 1. Batch throughput: where the time goes

### 1.1 The whole job

`jobs/work.rs` runs `recognise` and `diarize` with `tokio::try_join!` on the finished PCM
[code: `engine/crates/ot-engine-server/src/jobs/work.rs:117-205`]. `recognise` scans the VAD
first (`asr/recognise.rs:351` calls `vad.scan(&*pcm, &cancel)`), then queues windows. `scan`
"scans the whole of a finished recording" and returns an internal error when the recording is
"still being written" (`asr/vad.rs:120-140`). So per job: decode, then (VAD, then ASR) beside
diarization.

| Stage | Where | Rate or time | Evidence |
|---|---|---|---|
| Decode + resample | sandboxed ffmpeg child, one per job, `decode.concurrency` = 3 on the 3080 Ti | WAV: 0.55-1.6 s per 600-2,268 s file; MP4 / AAC: 208-257x per decoder | [measured] `docs/results/benchmarks/v080/preliminary-speed.md`; profile comment S8 |
| VAD (Silero v6, CPU pool) | `ot-engine-vad`, encoder passes parallel, LSTM recurrence sequential | 650-720x quiet (0.92 s / 600 s, 3.14 s / 2,268 s); 17-41 s for a 17-minute file at host load 45-69 | [measured] preliminary-speed; GPUM README |
| ASR, Parakeet v2 | scriptrs | 2,234x excluding the VAD (A6000, one file per process) | [measured] `gpu0-results.md` 2c |
| ASR, Whisper turbo beam 5 | `ot-whisper` | ASR stage 108.2 s for 34,830 s = 322x (3080 Ti); whole job 216-224x | [measured] `m2a-results.md`, `m4-results.md` |
| Diarization GPU half | speakrs, one whole file per unit | 1.5 s / 1,049 s, 6.0 s / 3,991 s = 665-700x; embedding is 85-95 % of it | [measured] GPUM README |
| Diarization CPU half (AHC, PLDA, VBx) | clustering pool, overlaps the next file's GPU work | 0.7-2.5 s alone, up to 8 s under host load | [measured] GPUM README |
| Whole app, 20 files at once, Parakeet + diarization | | 358x (3080 Ti), 382x (A6000) | [measured] `m3-results.md`, `m2b-results.md` |

Readings:

- **Saturated throughput is GPU-bound and the GPU is mostly diarizing.** With speakrs at about
  500-560x under load (S1: 475-498x; T15: 66 whole-file units averaging 3.56 s each, for files
  averaging about 1,994 s) and Parakeet at about 2,200x, the two together bound the pipeline at
  1 / (1/530 + 1/2200) = about 430x [estimate]; 358-382x was measured. Embedding throughput is
  flat over batch size (420 windows/s at 1 to 32 [measured, S14]) and cross-file batching gains
  nothing (S1: 475-498x at 1 file per unit, 519-521x at 2-3), so the card is saturated by one
  file's embedding. The A6000 is no faster than the 3080 Ti (84 against 80 SMs): more VRAM buys
  residency, not throughput.
- **Per-file latency is CPU-bound.** For a Parakeet job the GPU stage on the critical path
  (ASR, 1.4-3.6 s) is no longer than the CPU stages before it; for a compressed 43-minute file,
  decode alone (about 10 s) is longer than everything the GPU does.
- **For Whisper, ASR is the larger GPU consumer** (turbo: 322x against diarization's 500-700x),
  and for the deep-decoder models it is the only one that matters (whole job: medium 118-120x
  [measured, m4]; large-v3 at batch 3: ASR stage 65.1 s for 1,581 s of audio, of which 38 s were
  wait and load, so about 27 s of work, about 58x [measured, realapp]).

### 1.2 Native Whisper (`ot-whisper`)

Kernel-level profile on record (turbo, IS1009a, 24 windows, beam 5, RTX 3080 Ti; `nsys profile
--trace cuda --cuda-graph-trace node`, `.claude/work/design-archive/v080_quantization_plan.md`
section 1.1) [measured]:

| Part | Share of GPU kernel time |
|---|---|
| Encoder GEMMs + cross K/V projection (cuBLASLt, `sm80_xmma_gemm_*`) | 34.5 % |
| Encoder attention (`wattn_enc_flash_f16`) | 8.3 % |
| Encoder other (bias, LayerNorm, GELU, conv, mel) | 5.1 % |
| Decode-step attention (`wdec_cross_pv`, `wdec_cross_scores`, `wdec_self_attn`) | 22.6 % |
| Decode-step GEMMs | 14.8 % |
| Decode-step search (`wsearch_*`) | 11.3 % |
| Decode-step other | 3.3 % |

Kernel time is 78 % of the engine's ASR stage on that file (2.34 of 3.0 s). The encoder linears
run at about 56 TFLOP/s, "about 80-90 % of the RTX 3080 Ti's dense FP16-with-FP32-accumulate
tensor peak" (same section). No profile exists for a deep-decoder model, for Parakeet or for
speakrs inside the engine.

What the code does (all [code]; paths under `engine/crates/ot-whisper/src/` and
`engine/kernels/ot-whisper-kernels/src/`):

| Topic | State | Where |
|---|---|---|
| GEMMs | cuBLASLt `MatmulPlan` only, FP16 operands, FP32 accumulate, one tuned algorithm per (site, n, k, types) for every row count (contract BI-1) | `cuda/gemm.rs:44-84`, `cuda/invariant.rs:1-37` |
| Bias, GELU | separate kernels; cuBLASLt's bias epilogue held "until a kernel leg has shown them bit-equal"; GELU is exact erf (cuBLASLt's is the tanh form) | `cuda/gemm.rs:8-12` |
| Encoder attention | tiled, online-softmax kernel on `mma.sync.m16n8k16` with `ldmatrix` and `cp.async`, sm_80 and newer only | `wattn/flash.rs` |
| Encoder launch | eager, about 406 launches per turbo pass, no graph ("would save little") | `cuda/encoder.rs:16-17, 356-508` |
| Decoder | self-attention KV cache `[layers][R][T][d]` FP16 with a `hist` table (no cache copies on beam reorder); cross K/V computed once per window; cross-attention is three scalar FP32 kernels, no tensor cores | `cuda/state.rs:56-59`, `wdec/*.rs`, `cuda/decoder.rs:187-330` |
| Search | beam, greedy, sampling, rules, log-softmax and top-k all on the device | `wsearch/*.rs` |
| Graphs | one captured graph per span (1, 2, 4, 8 groups) of `steps_per_check` = 8 steps | `cuda/lane.rs:181-240` |
| Host syncs | none inside a graph; per check 3 D2H + `synchronize`; per finished window 8 D2H + sync, then alignment (H2D, `walign`, 2 D2H, sync) | `cuda/state.rs:205-279`, `cuda/align.rs:160-168` |
| Copies | `memcpy_htod` / `memcpy_dtoh` on `Vec`: pageable everywhere | `cuda/state.rs:74-94` |
| Streams | one stream for the model; the encoder runs before decode on it | `kernels.rs:175`, `lane/driver.rs:306-346` |
| Mel | device kernels; from device PCM pages only where `gpu.pcm_arena_mb > 0` (3080 Ti profile only), else PCM up, features down to the host, converted, up again | `mel/device.rs:300-349`, `config/defaults.toml:25`, `config/profiles/rtx3080ti-12g.toml:46` |
| Alignment | teacher-forced replay, one token per step, in a lane group; DTW on the host, on the device thread | `lane/driver.rs:481-506`, `lane/replay.rs`, `align/dtw.rs:58` |

Achieved against theoretical:

- Encoder: at the FP16 roofline. Only a different arithmetic moves it, and INT8 was measured:
  +12 % whole-job speed and -450 MiB but +0.18 pp pooled WER and +0.64 pp on the worst file,
  over the +0.1 pp bound [measured, `m2a-results.md` item 4]. Default stays FP16.
- Decode: cross-attention reads each window's cross K/V (1500 x 1280 FP16 for K and for V =
  7.7 MB per window per layer) at every step [estimate from shapes]. It is a memory-bandwidth
  cost proportional to the number of group-steps, so the lever is fewer steps, not a faster
  kernel. The replay roughly doubles the group-steps of every window (hypothesis W1 below).
- 22 % of the ASR stage is not kernel time: the device thread reads state, runs DTW and segment
  assembly (`ot-engine-asr/src/whisper/native/exec.rs:714-724`), admits windows and, on the host
  feature path, featurises, with nothing queued across the check boundary.

Comparison with CTranslate2 / faster-whisper [doc]:

| Published technique | Source | Ours |
|---|---|---|
| FP16 / INT8 compute types, tensor cores | CTranslate2 quantization and performance pages | FP16 on cuBLASLt; INT8 W8A8 built and measured, not default |
| Batched windows (`BatchedInferencePipeline`, VAD chunks batched) | faster-whisper README | continuous decode lane, 8 groups x 5 rows, shared by all jobs |
| Word timing in one batched forward pass (`align(features, start_sequence, text_tokens, num_frames)` called once per batch; `(*_decoder)(input_ids, lengths, state, logits, &attention_weights)` once) | CTranslate2 `ctranslate2.models.Whisper.align`; `src/models/whisper.cc` v4.8.4; faster-whisper 1.2.1 `transcribe.py` `find_alignment` | **one token per step, per window: the gap** |
| Flash attention | CTranslate2 changelog: added 4.2.0, dropped from the Python package in 4.4.0 for "minimal performance gain" | our encoder kernel exists and is 8.3 % of GPU time; nothing to gain |
| CUDA graphs | not found in CTranslate2's docs | decode steps are graphs |
| Speed reference | faster-whisper README: large-v2, RTX 3070 Ti, beam 5, batch 8 FP16: 17 s for its benchmark file | not comparable (model, card, audio); ours is 322x for turbo with word timing |

### 1.3 Parakeet (scriptrs 0.5.1 + patches U1, U15, U17-U21)

[code] `~/.cargo/registry/src/*/scriptrs-0.5.1/src/cuda/`: FP16 encoder linears through
`cublasGemmEx` (FP16 inputs, FP32 compute), own subsampling and depthwise kernels, a fused
relative-position attention kernel on sm_80+, the whole encoder pass captured as a graph per
(bucket, batch) shape; TDT greedy decoding is batched label-looping on the device (up to
`decoder_rows` = 64 rows that refill), 16 steps per graph, about one host read per 16 steps;
log-mel on the CPU (4 workers) into write-combined pinned staging.

This is the design NVIDIA describes for NeMo's fast path: half precision, batching, CUDA graphs
and label-looping [doc: NVIDIA blog "Accelerating Leaderboard-Topping ASR Models 10x with NVIDIA
NeMo"; Bataev et al., arXiv 2406.06220: label-looping "up to 2.0X faster" than standard batched
decoding at batch 32]. The model card reports RTFx 3,380 at batch 128 on unnamed hardware [doc:
`nvidia/parakeet-tdt-0.6b-v2`]; we measured 2,234x on an A6000 for single files. Parakeet is
about 15-20 % of the default pipeline's GPU time, so nothing here is a priority. Small items,
all upstream's code:

- Joint GEMMs are FP32 without TF32 even when the encoder is FP16 (`cuda/decoder.rs:553-561`).
- PTX only, JIT on first load (proposal U9).
- Upstream has unmerged branches that fuse decode-step kernels and encoder activations and tune
  the linears (`fuse-kernels`, `wip/fuse-encoder-gemm-activations`, `wip/cuda-tune-linears`,
  `wip/shared-encoder-arena` in the scriptrs clone's remotes). Do not duplicate them: after the
  release, when upstream tags them, move the pin, rebase our patches and re-measure.

### 1.4 Diarization (speakrs 0.8.1 + patch U16)

[code] Segmentation (PyanNet, FP32, batch 32 windows, 10 s windows at a 1 s step) and embedding
(WeSpeaker ResNet34 multi-mask: 36 trunk convolutions, TF32 on this profile, 32 chunks x 3
masks, double-buffered) run on separate streams; filterbank on the device; clustering on the
CPU. Kernel choice per layer is "matching user tune file > built-in kernel recipe > device-class
or portable kernel default > library fallback" [doc: `/mnt/nvm/repos/speakrs/docs/cuda.md`].

- Built-in recipes exist for exactly eight device points: RTX 4060 Ti (two), 4090, 5060 Ti,
  5090, Tesla T4, A100 PCIe and SXM4 [code: `src/inference/cuda/implementation/policy.rs:49-58`].
  They match "on the exact device name and SM count" [doc]. Of our profile cards only the T4 has
  one.
- "FP16 is eligible only in TF32 mode, including on supported devices without an FP16 startup
  recipe. Recipes remain startup defaults, not limits on the tuning choices." [doc] So on the
  3080 Ti, A6000, A10G and L4 the FP16 trunk tiles are reachable only through a tune file.
- What the recipes measured upstream [code: `Recipe::summary`]: 4060 Ti 52.30 to 48.35 s
  (7.6 %); A100 23.64 to 21.98 s (7.0 %) and 8370 to 7731 ms (7.6 %); 5090 31.0 to 27.3 s, then
  27.0 to 25.7 s with FP16 Winograd; T4 154.5x against 92.2x for the FP32 driver.
- The tuner: "warm-up passes, alternating candidate order, and median CUDA-event times"; "only
  fixed pins with reviewed end-to-end accuracy are eligible"; "There is no automatic tuning at
  startup"; a file is used only when device name, compute capability, SM count, driver release,
  library versions or driver-only mode, speakrs version, embedded artifact digest and accuracy
  policy version all match [doc]. The library API is `speakrs::inference::cuda::{tune_cuda,
  CudaTuneOptions}` [code: `src/inference/cuda/tuning.rs:24-134`].
- Engine side [code]: `[models.speakrs-community1] tune_file = "/models/engine/tune/speakrs.json"`
  (`config/defaults.toml:210-211`), `SPEAKRS_CUDA_TUNE_FILE` set by `deploy/compose/docker-compose.engine-gpu.yml:39`
  and the scale overlay, `LoadReport::tune_file_active` (`ot-engine-diar/src/load.rs:222-224`).
  `tune_cuda` has one caller, `tools/engine-spikes/crates/spike-diar/src/bin/spike-speakrs-tune.rs`.
  `scripts/ops/download-models.sh:272` creates `engine/tune/`; the main cache's is empty. The S1
  profile rows name no tune file. Plans X11, S1 and proposal U10 intended this ("Run the tuner on
  the 3080 Ti, ship the tune file"); it was not done. Shipping a file cannot work in any case:
  the key includes the driver release, so the file must be written on the host that serves.
- `mode = "cuda-fast"` is a config value today (`defaults.toml:202`, `load.rs` `Mode::CudaFast`);
  no row measures it.

Achieved against theoretical: 420 ten-second windows per second through the trunk [measured];
tensor-core use is TF32 only, FP16 nowhere on our cards; SM occupancy is not measured. The first
step of the GPU session is an `nsys` kernel summary of one diarization (section 4).

### 1.5 Text encoders, alignment, gender, VAD

[code] `ot-encoder` / `ot-nn`: cuBLASLt plans, FP16 storage with FP32 arithmetic, one captured
graph per pass shape, Whisper's flash attention reused per row length. GLiNER (PII) runs FP32
with TF32 off because FP16 missed its 2e-3 span-probability bound
(`ot-engine-text/src/native/placement.rs:30-33`); TF32 was not tried there and is a cheap
experiment (section 3, C12). The VAD is on the CPU by design (`ot-engine-vad/src/silero.rs`).
These are not on the transcription critical path except the VAD (finding 3).

### 1.6 Hypotheses to test

| # | Hypothesis | Supports it | Falsifies it | Measured by |
|---|---|---|---|---|
| D1 | A speakrs tune file on the 3080 Ti selects FP16 trunk tiles and speeds diarization by 5 % or more with DER and vectors unchanged within bounds | upstream recipes on 4060 Ti, A100, 5090 | tuner selects the defaults; or vectors drift past 0.999 | session step 2 |
| D2 | `cuda-fast` gives 1.6x or more diarization speed on AMI with DER and JER inside `diar.*` (0.005 abs) | upstream 1.9x at +0.4 pp on VoxConverse | AMI DER rises more | session step 3 |
| W1 | Replay group-steps are 40-50 % of all decode group-steps, so one-pass alignment removes 20-25 % of turbo's GPU time and more for deep decoders | code path; CTranslate2 does one pass | counters show under 20 % | lane GS-M counters, session step 4 |
| W2 | Moving host work off the device thread and reading state through one pinned copy closes most of the 22 % non-kernel time of the ASR stage | 78 % figure | time is in `synchronize` waiting for the graph, not host work | `whisper_check_seconds{phase}` in session step 4 |
| J1 | Overlapping the VAD with decode removes min(decode, VAD) from every job's wall with bit-identical probabilities | `VadScan::advance` design; Silero doc comment on pool independence | block boundaries change bits | lane GS-J test; session step 5 |
| R1 | Idle-model eviction without the 30 s wait removes the 31-33 s model-switch waits and the lost first 30 s of live Nemotron | realapp timeline | waits come from elsewhere | session step 6 |

---

## 2. Shared model serving

### 2.1 What exists (all [code], `engine/crates/ot-engine-gpu/src/` unless named)

- **Registry and governor.** One `EvictingGovernor` per card; a lease is a ledger entry
  (`Weights | Workspace | Index`); usable bytes are `vram_budget_mb - headroom_mb -
  reserved_external_mb - pcm_arena_mb` (`governor.rs:104-116`); `lease()` checks the ledger and
  then `cuMemGetInfo`. What other processes hold comes from NVML each second
  (`nvml.rs:348-361`). Whisper's size is analytic (`ot_whisper::residency::resident_bytes`);
  Parakeet, speakrs, streaming and the live speakrs copy use static `vram.*_mb` config.
- **Admission and eviction.** Lazy models load on first use; room is made from idle cached
  workspaces, then idle lazy models by class rank and recency, only past `min_residency_s`
  (120 s) unless waived (`registry/policy.rs` `waived`: waited `load_wait_s` = 30 s, or more than
  twice the model's *measured* load time); Whisper is leased "the largest batch that fits"
  (`registry.rs:897-914`, `residency.rs` `fit_lane`); the idle reaper unloads after
  `text.idle_evict_s` = 900 s.
- **Scheduler.** Classes Live > Interactive > Bulk > Backfill in one `ClassQueue` per model,
  round-robin over a fairness key inside a class, backfill keeps 5 %; a Triton-style batcher per
  model (`batcher.rs`: preferred sizes, `max_batch`, `max_queue_delay_us` = 0 everywhere); one
  runner thread and one CUDA stream per model; models run concurrently on separate streams of
  one context.
- **One copy of weights.** One registry entry per model; batch jobs and live re-decode windows
  share it. Live has its own copies where the owner allowed it: the streaming model per
  lookahead and a second pinned speakrs copy.
- **Multi-GPU.** One engine process per card; engines heartbeat to Redis; the backend routes by
  capability, loaded model, free audio seconds and queue depth (`backend/app/engine_client/fleet.py`,
  held lanes MULTI / MULTI2). No in-process multi-device, no work stealing.
- **Card classes.** Profiles for 12, 16 (T4), 24 (L4, A10G) and 48 GB (A6000) and `vram-4g`;
  model rows (lane 8 x 5, Whisper batch 12, Parakeet 32, lazy residency) are identical on every
  GPU profile; unknown cards get a derived provisional profile. No shipped 8 GB class.

### 2.2 Against vLLM, TGI, Triton, Ollama and Ray Serve

| Practice | Source [doc] | Applies to ASR? | Ours |
|---|---|---|---|
| Continuous batching: new requests join a running batch between decode steps | TGI launcher (`--max-waiting-tokens`, `--waiting-served-ratio`); vLLM | Yes for autoregressive decoders | Whisper lane refills rows every `steps_per_check` = 8 steps; Parakeet decoder rows refill; streaming batches sessions. Done. `steps_per_check` 4 / 8 / 16 was planned (WN plan LN-H) and never measured: session step 4 |
| Dynamic batcher: preferred sizes, `max_queue_delay_microseconds`, priority levels, queue timeouts | Triton batcher page | Yes for encoders | `batcher.rs`, delays 0 (a file's windows arrive together, measured S14). Done |
| Priority scheduling; preempt the lowest priority on memory pressure | vLLM `--scheduling-policy`; architecture overview | Priority yes; preemption only between steps | Classes exist; **Whisper's feed defeats them** (2.3 a) |
| Paged KV cache (blocks allocated as sequences grow) | vLLM PagedAttention | Marginal: ASR rows are at most 448 tokens | Fixed `[layers][R][448][d]`; matters only for 32-layer decoders on 12 GB (section 3, C14) |
| One model per server, fixed share of the card (`--gpu-memory-utilization`) | vLLM engine args | No: we serve about 25 small models on one card | Registry with leases; the right shape for ASR |
| Several loaded models; load on demand; when memory is short "all new requests will be queued until the new model can be loaded. As prior models become idle, one or more will be unloaded to make room"; idle unload after 5 minutes by default | Ollama FAQ | Yes | Same shape, but with a 120 s minimum residency and a 30 s wait that the comparators do not have (2.3 b) |
| Model multiplexing with LRU eviction and routing to the replica that has the model | Ray Serve model multiplexing | Yes for the fleet | Fleet routing prefers "has the model loaded". Done (held lanes) |
| Explicit load / unload, instance groups (one instance per GPU by default), rate limiter | Triton model management and configuration | Partly | One engine per card; no explicit pin / warm API beyond `residency` |
| Sequence batcher for stateful streams | Triton batcher page | Yes for streaming ASR | scriptrs `StreamingModel` slot arenas; covered by the live plan |
| MPS, MIG for multi-tenant cards | NVIDIA MPS and MIG guides | No: one process; MIG lists none of our cards | Not used (section 3) |

### 2.3 Gaps (each [code]; evidence where measured)

a. **Whisper feed is FIFO across classes.** `Feed::pump`
   (`ot-engine-asr/src/whisper/native/feed.rs:56-97`) walks jobs oldest first and returns at the
   first `SubmitError::Busy`. When the bulk class queue (256 windows, about 2 h of audio) is full,
   every later job waits in `waiting` behind the head job, including class-Live AlignAtt windows
   and interactive jobs whose own class queues have room. Parakeet has per-job rotation
   (`parakeet/rotation.rs`); Whisper has none. Not exercised by any measurement so far (the
   Whisper live rows ran beside a batch that drained in 3 minutes).
b. **Idle models hold memory that waiting work needs.** `waived()` lifts the minimum residency
   only after `load_wait_s` or twice a measured load time; a model that has never loaded in this
   process has none, so its request waits 30 s [measured, realapp: tiny 33 s, large-v2 33 s,
   large-v3 31-32 s, live Nemotron 30 s with audio dropped]. `take_workspace` evicts with
   `waived = false` and otherwise returns `Shrink`, which failed two Parakeet jobs outright while
   idle models sat beside it [measured, realapp bug 1; code `registry/policy.rs` `take_workspace`].
c. **A lane leased small stays small.** `lease_fitting` picks fewer groups when eviction is
   blocked, the lane is built at that shape for the whole residency, and `ClassCap` only shrinks
   (`caps.rs:1-8`). medium.en ran at batch 1 at 46x beside an idle model [measured, realapp].
d. **Unload runs under the registry mutex** (`UNLOAD_TIMEOUT` 60 s, `registry/policy.rs:310`),
   and `WorkGuard::drop` takes the same lock (`registry.rs:377-384`), so every model's
   completion bookkeeping waits on another model's free.
e. **Static sizes drift and memory is not returned.** The speakrs lease was short by 722-771 MiB
   three times and the live copy by 323 MiB [measured, m3, m4, realapp]; after the reaper unloaded
   everything but speakrs the process still held 5,556 MiB against 2,400 at start [measured,
   realapp step 6]. In a container NVML shows no own PID, so own use is taken as the leased sum
   and everything else the process holds counts as "external" and is taken off the budget each
   second (`nvml.rs:342-351`). Only speakrs exports a lease-error gauge.
f. **No pre-warm.** Whisper and Parakeet are `lazy` on every profile; the first Parakeet job
   took 13.5 s against 7.2 s warm [measured, preliminary-speed]; the registry's measured load
   time is not exported and not persisted.
g. **Missing serving metrics**: evictions, load duration, time spent in registry `Wait`,
   Whisper queue seconds in Prometheus, resident-model gauge for streaming models
   [code; realapp bug 5].
h. **T4.** `DeviceEncoder::new` calls `EncoderAttention::load(runtime, ATTN_WARPS)?`
   (`ot-whisper/src/cuda/encoder.rs:237`); the `wattn` area embeds only its sm_80 variant
   (`kernels.rs:160-166`); the two comments that say a failed load "selects the unfused path"
   are the only mentions of such a path in the crate. On sm_75 the Whisper model cannot load,
   while `config/profiles/t4-16g.toml` ships Whisper rows. Not run on a card; reproducible on
   the 3080 Ti by limiting the cudakit tier.
i. **Profiles do not use the card.** `pcm_arena_mb` is 0 on every profile but the 3080 Ti's; a
   48 GB card keeps every ASR model lazy.

### 2.4 Live: only what the live plan does not have

- Gap (a) above delays live Whisper windows; the live plan's G lanes assume the scheduler's
  order holds.
- The live-open cap limits the encoder batch per admit, not the decode groups in flight:
  `run_continuous` admits up to the cap and loops while room remains (`runner.rs:428-446`).
  Effect unmeasured; give it to the live plan's lane G1.
- Live diarization and `Embed` call speakrs once per window, each call ending in a blocking
  download (`ot-engine-diar/src/speakrs_backend.rs:152-220`), because speakrs' batched
  `run_windows` is private and its CUDA `embed_batch` loops (`embedding/cuda.rs:168-171`).
  Tick cost therefore grows with sessions. Proposal U11 covers `embed_batch` only (5.3).
- A streaming session that needs its model waits behind idle batch models (gap b).
- The speakrs clone has `ot/v080-stream-priority` (`5e7973a`) with no ledger row yet; lane
  LIVE-S owns it.

---

## 3. Packages and techniques: evaluated

Constraints: Rust, no Python, nothing hand-rolled that a maintained library does, bit-identity
contract BI-1 for Whisper. Ranked by expected gain x certainty; "adopt" rows feed section 5.

| # | Candidate | What it is / docs | Have it? | Expected gain | Risk | Effort | Verdict |
|---|---|---|---|---|---|---|---|
| C1 | speakrs tune file per host | `tune_cuda` library API, `docs/cuda.md` | wired, never written | +5-15 % diarization [estimate from upstream recipes] | low: only reviewed pins; vectors must stay within 0.999 cosine | small, engine only | **Adopt** (lane GS-D) |
| C2 | speakrs `cuda-fast` (2 s step) | speakrs README "Choosing a mode" | config value, unmeasured | diarization up to 1.9x; pipeline about +60 % [estimate] | DER / boundary accuracy | config + measurement | **Measure, then offer as opt-in** |
| C3 | One-pass alignment (CTranslate2's method) | `whisper.cc` `align`; faster-whisper `find_alignment` | no | turbo -20-25 % GPU per window, deep decoders -40 % or more [estimate] | word times move by rounding; new decode path | medium-high, engine only | **Adopt after counters confirm** (lane GS-W) |
| C4 | Pinned host buffers + one copy per check | CUDA guide: async copies need "pinned and page-locked" buffers, else the copy is synchronous; cudarc `PinnedHostSlice` | scriptrs and `ot-engine-gpu` yes, `ot-whisper` no | part of the 22 % non-kernel ASR time; meets gate G5 | low | small | **Adopt** (GS-W) |
| C5 | Overlap decode, VAD and planning | none needed; `VadScan::advance` | no | -25-45 % wall per file [estimate] | low: same probabilities | medium, engine only | **Adopt** (lane GS-J) |
| C6 | CUDA memory-pool counters and trim | CUDA driver API `cuMemPoolGetAttribute`: `USED_MEM_CURRENT` "Amount of memory from the pool that is currently in use by the application", `USED_MEM_HIGH`, `RESERVED_MEM_CURRENT`; `cuMemPoolTrimTo`; `RELEASE_THRESHOLD` | cudarc already allocates with `cuMemAllocAsync` from the default pool (`cudakit-cudarc-0.19.10/src/driver/safe/core.rs:868, 1606-1629`); attributes unused | exact own-use figure in containers, lease drift for every model, the 3.1 GB retention diagnosed | low, read-only at first | small | **Adopt** (lane GS-R) |
| C7 | Device PCM arena on every GPU profile | existing `gpu.pcm_arena_mb` | 3080 Ti only | removes the mel host round trip on T4, L4, A10G, A6000 | budget must still fit | config | **Adopt** (GS-R) |
| C8 | Multi-stream overlap of encode and decode in Whisper | CUDA streams | one stream | none in saturation: the encoder alone fills the card (56 TFLOP/s) | breaks ordering assumptions | medium | No |
| C9 | CUDA graph for the Whisper encoder | CUDA graphs guide: "CPU launch costs are reduced" | no, decided | about 406 launches x a few microseconds against about 33 ms of GPU work per window [estimate] | none | small | No (decision stands) |
| C10 | cuBLASLt bias / GELU epilogues | cuBLAS docs (epilogue list read through a search summary) | no, decided | one launch per GEMM; GELU epilogue is not erf | breaks bit baselines | small | No (decision stands); scriptrs' own branch notes a fused activation epilogue ran 1.5-2x slower |
| C11 | INT8 / FP8 weights per card | CTranslate2 quantization page; cudakit U14 | INT8 built | +12 % job speed, -450 MiB | +0.18 pp WER, over bound | done | Operator opt-in only, as shipped. FP8 not evaluated: no measured need |
| C12 | TF32 for GLiNER | cuBLAS `CUBLAS_TF32_TENSOR_OP_MATH`: "Enable acceleration of single-precision routines using TF32 tensor cores" | off | PII stage only | span-probability bound 2e-3 | config + one parity run | Measure in the session if time allows |
| C13 | GPU VAD on existing `ot-nn` kernels (`nconv`, `nlstm`) | our kernels; speakrs' `spk_lstm_recurrence` pattern | no | removes the VAD from the CPU under host load | probabilities no longer bit-equal to v0.7.0's; a frame at 0.5 can flip | medium | Only if C5 leaves the VAD on the critical path |
| C14 | Paged self-attention KV cache | vLLM PagedAttention | fixed 448 positions per row | large-v3 lane -1.9 GB at 8 groups (kc + vc are 2 x 32 x 40 x 448 x 1280 x 2 B = 2.9 GB) [estimate] | kernels index through a page table; graphs need fixed addresses | high | Not now; revisit if large models on 12 GB matter |
| C15 | TensorRT through a Rust binding | TensorRT support matrix lists C++ and Python APIs only | no | unknown; engines are per card and per TensorRT version | no maintained Rust binding found; loses BI-1 and our word timing | high | No |
| C16 | ONNX Runtime CUDA / TensorRT EP (`ort` crate) as a fallback path | `ort` 2.0.0-rc.15 wraps ONNX Runtime 1.31; EP options `trt_fp16_enable`, `trt_cuda_graph_enable` | removed on purpose (v0.8.0 keeps no second runtime) | none on supported cards | a second copy of weights, a second code path, a release candidate crate | medium | No. It would be the only route to Whisper on sm_75 without our own kernel; see GS-W6 for the chosen route |
| C17 | Riva / Speech NIM | Riva release notes 2.17.0 (Whisper, Parakeet offline on Triton + TensorRT); NIM needs NVIDIA AI Enterprise for production | no | n/a | licence, container, Python-free rule | n/a | No |
| C18 | CUTLASS via bindings | header-only C++ templates; no Rust binding found on crates.io | cuBLASLt already selects `cutlass::Kernel2<*gemm*>` kernels (nsys names) | none | C++ build in the kernel toolchain | high | No |
| C19 | MPS | "MPS is useful when each application process does not generate enough work to saturate the GPU" | one process | none | second context costs fixed VRAM | n/a | No |
| C20 | MIG | supported-GPU list: A100, A30, H100 class, RTX PRO Blackwell; none of 3080 Ti, A6000, T4, L4, A10G seen | n/a | n/a | n/a | n/a | Not available |
| C21 | NVDEC / GPU audio decode | Video Codec SDK lists video codecs only; DALI's audio decoder backend is "cpu" | n/a | n/a | n/a | n/a | Does not exist. Audio decode stays on the CPU; raise `decode.concurrency` with the GPU rate |
| C22 | GPU mel / resample | ours: `wmel` kernels; cuFFT rejected for image size | Whisper yes; Parakeet CPU (proposal U4); resample in ffmpeg | Parakeet front end off the CPU | upstream change | upstream | Keep U4 as is |
| C23 | FlashAttention-style encoder kernel | Dao et al., arXiv 2205.14135 and 2307.08691 | yes | n/a | n/a | n/a | Done. LN-H "warps 4 vs 8" never measured: session step 4 |
| C24 | Stream-ordered allocator | CUDA guide: `cudaMalloc` / `cudaFree` "causes the GPU to synchronize across all executing CUDA streams" | already in use through cudarc where the device supports pools | the live plan's item 12 is partly moot; what is unmeasured is whether a pool release at eviction stalls streams | n/a | n/a | Measure with C6 |

---

## 4. Guardrails and measurement

### 4.1 Guardrails for every speed change

| Change | Must hold | Check |
|---|---|---|
| Anything in `ot-whisper` | BI-1: a window's result does not depend on its neighbours | `engine/crates/ot-whisper/tests/batch_invariance_gpu.rs`, `ot-engine-asr/tests/native_concurrency_gpu.rs`, `ot-whisper-bench determinism --device cuda`, `tests/cuda_lane_gpu.rs` |
| One-pass alignment (GS-W1) | tokens and scores bit-identical to before (the search is untouched); alignment matrix within the `walign` kernel tolerance class; word start within 100 ms on AMI dev not below 69.0 % - 0.5 pp for turbo (M-4 row) | `tests/kernels_gpu.rs` + `tests/kernel_tolerances.toml`; `wn.align_identical.*`, `wn.ami_test16.beam5.word_start_*` in `docs/results/benchmark-corpus/parity_thresholds.json`; session step 7 |
| Pinned copies, host work off the device thread, feed order (GS-W2-W4) | results bit-identical | same BI-1 tests; AMI dev turbo WER must print 27.84 % / 23.58 % (M-2A, M-3 and M-4 agree to two decimals) |
| VAD overlapped with decode (GS-J) | probabilities bit-identical to a scan of the finished file | new test in `ot-engine-vad/tests/scan.rs`; `scripts/bench/model_parity/run-model-parity.sh --model silero-vad` |
| speakrs tune file (GS-D) | DER collar 0.25 and JER each within 0.001 abs of the untuned run on AMI test16; vector cosine tuned against untuned min 0.999 (the S4 floor); short-clip top-1 within 1 clip of 314 | `scripts/bench/score_diar_parity.py`; `spike-embed-drift`; `scripts/bench/voiceprint-short-clip-eval.sh` |
| `cuda-fast` | `diar.der_collar_0.25` and `diar.jer` (`max_delta_abs` 0.005) against the `cuda` run on AMI test16 and ICSI s8; speaker count per file unchanged on at least 15 of 16 | `scripts/bench/score_diar_parity.py`, `scripts/bench/parity_gate.py --family diar` |
| Registry policy (GS-R) | no job fails for memory while an idle lazy model is resident; no model is evicted while it has work | registry unit tests on the fake device; session step 6 |
| Profiles | `ot-engine config check` passes for every shipped profile and class | `ot-engine-config` tests |

Datasets: AMI dev (18 meetings, the M-series set; list `.claude/tmp/gpu0-session/ami_dev.tsv`,
references `benchmark/parity_refs/ami`), AMI test16 and ICSI s8
(`docs/results/benchmark-corpus/parity_ami_test16.json`, `parity_icsi_s8.json`), baseline-3
(`parity_baseline3.json`). AMI and ICSI are CC BY 4.0; Karpathy is a local fixture only.

### 4.2 One GPU session, GPU 1 (RTX 3080 Ti), about 5 hours

Run by the coordinator after lanes GS-M, GS-D, GS-J, GS-R and GS-W (steps W2-W4, W6, W7) are
merged into the integration branch; W1 needs step 4's numbers first. Join it to the live plan's
session (its 6.8) if both are ready: same stack, same builds. Host rules: `orphan-check.sh` at
start and end, the shared heavy lock, one stack at a time on GPU 1, never GPU 0 or 2 without the
owner's word.

```bash
REPO=/mnt/nvm/repos/transcribe-app
TREE=$REPO/.claude/worktrees/<integration tree>          # the merged tree
OUT=$REPO/.claude/tmp/gs-session && mkdir -p "$OUT"
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_FORBIDDEN_GPUS=0,2
export HOST_COORD_DIR=$HOME/host-coord CARGO_TARGET_DIR=$REPO/.claude/tmp/cargo-target/gs
LOCK="flock -o -s $HOME/host-coord/heavy.lock nice -n 19"
MODELS=$REPO/models/engine
```

**Step 0, builds (CPU, before taking the card).**

```bash
cd "$TREE/engine" && cargo fetch --locked
$LOCK scripts/lib/engine-patched-cargo.sh "$TREE/engine" "$OUT/patched" \
  build --release -j 12 -p ot-whisper-bench --features kernels
$LOCK cargo build --release --locked -j 12 -p ot-engine-bench --bins
(cd "$TREE/tools/engine-spikes" && $LOCK cargo build --release -p spike-diar --features cuda-rtx30)
cd "$TREE" && ENGINE_BUILD_JOBS=16 $LOCK ./opentr.sh start dev --fresh gs --port-offset 1900 --gpu-device 1 --build
```

`engine-patched-cargo.sh` restores `Cargo.lock`; if a lane changed its arguments, follow its
header. Stop the stack (`./opentr.sh stop --fresh gs`) before any step that runs a host binary
on the card: a second engine process does not fit on 12 GB (M-4 item 3a).

**Step 1, kernel profiles (30 min).** Whisper, as the quantization plan did, for turbo, medium
and large-v3 (the exports under `$MODELS/whisper-native/<id>/<revision>`):

```bash
W=$REPO/benchmark/results/v080/baseline3/33957b930/fw/windows
for M in whisper-large-v3-turbo whisper-medium whisper-large-v3; do
  D=$(ls -d $MODELS/whisper-native/$M/* | grep -v -- '-i8$' | head -1)
  timeout 1800 /usr/local/cuda/bin/nsys profile --trace cuda --cuda-graph-trace node -o "$OUT/nsys-$M" \
    "$CARGO_TARGET_DIR/release/ot-whisper-bench" transcribe --model "$D" --windows "$W" \
    --tokenizer "$D/tokenizer.json" --recordings IS1009a --beam 5 --device cuda --device-mel --device-pcm \
    --tune-dir "$OUT/tune" --tune --out "$OUT/wb-$M"
  /usr/local/cuda/bin/nsys stats --report cuda_gpu_kern_sum --format csv "$OUT/nsys-$M.nsys-rep" > "$OUT/kern-$M.csv"
done
```

(The oracle windows are large-v3-turbo's faster-whisper windows; for another model they are the
same audio windows, which is what a kernel profile needs. If the tokenizer file is not in the
export directory, take the model's Hugging Face `tokenizer.json`.) Diarization:

```bash
SPK=$(ls -d $MODELS/speakrs/* | head -1)
timeout 1800 /usr/local/cuda/bin/nsys profile --trace cuda --cuda-graph-trace node -o "$OUT/nsys-diar" \
  "$TREE/tools/engine-spikes/target/release/spike-speakrs-diarize" \
  --corpus-file "$TREE/docs/results/benchmark-corpus/parity_baseline3.json" --audio-dir /mnt/nas/datasets/speech \
  --out-dir "$OUT/diar-prof" --mode cuda --math tf32 --batch-files 1 --models-dir "$SPK"
/usr/local/cuda/bin/nsys stats --report cuda_gpu_kern_sum --format csv "$OUT/nsys-diar.nsys-rep" > "$OUT/kern-diar.csv"
```

(The spike workspace's target directory follows `CARGO_TARGET_DIR` when it is exported; use that
path. `--audio-dir` is the directory the manifest's `filename` values are relative to.)
Record: share of GPU time per kernel family, GPU busy share (kernel time / wall), for each. Pass:
the tables exist; no bound. They replace every [estimate] in section 1.

**Step 2, speakrs tune (D1, 40 min).** With the stack stopped:

```bash
ot-engine models tune --set diar --dry-run        # in the engine image, GPU 1 only: prints the candidate table
ot-engine models tune --set diar                  # writes <models root>/tune/speakrs.json
```

(`models tune` is lane GS-D's command; run it through the same `docker run` wrapper M-4 used for
its cell engine, `.claude/tmp/m4/livecap/ot-engine-m1.sh`, pointed at the `gs` image.) Then start
the stack and run diarization-only cells (`asr.family = EXTERNAL`) with and without the file
(move it aside and restart the engine for the "without" leg) through the committed probe:

```bash
$REPO/backend/venv/bin/python "$TREE/scripts/bench/wn_oracle/engine_concurrency_probe.py" \
  --grpc <engine ip>:8711 --http http://<engine ip>:8710 --secret-file <stack secret> --gpu 1 --engine-pid <pid> \
  --audio <id>=<scratch path> ... --group solo-<id>=<id> ... --group c4=<4 ids> --out "$OUT/diar-<leg>.json"
python3 "$TREE/scripts/bench/score_diar_parity.py" --hyp "$OUT/diar-<leg>/hyp" --ref "$TREE/benchmark/parity_refs/ami" \
  --out "$OUT/scores_diar_<leg>.json" --rttm-root /mnt/nas/datasets/speech
```

over AMI test16 (the probe's flags for a diarization-only job and for writing hypotheses are in
its `--help`; if it cannot write `ot-parity-hyp/v1` turns, use `spike-speakrs-diarize` for the
scored legs, with `SPEAKRS_CUDA_TUNE_FILE` set or unset, and the probe for speed inside the
engine). Vector drift: `spike-embed-drift --mode s4` on `docs/results/benchmark-corpus/embed_drift_windows.json`
with and without the file. Pass: `/healthz` shows the tune file active and the load log names
"tune file" as the source of at least one layer; diarization GPU seconds
(`ot_engine_model_compute_seconds{model="speakrs-community1"}` difference) at least 5 % lower on
the c4 cell, median of 3; DER and JER within 0.001 abs; cosine min at least 0.999. If the speed
criterion fails but nothing regresses, keep the command and report the number; if cosine fails,
the tune file is not used and the row says why.

**Step 3, `cuda-fast` (D2, 30 min).** Operator file with `[models.speakrs-community1] mode =
"cuda-fast"`, engine restarted; the same cells and scoring on AMI test16 and ICSI s8, plus the
60-file T15 batch (M-3's bL set) for whole-app throughput. Pass to offer it as an opt-in:
diarization GPU seconds at least 1.6x lower; `python3 scripts/bench/parity_gate.py --family diar` green
against the `cuda` run (0.005 abs on DER collar 0.25 and JER); whole-app batch throughput at
least 1.3x the `cuda` run. Never a default without the owner's decision; record the per-file
speaker counts beside it.

**Step 4, Whisper lane (W1, W2, 45 min).** Stack up, AMI dev through the M-4 harness
(`.claude/tmp/m4/asr/run.sh`, promoted to `scripts/` by lane GS-M) for turbo, medium and
distil-large-v3, scraping `/metrics` before and after each. Read:
`ot_engine_whisper_lane_group_steps_total{kind}` (replay share = replay / (search + replay +
prompt)); `ot_engine_whisper_check_seconds{phase}` sums against
`ot_engine_model_compute_seconds{op="decode"}`; `ot_engine_pcie_copies_total{memory="pageable"}`
(must be 0 after W2). Then `native.steps_per_check` = 4, 8, 16 (operator file, one meeting set
each) and, if lane GS-W exposes it, attention warps 4 against 8. Decision rule for W1: build the
one-pass alignment if the replay share of group-steps is at least 30 % for turbo; otherwise
record the number and close W1. Pass for W2-W4: turbo WER prints 27.84 % / 23.58 %, words timed
100 %, ASR stage sum at least 8 % below M-2A's 108.2 s on the same 18 meetings (quiet host; say
the load).

**Step 5, job overlap (J1, 20 min).** `engine_concurrency_probe.py` solo cells for IS1009a,
ES2004a and Bro011 as WAV and as AAC-in-MP4 copies (`ffmpeg -c:a aac`, made once under `$OUT`),
Parakeet and turbo. Pass: per-job wall is at most max(decode, VAD) + ASR + 0.5 s where it was
decode + VAD + ASR; transcripts byte-identical to the pre-merge solo run of the same files.

**Step 6, serving (R1, 45 min).** Repeat realapp's steps 3, 4 and 6 (`.claude/tmp/realapp/ra.py`,
`s4.sh`): model switches large-v3, distil-large-v3, medium.en, tiny, large-v2, turbo; live
Nemotron and live Parakeet beside two uploads; 20 minutes idle. Pass: no model switch waits more
than 2x that model's load time + 2 s; medium.en loads at batch 8 or is regrown to it within one
idle period; no job fails with `out of device memory`; a Nemotron session's first final arrives
within 5 s of its first audio with idle batch models resident; after the reaper,
`ot_engine_vram_bytes{kind="pool_reserved"}` is within 500 MiB of its value at ready, and the
pool figure plus a constant explains nvidia-smi's process figure. Feed check: 60 bulk uploads
on the Whisper family, then one live Whisper session; pass: `ot_engine_model_queue_seconds`
for class `live` on the Whisper model stays under 1 s p95 while the bulk queue is full. T4
check (no T4 here): `OT_WHISPER_REQUIRE_GPU=1 cargo test -p ot-whisper --features kernels --test
sm75_tier_gpu` (lane GS-W6) passes with the tier limited to sm_75.

**Step 7, closing rows (40 min).** AMI dev family table again for turbo, medium,
distil-large-v3 and large-v3 (M-4's command), and T15 B and LB with the default family. Pass:
WER per model equal to M-4's to two decimals; within-100 ms not below M-4's minus 0.5 pp;
whole-app Parakeet batch at least 358x x 1.05 with the tune file; nothing in the engine log at
ERROR. Write `$REPO/.claude/work/gs-results.md`; commit measured rows to
`docs/results/benchmarks/v080/gs/` and to the profile comments (date, command, figure).

### 4.3 Optional A6000 window (GPU 0 or 2, only when the owner lends it; about 90 minutes)

`models tune` on the A6000 (its own file; feeds U10's data); the same step-2 A/B; `pcm_arena_mb`
and pinned residency of Parakeet v3 + turbo measured (cold first job against warm; card memory
at ready); the a6000-48g profile's provisional rows replaced by measured ones. Pass: as steps 2
and 6, and `ot-engine config check` green on the measured profile.

---

## 5. Execution plan

Rules for every lane (owner's standing rules): one lane = one worktree under
`<repo>/.claude/worktrees/<name>` on its own branch from the integration branch; light checks
only (unit tests of touched crates through `scripts/engine/engine-cargo-hook.sh test` with
`OT_ENGINE_TEST_FFMPEG="$(scripts/engine/engine-test-ffmpeg.sh)"`, hooks through
`scripts/dev/safe-precommit.sh run --files <paths>`); no GPU, container or stack; conventional
commits, one scope; never `--no-verify`; build output in
`CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<lane>`; shared dependencies, no installs in a
worktree. Each lane reads the docs of the crates it touches for the pinned version and cites the
pages in its commit messages. Every step names the test that must be watched failing first.
Before starting, read the tail of `.claude/work/HANDOFF.md`: lanes fixing realapp's bugs may
already hold GS-R's files.

Order: GS-M first (everything is judged with it), then GS-D, GS-J, GS-R and GS-W steps 2-7 in
parallel (disjoint files except where noted), merge, the GPU session, then GS-W1 if step 4 says
so, then upstream patches.

### 5.1 Lane GS-M: metrics and harness (sonnet, medium effort)

| Step | Files | Change | Red-first test |
|---|---|---|---|
| M1 | `engine/crates/ot-engine-core/src/metrics.rs`, `metric_labels.rs`; `ot-whisper/src/observe.rs`, `lane/driver.rs` (`retire`, `retire_replay`, the prompt feed in `lane/check.rs`) | counter `ot_engine_whisper_lane_group_steps_total{model,kind=search\|replay\|prompt}`: group-steps a group spent in each state, added at every check | `lane/tests.rs` on the fake stepper: a window of N text tokens with alignment reports replay steps = its replay sequence length and search steps = the search's; fails today (no counter) |
| M2 | same + `ot-engine-asr/src/whisper/native/exec.rs` | histogram `ot_engine_whisper_check_seconds{phase=wait_graph\|read_state\|deliver\|admit\|featurise}` around the phases of one lane advance | unit test with a fake device that sleeps in `deliver`: the phase sum equals the advance wall within 5 % |
| M3 | `ot-engine-gpu/src/registry.rs`, `registry/policy.rs`, `ot-engine-core/src/metrics.rs` | `ot_engine_model_load_seconds{model}`, `ot_engine_model_evictions_total{model,reason=room\|idle\|workspace}`, `ot_engine_registry_wait_seconds{model}`; streaming models set `ot_engine_model_loaded`; one INFO line per load and eviction for every family | registry tests on the fake device assert the series after a load, a wait and an eviction |
| M4 | `ot-engine-gpu/src/cuda.rs`, `device.rs`, `fake.rs`, `nvml.rs` | read the default pool's `CU_MEMPOOL_ATTR_USED_MEM_CURRENT`, `USED_MEM_HIGH`, `RESERVED_MEM_CURRENT` (cudarc `result::get_default_mem_pool`, `result::mem_pool::get_attribute`) into `ot_engine_vram_bytes{kind=pool_used\|pool_used_high\|pool_reserved}`; no behaviour change | fake device returns scripted values; test that the gauges carry them. GPU check in session step 6 |
| M5 | `scripts/` (new `engine-asr-runs.py` from `.claude/tmp/m4/asr/asr_runs.py`, with `--help`, a header and a unit test of its retry and scoring glue under `backend/tests/unit/`) | the AMI-dev driver becomes committed tooling (owner rule: a check done by hand is automated) | its unit test |
| M6 | `ot-engine-core` metrics docs, `docs-site` metrics table if generated | list the new series | the docs drift check |

Note for readers of existing numbers: `ot_engine_model_compute_seconds{op="encode"}` is taken
without a synchronise (`lane/driver.rs:343`), so it is enqueue time; the encoder's GPU time
lands in the next decode observation. Say so in the series' help text (M6); do not add a sync.

### 5.2 Lane GS-D: speakrs tune file (sonnet, medium effort; engine only)

| Step | Files | Change | Red-first test |
|---|---|---|---|
| D1 | `ot-engine-diar/src/tune.rs` (new), `lib.rs`; `ot-engine-server/src/models_cli.rs` (`ModelsCommand::Tune`), `models/` | `ot-engine models tune --set diar [--dry-run]`: calls `speakrs::inference::cuda::tune_cuda(&CudaTuneOptions { model_dir, output_path: Some(config tune_file), device: 0, dry_run, include_library: false, segmentation_math, embedding_math })` with the configured math, prints the table, writes the configured `tune_file`. Refuses when the card has other users (NVML used above the idle level + 256 MiB) or when another engine holds the engine's lock, because the tuner's doc says "The caller must serialize GPU benchmarking against other workloads". CUDA builds only | CLI test: `models tune` without the cuda feature exits with the typed "not built for CUDA" error; argument test for `--dry-run` not writing (fake tuner behind a trait) |
| D2 | `ot-engine-server/src/diar/speakrs.rs`, `provenance.rs` / `/healthz` | report `diar.tune = active \| absent \| rejected` from `LoadReport::tune_file_active` and the file's presence; INFO line with the count of layers by source if speakrs exposes it, else the three states | health test with a scripted `LoadReport` |
| D3 | `scripts/ops/download-models.sh`, `scripts/lib/engine-overlay.sh`, `opentr.sh` (`engine-tune` subcommand), docs | after provisioning on a CUDA host, when the tune file is absent and the card is idle: run `models tune --set diar` in the engine image under `timeout 900`; a failure is a warning, never a failed install. `./opentr.sh engine-tune [--fresh <name>]` runs it on demand. Docs: `docs-site/docs/` engine operations page says when to re-run (driver or engine upgrade: speakrs rejects the file by its key) | `backend/tests/unit/tooling/test_opentr_engine_overlay.py`-style test of the new subcommand's compose invocation; `shellcheck` hook |
| D4 | `engine/config/defaults.toml` comment at `mode`, `docs-site` | document `cuda-fast` with the measured row once step 3 has run; no default change | config docs test |

Docs to read and cite: speakrs `docs/cuda.md` (Tuning, Accuracy rules, Tune files), speakrs
README "Choosing a mode", `tuning.rs` item docs.

### 5.3 Lane GS-J: overlap decode and VAD (sonnet, high effort; engine only)

| Step | Files | Change | Red-first test |
|---|---|---|---|
| J1 | `ot-engine-vad/tests/scan.rs` | test: a scan advanced over a spool that grows in uneven steps gives the same `VadFrames` bits as a scan of the finished spool (model = the real Silero when `OT_ENGINE_TEST_MODELS` is set, else the scripted model) | expected green at once: it proves the property the lane relies on; if red, stop and report |
| J2 | `ot-engine-server/src/asr/vad.rs` | `VadPool::scan_growing(pcm, cancel)`: loops `VadScan::advance`, waiting on the spool's progress signal (find it in `ot-engine-audio/src/spool.rs`; add a `Notify`-based wait if there is none) with a bounded wait; `scan` stays for finished recordings | test with a writer thread: `scan_growing` returns the finished scan's frames; today's `scan` on the same input returns the "still being written" error |
| J3 | `ot-engine-server/src/ingest/`, `jobs/request.rs` (`Planned`), `asr/recognise.rs:340-360` | start the VAD scan when decode starts (blocking pool), carry its `JoinHandle` in `Planned`; `recognise` awaits it instead of scanning; a job without ASR starts none | pipeline test with the fake decoder: stage timing shows `vad` ending no later than decode's end + one block; result equals the serial pipeline's |
| J4 | `jobs/work.rs` stage timing | `vad` records the scan's own wall; a new `asr_wait_vad` is not needed if `asr` keeps meaning "after the VAD" | existing timing tests |

Out of scope: incremental window planning (the Whisper planner applies faster-whisper's
whole-file rules) and starting diarization before decode ends (speakrs takes a whole file).
Standards: blocking work on the blocking pool, bounded waits, no `unwrap` (`engine-clippy`).

### 5.4 Lane GS-R: registry policy and profiles (opus, high effort; engine only)

| Step | Files | Change | Red-first test (fake device, `ot-engine-gpu` tests) |
|---|---|---|---|
| R1 | `registry/policy.rs` (`waived`, `evict`), `registry.rs` | an idle lazy model's minimum residency is waived at once when the waiter's class outranks the idle model's class, and for any waiter after 2x an *estimated* load time when none is measured (estimate = the loader's `weights_bytes` at a per-card rate persisted beside the tune files, seeded at 500 MiB/s) | a never-loaded model needing an idle model's room loads within 2x its estimate, not `load_wait`; a Live waiter evicts an idle Bulk model immediately |
| R2 | `registry/policy.rs` (`take_workspace`) | on a workspace miss, evict idle models with the waiver before returning `Shrink`; when nothing is evictable return a retryable busy (`RESOURCE_EXHAUSTED` with `RetryInfo`), never a job failure. Backend side: confirm `engine_task` treats it as retry-later (`backend/app/engine_client/errors.py`) | workspace request beside an idle lazy model succeeds; without one, the error is the busy kind |
| R3 | `registry.rs` (`lease_fitting`), `registry/reaper.rs`, `ot-engine-asr/src/whisper/native/loader.rs` | a model resident below its configured lane is marked `degraded`; when it is idle and the larger lane's bytes are available, it is reloaded at the larger shape (bounded: once per `min_residency_s`); `ClassCap` regrows after a successful unit at the capped size for N units | degraded entry regrows when room appears; never while it has work |
| R4 | `registry/policy.rs:300-320`, `registry.rs:377-384` | unload outside the registry mutex: mark `Evicting`, release the lock, unload, re-lock to finish | a loader whose unload blocks does not delay another model's `WorkGuard::drop` |
| R5 | `nvml.rs:342-361`, `governor.rs:489-495` | own use = the pool's `RESERVED_MEM_CURRENT` (M4) plus the context constant measured at start, wherever NVML shows no own PID; the lease-error gauge for every model from pool `USED_MEM_HIGH` deltas around its load and first unit; after an eviction call `cuMemPoolTrimTo(pool, 0)` only if session step 6 shows retained pool memory | scripted fake: external is not inflated by own unleased memory |
| R6 | `engine/config/profiles/{t4-16g,l4-24g,a10g-24g,a6000-48g}.toml`, `ot-engine-config/src/derived.rs`, tests | `gpu.pcm_arena_mb = 512` (provisional, listed in `class_sources`) wherever the budget check still passes; on 24 and 48 GB profiles `residency = "pinned"` for Parakeet v3 and the Whisper slot (provisional); the derived rule applies both when the sum fits | `config check` test over every shipped profile; a derived 8 GB card keeps arena 0 and lazy |
| R7 | `engine/config/classes/` | a shipped `vram-8g` class only after the session measures it (GPUM measured a 7,812 MiB budget running turbo at lane 8 before the live speakrs copy existed); until then no file | - |

Docs to cite: Ollama FAQ (queue until the model can load; unload idle models to make room),
Triton model management, the CUDA driver API memory-pool page.

### 5.5 Lane GS-W: Whisper lane (opus, high effort; engine only)

| Step | Files | Change | Red-first test |
|---|---|---|---|
| W2 | `ot-whisper/src/cuda/state.rs` (`put`, `get`, `read_state`, `read_group`, `write_groups`), `cuda/align.rs`, `cuda/encoder.rs:301-344` | page-locked staging through cudarc `PinnedHostSlice` (the pattern of scriptrs' `HostStaging` and `ot-engine-gpu/src/staging.rs`; check `ot-engine-server/tests/layering.rs` before depending on `ot-engine-gpu`); `read_state`'s three copies become one packed record, `read_group`'s eight become one; every copy counted in `ot_engine_pcie_copies_total{memory}`; fix the comment in `lane/device.rs:11-14` | fake-device test: one download per check, one per finished window; a GPU test that the pageable counter stays 0 over a transcribe |
| W3 | `ot-engine-asr/src/whisper/native/exec.rs:395, 714-724` | `deliver` (DTW, segments, word assembly) runs on the engine's CPU pool; the device thread hands it the read buffers and advances the lane; results still leave in window order per job | fake device with a slow `deliver`: the lane advances while it runs; order test |
| W4 | `ot-engine-asr/src/whisper/native/feed.rs` | one waiting queue per class (or skip jobs whose class is `Busy`), pumped independently; within a class, round-robin over jobs so one long file cannot hold the class (the rule of `parakeet/rotation.rs`) | feed test: bulk class full, a Live job submits: its windows enter the batcher; fails today |
| W6 | `ot-whisper/src/cuda/encoder.rs:237`, `kernels/attn.rs`, `kernels.rs:160-166`; new `tests/sm75_tier_gpu.rs` | first the GPU test that opens the runtime with the tier limited to sm_75 and loads the model (red today). Then the unfused encoder attention the comments promise, on the documented library route: scores and values through cuBLASLt batched products with a row-softmax kernel (scriptrs' sm_75 attention is the pattern: `scriptrs-0.5.1/src/cuda/encoder/attention.rs`), FP16, under BI-1 (one algorithm per product key). If the product owner prefers, the alternative is to refuse Whisper on sm_75 at `config check` with a message and remove the Whisper rows from `t4-16g.toml`; decide before coding | the tier test; `batch_invariance_gpu.rs` extended to the unfused path |
| W7 | `engine/config/defaults.toml:368` comment ("CTranslate2's pool"), `derived.rs:190-206` | config check and derived profiles sum the analytic `resident_bytes`, as the runtime leases | config test: the check's Whisper figure equals `resident_bytes` for the slot's lane |
| W1 (after session step 4) | `ot-whisper/src/lane/replay.rs`, `lane/driver.rs` (`Group::Replaying`, `retire_replay`), `cuda/align.rs`, `cuda/decoder.rs`, `cuda/lane.rs`, `kernels/dec*.rs`, `reference/align.rs`; kernels `wdec/attn.rs`, `wdec/cross.rs` | one-pass alignment: the replay sequence (start sequence, `<\|notimestamps\|>`, text, `<\|endoftext\|>`) goes through the decoder once with one row per position, the cross K/V slot of its window read once, the alignment heads' attention written where `walign` reads it, token probabilities gathered as `wsearch_token_prob` does. Read `wdec/attn.rs` first: if the `hist` table lets rows of one step read each other's freshly written K/V (row t reads positions 0..t), the existing kernels serve with a different launch plan; otherwise a causal self-attention launch is the one new kernel. The beam lane then never holds a replaying group. Keep the stepwise replay only as the reference in `reference/` | host reference test: one-pass alignment equals the stepwise reference within the `walign` tolerance class on the synthetic model; `lane_synth.rs` word times equal; counters show zero replay group-steps |

Docs to cite: CTranslate2 `whisper.cc` `align` (v4.8.4) and the Python `Whisper.align` page;
CUDA programming guide (asynchronous execution: pinned memory); cudarc 0.19 `driver::safe`.

Not in this lane, by earlier decision (do not reopen without new evidence): cuBLASLt epilogues,
an encoder graph, per-row-count GEMM algorithms, INT8 as a default, TF32 or cuFFT for mel.

### 5.6 What goes upstream (local patches with ledger rows; PRs after the release)

Every row follows `engine/upstream/UPSTREAM_PRS.md` and `pins.toml` (branch `ot/v080-<topic>` in
the clone, patch file, sha256, `cargo xtask upstream check --offline --local`), held until the
release.

| Item | Crate | What | Trigger |
|---|---|---|---|
| U10 (exists, data only) | speakrs | recipes for the RTX 3080 Ti and, if measured, the A6000, from the tune files of session steps 2 and 4.3, with the tuner's table and our DER rows | after the session |
| U11 (exists) + extension | speakrs | batched CUDA `embed_batch`, and a public batched entry for segmentation windows (today `run_windows` is private), so a live tick is one call for all sessions | when the live plan's session shows diar tick growing with sessions |
| Stream priority | speakrs | lane LIVE-S owns it; add its ledger row there | in flight |
| scriptrs kernel fusion and linear tuning | scriptrs | nothing from us: upstream's own branches. After upstream tags them, move the pin, rebase U1-U21, re-run S9 rows | upstream release |
| Per-model memory pools | cudakit | only if R5 shows the default pool's counters are not enough: a `MemPool` option on `Gpu::open` (`cuMemPoolCreate`, `cuMemAllocFromPoolAsync`) so each model's use and cap are exact | after session step 6 |
| Engine-only (not upstream) | - | tune command and provisioning, VAD overlap, registry policy, feed order, pinned staging, one-pass alignment, sm_75 path, profiles, metrics | - |

### 5.7 Standards that apply and how they are checked

| Rule | Applies to | Check |
|---|---|---|
| Rust: fmt, clippy `-D warnings`, no `unwrap` outside tests, bounded channels and waits, blocking work off tokio workers | all lanes | `engine-*` pre-commit hooks via `scripts/dev/safe-precommit.sh run --files`; J2, W3 are these rules |
| Split by concern, no duplicate path | W1 deletes the stepwise replay from the lane; R-steps keep one eviction rule | review at merge; dead-code audit of `lane/replay.rs` |
| Never hand-roll what a library does | D1 uses speakrs' tuner; W2 uses cudarc pinned slices; W6 uses cuBLASLt; M4 / R5 use CUDA's pool counters | review question at merge, docs cited in commits |
| Tests that can fail | every step lists its red-first test | watched failing before the fix; `python3 scripts/guards/audit-tests.py backend/tests` for the Python added in M5, D3 |
| Shell and Python gates | D3, M5 | `shellcheck`, ruff, mypy through the hooks |
| Config: measured against provisional | R6, D4 | `class_sources` entries; `ot-engine config check`; `/healthz profile_values` |
| Upstream ledger | 5.6 | `cargo xtask upstream check --offline --local` |
| One GPU wave | 4.2 | coordinator; lanes list GPU tests as "pending wave run" |
| i18n | none: no user-facing copy changes unless `cuda-fast` becomes a setting, then all 12 locales | `npm run check:i18n` |

## 6. Open points

1. Every [estimate] in section 1 stands until session step 1's kernel tables replace it; the
   replay share (W1) and the tune file's gain (D1) are the two that decide work.
2. Whether Whisper on the T4 is a supported product row is the owner's call (W6 has both routes).
3. `cuda-fast` changes speaker-change precision; whether it is a deployment setting, a per-job
   option or nothing is decided after step 3, with the measured row.
4. The 3.1 GB retained after eviction has no identified holder (pool, graphs, library handles or
   speakrs arenas); M4 and step 6 identify it before R5 changes behaviour.
5. Step 2's scored legs depend on the probe writing `ot-parity-hyp/v1` turns for a
   diarization-only job; if it cannot, lane GS-M adds that to the promoted driver.
6. The role split across two cards (diarization on one, ASR and live on the other) would keep
   whole-file diarization units away from live work, but a job runs both halves on one engine
   today; it needs a backend design and is not planned here.
7. Review scratch: none kept. `.claude/tmp/gpu-review/` in the main checkout was created empty
   and removed.
