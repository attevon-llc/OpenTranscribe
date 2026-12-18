# Preliminary measurements of the 2026-12-07 integration run (not timing-grade)

Source of the paper's "Preliminary measurements" section (`docs/whitepaper/opentranscribe_engine.tex`).
Every number below was measured during the 2026-12-07 integration run of `integration/v080-w9` at
`bb3d39252`, 2026-12-07, on GPU 1 (RTX 3080 Ti 12 GB, PCI `00000000:04:00.0`).

**Conditions, read before quoting anything.** Shared host: another OpenTranscribe stack (`v080w2`)
held about 5 GB of GPU 1 (engine 3806 MiB, a Python process 1242 MiB) until 15:13 UTC, and the
other project on the host kept the 1-minute load at 70-80 for long stretches. No heavy-lock window,
no preflight, no repeated passes. These are by-products of correctness tests, not benchmark legs:
they are **not** evidence for any pre-registered hypothesis (`docs/whitepaper/preregistration.md`)
and they are not from the frozen system C.

| # | Measurement | Value | Test that produced it |
|---|---|---|---|
| P-1 | Native Whisper large-v3-turbo evict and reload through the model registry | 49 reloads: min 2.02 s, **median 2.11 s**, max 2.28 s | `engine/crates/ot-engine-asr/tests/native_registry_gpu.rs`, PASS 1/1, 124 s |
| P-2 | Same test: first use of the model | 2.72 s (load 2.52 s, warm job 193 ms); resident 2490 MiB; registry floor 250 MiB; +32 MiB over the floor after evict | as P-1 |
| P-3 | wav2vec2 CTC alignment model on the device (`align-en`) | 3 clips x 5 s in **0.0378 s warm**; rel. L2 vs host reference 7.947e-3, vs PyTorch 7.950e-3; max abs 0.70; argmax mismatch 0.27 % | `device_ctc_model_matches` in `engine/crates/ot-encoder/tests/device_wav2vec2.rs` (ALIGN-VRAM), PASS 1/1, 242.9 s (host reference dominates) |
| P-4 | Batch invariance, contract BI-1 | bit-identical: every BI-PROBE 0 differ (products 8680 + 8680, INT8 products 136, lanes 128, kernels 323, mel 62, encoder 24, INT8 encoder 24) | `engine/crates/ot-whisper/tests/batch_invariance_gpu.rs` PASS 6/6; with `--features kernels,int8` PASS 8/8 |
| P-5 | Solo vs concurrent identity of the native Whisper lane | identical | `engine/crates/ot-engine-asr/tests/native_concurrency_gpu.rs` (BITID) PASS 1/1 |
| P-6 | speakrs community-1 VRAM against its lease in the `rtx3080ti-12g` profile | taken 4,474,601,472 B vs leased 2,718,957,568 B (engine warning "the model took more VRAM than its lease") | engine log during the e2e upload attempt; profile defect, routed to the VRAM-governor lane |
| P-7 | GPU playback pipelines | NVENC, NVDEC+NVENC, NVDEC+x264, GPU: invariant holds (correctness only, no timing) | `engine/crates/ot-engine-playback/tests/invariant.rs`, `OT_PLAYBACK_REQUIRE_GPU=1`, PASS 1/1 |
| P-8 | Engine VRAM gauges on `/metrics` | non-zero; every `ot_engine_vram_overrun_total` 0 | GPUM re-check |

Image sizes (amd64, `docker image ls`; v0.8.0 tag `w9`, v0.7.0 the published images). **Superseded**
by the release build's sizes of 2026-12-10 (backend 1.05 GB, engine 1.09 GB, backend-lite 754 MB,
engine-lite 419 MB, against the published v0.6.1 images), quoted in `CHANGELOG.md` and
`docs-site/docs/installation/deployment-variants.md`. "v0.7.0" in this table is the internal name of
the Python line, not the public v0.7.0 release:

| Image | v0.8.0 (`w9`) | v0.7.0 |
|---|---|---|
| backend (CUDA) | 1.03 GB (`b18a24407df1`) | 9.21 GB (`fba117751168`) |
| engine | 1.01 GB (`629028ee7e35`) | none (models ran in the backend image) |
| diar-native sidecar | none (in the engine) | 3.09 GB (`0e347f75164d`, 0.3.3) |
| backend-lite (CPU) | 734 MB (`3407fee0a46d`) | not compared |
| docs | 111 MB (`70624731e6cb`) | not compared |
| frontend | build failed in that run (bundle budget) | not compared |

The v0.7.0 sizes are `docker image inspect --format '{{.Size}}'` of the local copies of the
published images (9,205,966,198 B and 3,086,108,230 B).

Not measured in that run (every upload-dependent row was blocked: first by the shared card, then by
the Parakeet staging defect): batch RTF, files per hour, diarization and alignment stage times, live
first-word latency, concurrent live sessions, playback transcode timing. These are the paper's F3
slots; `docs/whitepaper/RUNBOOK.md` says how they are measured.
