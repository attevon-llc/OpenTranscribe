# F2: engine speed (FU-20)

Measurements behind the FU-20 changes: the INT8 Whisper export, the INT8 trace, the Whisper search
kernels, packed CPU decoder weights and the VAD on the shared pool.

Hardware: RTX 3080 Ti (GPU 1), driver 620.70, on a shared host (1-minute load 20 to 45). Model
`openai/whisper-large-v3-turbo`, beam 5, 8 groups. Recordings: AMI ES2004a (1049 s) and IS1009a
(839 s), AMI test split (Carletta et al., 2005, CC BY 4.0). CPU rows: 2 x Xeon E5-2680 v3 (AVX2 and
FMA), load 20 to 70, so they show direction and size only.

## INT8 against FP16 (IS1009a, Nsight Systems)

| | f16 | i8 |
|---|---|---|
| kernel time | 2310 ms | 1946 ms (-16 %) |
| `cuLaunchKernel` count / API time | 8049 / 62 ms | 11 313 / 95 ms |

Wall time, interleaved, two runs each (s):

| Input path | f16 ES2004a | f16 IS1009a | i8 ES2004a | i8 IS1009a |
|---|---|---|---|---|
| host FP64 log-mel | 21.03, 20.06 | 16.02, 15.84 | 19.08, 19.64 | 15.75, 15.70 |
| device PCM (the engine) | 3.36, 3.36 | 2.25, 2.25 | 3.03, 3.15 | 1.93, 1.94 |

On the engine path INT8 is 8 % and 14 % faster whole-file. `native.weights` in
`engine/config/defaults.toml` stays `"f16"` until provisioning runs the i8 export by default.

## Search kernels (bit-identical results)

| IS1009a, kernel average per launch | before | after |
|---|---|---|
| `wsearch_logsoftmax_topk` | 284.8 us | 137.9 us |
| `wsearch_rules` | 58.4 us | 26.2 us |
| `wsearch_token_prob` | 86.1 us | 20.2 us |

Wall time, device PCM (s, two runs each):

| | f16 ES2004a | f16 IS1009a | i8 ES2004a | i8 IS1009a |
|---|---|---|---|---|
| before | 3.36, 3.36 | 2.25, 2.25 | 3.03, 3.15 | 1.93, 1.94 |
| after | 3.24, 3.18 | 2.12, 2.11 | 2.84, 2.81 | 1.79, 1.78 |
| change (mean) | -4.5 % | -6.0 % | -8.0 % | -7.5 % |

## CPU: packed decoder weights (`ot-cpu`), median of 9 (ms per turbo decoder step)

| threads | rows | matrixmultiply | rten-gemm packed | differing bits |
|---|---|---|---|---|
| 1 | 1 | 148.6 | 59.7 | 0 |
| 1 | 5 | 169.7 | 63.1 | 0 |
| 1 | 40 | 337.8 | 253.0 | 0 |
| 8 | 1 | 42.9 | 22.4 | 0 |
| 8 | 5 | 43.5 | 22.9 | 0 |
| 8 | 40 | 242.5 | 61.1 | 0 |

## VAD on the shared pool (median of 3, s)

| recording | before | pool, 2 threads | pool, 4 threads | pool + vectors, 4 threads |
|---|---|---|---|---|
| ES2004a (1049 s) | 1.48 | 0.69 | 0.72 | 0.51 |
| IS1009a (839 s) | 1.20 | 0.56 | 0.56 | 0.46 |
