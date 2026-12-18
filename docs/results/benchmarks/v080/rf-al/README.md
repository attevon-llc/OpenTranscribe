# RF-AL: wav2vec2 CTC forced alignment for word times (v0.8.0)

Plan: `docs/design/v080_alignment_flag_plan.md`. Result (2026-12-06): the setting stays OFF.

Hardware: GPU 1 (RTX 3080 Ti), baseline-3 through the engine, alignment off against
`--align-languages en`, two runs of each leg. Host load 40 to 80 on 8 cores, so wall times are
inflated; GPU stage seconds are stable. Numbers: `baseline3-alignment.json`; helper:
`scripts/bench/align_oracle/measure_alignment.py`.

## Accuracy: word-start error against the references (WER identical in every leg)

| File (refs) | Leg | median abs start error | p90 | bias | within 50 ms | within 100 ms | within 200 ms |
|---|---|---|---|---|---|---|---|
| ES2004a (AMI) | Whisper DTW | 50 ms | 320 ms | -30 ms | 55.7 % | 74.3 % | 84.6 % |
| | CTC on the card | 57 ms | 121 ms | +55 ms | 41.1 % | 85.5 % | 94.8 % |
| | WhisperX 3.8.6, CPU | 57 ms | 126 ms | +55 ms | 39.4 % | 84.9 % | 94.4 % |
| IS1009a (AMI) | Whisper DTW | 50 ms | 360 ms | -40 ms | 50.1 % | 69.4 % | 82.3 % |
| | CTC on the card | 58 ms | 118 ms | +57 ms | 38.7 % | 85.9 % | 95.5 % |
| | WhisperX 3.8.6, CPU | 60 ms | 129 ms | +59 ms | 36.5 % | 83.8 % | 94.2 % |
| local dev recording (hand labels) | Whisper DTW | 30 ms | 70 ms | -30 ms | 85.2 % | 92.0 % | 95.4 % |
| | CTC on the card | 48 ms | 231 ms | +43 ms | 52.2 % | 75.8 % | 88.0 % |
| | WhisperX 3.8.6, CPU | 49 ms | 234 ms | +45 ms | 51.4 % | 75.5 % | 87.9 % |

## Decision rule (plan section 8.3): OFF

| Criterion | ES2004a | IS1009a | local dev clip | Verdict |
|---|---|---|---|---|
| median start error falls at least 20 % on both AMI files | +14 % (worse) | +16 % (worse) | | miss |
| within 100 ms rises at least 5 points on both AMI files | +11.2 points | +16.6 points | | met |
| local dev clip within 100 ms regresses at most 1 point | | | -16.2 points | miss |
| `align` stage at most 5 % of the solo job wall | 12.0 % | 13.5 % | 21.1 % | miss |

CTC alignment removes Whisper's long tail on the AMI files but places word starts about 55 ms late on
every file; on the hand-labelled clip Whisper's own times are already good.

## Speed

| File | Audio | Speech | `align` stage (card) | per audio hour | share of solo wall | WhisperX CPU (4 threads): wall / CPU s |
|---|---|---|---|---|---|---|
| ES2004a | 1049 s | 886 s | 2.20 s | 7.5 s | 12 % | 207 s / 415 s |
| IS1009a | 839 s | 674 s | 1.82 s | 7.8 s | 13.5 % | 189 s / 343 s |
| local dev recording | 3991 s | 3903 s | 10.43 s | 9.4 s | 21 % | 1979 s / 2100 s |

The align model is 448 MiB resident (engine 3806 MiB without, 4254 MiB with).
