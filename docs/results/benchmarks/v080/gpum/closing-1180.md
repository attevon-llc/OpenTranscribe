Measured on the v0.8.0 Rust engine (RTX 3080 Ti, GPU 1; full method and data in
`docs/results/benchmarks/v080/gpum/README.md`, branch `v080/gpum`). Three runs of ES2004a (1049 s),
IS1009a (839 s) and local dev recording (full) (3991 s), alone, two together and three together, with the host
load average (45 to 69) recorded beside every cell.

The "4 to 5 times ASR" does not hold on the engine. Diarization is 0.5 (local dev recording (full)) to 1.1
(ES2004a) times the ASR stage alone, and 0.6 to 2.3 times with two or three jobs; the v0.7.0 app on the
same card alone was 0.8 to 0.9. The engine diarizes the three files in 3.8, 2.5 and 9.0 s alone (v0.7.0
sidecar: 17.1, 13.3, 69.2 s), 340 to 390 times real time for a diarization-only job.

Where it goes: segmentation and embedding on the GPU take 1.5, 1.2 and 6.0 s alone and 9.4 s for the three
together (the sum alone is 8.7 s), so concurrency costs the GPU nothing but queueing (1.1 s for two
jobs, 2.2 s for three). Embedding is 85 to 95 percent of that; segmentation's wait is 0.1 to 0.2 s alone. CPU clustering (AHC
0.1 to 1.0 s, PLDA up to 0.4 s, VBx 0.5 to 2.5 s alone, up to 8 s for two or three files at load 60) is
what rises under concurrency, and it moves with host load. Assembly is under 0.13 s.

Diarization is not on the job's critical path: it runs beside the VAD, which finishes later in every row.
The job wall is the CPU Silero VAD plus ASR (VAD is 80 to 90 percent of the wall at load 45 to 69, 1 to
4 s at load 30). If latency is the concern, the lever is the VAD (threads, priority, or the GPU), and
for clustering under load a larger clustering pool; neither was changed here. Cross-file embedder
batching was measured flat in S14. The structural fix this issue called for is the engine's scheduler
(bounded model runner, separate clustering pool, diarization started beside the VAD), which is what these
numbers measure. Closing.
