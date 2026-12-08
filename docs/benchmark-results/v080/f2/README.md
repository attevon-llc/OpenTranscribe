# F2: engine speed (FU-20)

Measurements behind the FU-20 changes of the follow-ups plan (`docs/design/v080_followups_plan.md`
section 3): the INT8 Whisper export, the INT8 trace, and the Whisper search kernels. Card: RTX 3080 Ti
(`CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1`), driver 620.70, Nsight Systems 2026.5.2, on a
shared host (1-minute load 20 to 45 during the runs). Model: `openai/whisper-large-v3-turbo` at
`41f01f3fe`, exported by `ot-engine models export-whisper` (`--dtype f16` and `--dtype i8`).

Recordings: AMI ES2004a (1049 s) and IS1009a (839 s), both in the licence-cleared AMI test split
(`docs/benchmark-corpus/parity_ami_test16.json`; AMI Meeting Corpus, Carletta et al., 2005, CC BY
4.0). Each is decoded on the windows faster-whisper 1.2.1 cuts for it (Silero VAD, at most 30 s),
beam 5, 8 groups, 8 steps per check, step graphs, by `ot-whisper-bench transcribe --device cuda
--device-pcm` (the engine's input path: the recording's PCM is uploaded once and the log-mel is
computed on the card). Wall time covers window input, encoder, decode, alignment and word timing.

## (a) The INT8 export at provisioning

`ot-engine models export-whisper --dtype i8` writes `<models root>/whisper-native/<model>/<revision>-i8/`
beside the FP16 export. Both CLIs call the one exporter (`ot_whisper::export::export_whisper`), and
the result is the same bytes: for both dtypes the engine's `weights.safetensors` has the sha256 of
`ot-whisper-bench export-whisper`'s (i8 `3e93eab3...`, f16 `f99a38a2...`) and all 603 tensor hashes
of the two manifests are equal. The INT8 accuracy rows (`qz.whisper_i8.*`) and the INT8
batch-invariance probes were measured on those bytes.

## (a) Why the INT8 encoder looked slower

The quantization plan (section 5.8) measured INT8 11 % slower whole-file while its kernels were 16 %
faster, and asked for a host-side trace. The trace and a re-run answer it: that timing used the
bench's default input, the FP64 host reference log-mel (no `--device-mel`/`--device-pcm`), which is
inside the timed region and is most of it. Its cost moves with the host's load, which is how two
interleaved pairs differed by 11 %. On the engine's input path the decode is bound by the card and
INT8 is faster.

| IS1009a, Nsight Systems | f16 | i8 |
|---|---|---|
| kernel time | 2310 ms | 1946 ms (-16 %) |
| `cuMemcpyDtoHAsync` (the host waiting at checks) | 2056 ms | 1621 ms |
| `cuLaunchKernel` count / API time | 8049 / 62 ms | 11 313 / 95 ms |

Wall time, interleaved, two runs each (s):

| Input path | f16 ES2004a | f16 IS1009a | i8 ES2004a | i8 IS1009a |
|---|---|---|---|---|
| host FP64 log-mel (the 5.8 setup) | 21.03, 20.06 | 16.02, 15.84 | 19.08, 19.64 | 15.75, 15.70 |
| device PCM (the engine) | 3.36, 3.36 | 2.25, 2.25 | 3.03, 3.15 | 1.93, 1.94 |

On the engine path INT8 is 8 % (ES2004a) and 14 % (IS1009a) faster whole-file. The extra INT8
launches (quantize and dequantize passes) cost about 33 ms of API time on IS1009a, under 2 % of
its wall. No host overhead was left to remove. The plan's condition for `weights = "i8"` as the
default (whole-file RTF beats f16 and the accuracy rows pass) is met on this card; switching it also
needs the model provisioning step to run the i8 export, so the default stays `f16` until that
decision is taken.

## (b) Search kernels: load latency and the top-k merge

On the engine path the decode step's search kernels were a fifth of a step's kernel time. Each runs
one block of 256 threads per row over the 51 866-entry vocabulary; with 40 rows the card had 40
blocks, each thread loading one logit and waiting for it before the next. Two changes, both keeping
every result bit for bit:

1. **Loads in flight together.** A thread's strided pass loads 8 values before using the first, then
   uses them in the same order as before (`wsearch/block.rs` `strided`, `strided_update`). Every sum
   and comparison is the same sequence, so the log-softmax shift, the FP16 rounding of the rules
   and the token probabilities keep their bits. Applied to the shift (topk, argmax, sample, rules),
   the rules' FP16 rounding and timestamp mass, and `wsearch_token_prob`.
2. **Top-k merged per warp.** `wsearch_logsoftmax_topk` merged the 256 per-thread lists with a
   block-wide reduction per output (two block barriers each, 10 outputs at beam 5); measured with
   one round instead of ten, those rounds were a third of the kernel. Now each warp merges its 32
   lanes' lists by shuffles alone, and the first warp merges the 8 warp lists. The order (score, then
   the lower token) is total over distinct tokens, so the list is the same.

| IS1009a, kernel average per launch | before | after |
|---|---|---|
| `wsearch_logsoftmax_topk` | 284.8 us | 137.9 us |
| `wsearch_rules` | 58.4 us | 26.2 us |
| `wsearch_token_prob` | 86.1 us | 20.2 us |
| all kernels of the file (f16 / i8) | 2310 / 1946 ms | 2148 / 1797 ms |

Wall time, interleaved, two runs each (s), device PCM:

| | f16 ES2004a | f16 IS1009a | i8 ES2004a | i8 IS1009a |
|---|---|---|---|---|
| before | 3.36, 3.36 | 2.25, 2.25 | 3.03, 3.15 | 1.93, 1.94 |
| after | 3.24, 3.18 | 2.12, 2.11 | 2.84, 2.81 | 1.79, 1.78 |
| change (mean) | -4.5 % | -6.0 % | -8.0 % | -7.5 % |

**Identity.** The hypotheses (every word, start and end) and the token lists of both recordings,
both dtypes and both runs are equal to the ones before the change (14 of 14 files). On the card:
the kernel parity leg (`kernels_gpu`), the CUDA lane on the synthetic model (`cuda_lane_gpu`: step
graphs and eager steps bit-identical, run to run) and the batch-invariance probes
(`batch_invariance_gpu`, FP16 and INT8: products, kernels, encoder, mel, lanes) pass. The host
emulation of the top-k (`tests/wsearch_logic.rs`) follows the two-level merge and still equals a
stable sort with ties to the lower token.

**Tried and not kept.** Holding the per-thread list's last entry in a register (so a rejected
candidate does not read the list) and pruning a lane's inserts by the best of its warp's last
entries (a lane holding `2W` candidates at or before a value proves nothing after it is in the row's
top `2W`): both kept the result, neither moved the kernel by more than its run-to-run spread, so the
simpler code stays.

**What is left in the step.** Per decode step (40 rows, 4 decoder layers): cross-attention 0.73 ms
of values and scores (`wdec_cross_pv` 114 us and `wdec_cross_scores` 68 us per layer), the vocabulary
projection 0.2 ms (near the card's memory bandwidth), the decoder products about 0.4 ms, and the
search kernels now 0.2 ms. `wdec_cross_pv` reads the values at about a third of the card's bandwidth
and is the next candidate (a fused flash-decoding pass over the 1500 encoder frames).

## (b) CPU Whisper: rten-gemm's pre-packed weights (evaluation)

The CPU backend's products are `matrixmultiply` 0.3.11 `sgemm` through `ot_cpu::gemm`, which packs
the weight panel again in every call and cannot keep a packed copy. `rten-gemm` 0.28.0 (MIT OR
Apache-2.0; <https://docs.rs/rten-gemm/0.28.0/rten_gemm/struct.GemmExecutor.html>,
`prepack_b`) packs a weight once and reuses it. Checked in a scratch program against
`matrixmultiply::sgemm` on the turbo shapes (`y = x · Wᵀ`, `W` as `[outputs][inputs]`), random
weights, one thread, x86-64 with FMA (rten's `x86_64-f32-fma` kernel; this host has no AVX-512):

- **Bit identity.** With the weight pre-packed, every output equals `matrixmultiply`'s bit for bit,
  for 1, 5, 40 and 1500 rows, with `beta = 0` and with the bias pre-filled and `beta = 1` (how
  `ot_cpu::Compute::linear` adds it): 0 differing values in 19 of 19 shape and row cases, both modes.
  Both libraries block the depth at 256 and accumulate each element with FMA in depth order.
- **Row invariance.** A row computed alone equals the same row inside the batch, bit for bit, in
  every case with the pre-packed weight. **Without** pre-packing it does not: a one-row product
  takes rten's vector-matrix path (`gemv`, a different depth blocking), so 90 % of a row's values
  differ from the same row in a batch. Only the pre-packed form is usable.
- **Speed**, milliseconds per product (`matrixmultiply` / rten pre-packed):

| inputs -> outputs | 1 row | 5 rows (beam 5) | 40 rows | 1500 rows (encoder) |
|---|---|---|---|---|
| 1280 -> 1280 | 1.40 / 0.25 | 1.31 / 0.30 | 3.01 / 2.19 | 91.6 / 93.2 |
| 1280 -> 3840 | 4.03 / 0.90 | 4.03 / 1.20 | 9.30 / 7.49 | 263 / 306 |
| 1280 -> 5120 | 5.62 / 1.53 | 6.15 / 2.50 | 13.2 / 9.76 | 379 / 372 |
| 5120 -> 1280 | 5.65 / 1.37 | 5.75 / 2.07 | 12.8 / 11.5 | 352 / 350 |
| 1280 -> 51 866 (vocabulary) | 58.2 / 23.7 | 58.4 / 24.3 | 134 / 104 | - |

The decode step's products (1 to 5 rows per window) are 2.4 to 5.7 times faster; the encoder's are
unchanged within the host's noise. The result meets the adoption bar (bit-identical, row-invariant)
on x86-64. Not yet checked: rten's NEON kernel against `matrixmultiply`'s on aarch64 (the arm64
image), and the AVX-512 kernel rten picks on hosts that have it; both need the same check before
those builds take it. Adopting it means keeping the packed weights in the CPU model at load, which is
the change "pack CPU weights once at load" of FU-06 makes to `ot-cpu`; it is left to that change.
