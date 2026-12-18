# GPUM: diarization time, low VRAM, hardware matrix and the speakrs lease (GPU 1)

Targeted runs of the Rust engine (native Whisper large-v3-turbo plus speakrs) on the RTX 3080 Ti
(GPU 1), 2026-12-06. Issues: #1180, #511, #713. AMI audio carries the citation in
`docs/results/benchmarks/v080/wn/README.md` (Carletta et al., 2005, CC BY 4.0). Rows on the local dev
recording are development-only. The host was shared (1-minute load 30 to 69), so wall times move with
the CPU VAD and are not comparable between runs; stage times of GPU work are stable.

## #1180: where diarization time goes (median of three runs, seconds)

| cell | job | audio s | VAD s | ASR s | diarization s | diarization / ASR | job wall s |
|---|---|---|---|---|---|---|---|
| alone | ES2004a | 1049 | 22.9 | 3.5 | 3.8 | 1.1 | 26.9 |
| alone | IS1009a | 839 | 11.5 | 2.9 | 2.5 | 0.8 | 14.8 |
| alone | local dev recording | 3991 | 52.0 | 21.5 | 9.0 | 0.5 | 72.6 |
| 2 together | ES2004a | 1049 | 35.6 | 3.5 | 7.3 | 2.1 | 40.3 |
| 2 together | IS1009a | 839 | 27.5 | 3.1 | 5.1 | 1.8 | 31.0 |
| 3 together | ES2004a | 1049 | 30.8 | 3.7 | 7.5 | 2.3 | 34.9 |
| 3 together | IS1009a | 839 | 26.4 | 3.3 | 4.4 | 1.6 | 29.8 |
| 3 together | local dev recording | 3991 | 89.5 | 19.9 | 12.6 | 0.6 | 112.9 |

Diarization runs beside the VAD and is not on the critical path; alone it is 0.5 to 1.1 times the ASR
stage, not 4 to 5. A diarization-only job runs at roughly 340 to 390 times real time.

## #511: what low VRAM delivers

| budget MiB | lane groups | what happened | process peak MiB |
|---|---|---|---|
| 11908 (profile) | 8 | everything runs | 6054 |
| 7812 (an 8 GB card) | 8 | everything runs, same speed | 6054 |
| 7400, 7300, 7200 | 8 | one job runs | 5828-5860 |
| 7000, 6500 | 8 | ASR refused | 2822 |
| 6600 | 4 | everything runs | 5440 |
| 6200 | 2 | everything runs | 5114 |
| 5860 (a 6 GB card) | 8, 4 and 2 | ASR refused in all three | 2886-3048 |
| 4033 | 8 | ASR refused; diarization alone runs | 2886-3048 |
| 3716 with `pcm_arena_mb = 0` (a 4 GB card) | 8 | diarization alone runs | 3048 |

Smallest card that runs the whole engine: 8 GB at default settings, 6.5 GB with `lane.groups = 4`,
6.2 GB with 2 groups; 6 GB and 4 GB cards run diarization only.

## #713: hardware matrix rows

| row | result |
|---|---|
| `rtx3080ti-12g`, whole engine, alone and 3 concurrent | run |
| 8 GB, 6.5 GB (lane 4), 6.2 GB (lane 2), 6 GB, 4 GB | run, table above |
| `a6000-48g`, `a10g-24g`, `l4-24g`, `t4-16g`, `cpu` profiles | values pending a measurement row |
| Blackwell, arm64, multi-GPU routing | blocked: no card or host available to the lane |

## The speakrs lease (diarization-only jobs, engine process peak)

| run | idle MiB | peak MiB | what it contains |
|---|---|---|---|
| ES2004a (1049 s) | 1116 | 2460 | CUDA context + speakrs |
| local dev recording (3991 s), and all three together | 1116 | 2592 | the same |
| gender classifier loaded | 1532 | 3048 | + gender: 416 idle, 456 at peak |

The profile lease is `weights_mb = 33`, `workspace_mb = 3340` (3373 MiB) in
`engine/config/profiles/rtx3080ti-12g.toml`.
