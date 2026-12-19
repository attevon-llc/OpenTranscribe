# OpenTranscribe engine

The Rust media pipeline of v0.8.0: a Cargo workspace and the only processing path of the product.
Gates: `scripts/engine/engine-cargo-hook.sh fmt|clippy|test|doc|deny`, run by the `engine-*`
pre-commit hooks and by `.github/workflows/engine.yml`. Build output goes outside the tree, for
example `CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<name>`, and `cargo clean` removes it.

Rules for working here (where a change goes, kernel and upstream-patch workflows, GPU test rules):
[`CLAUDE.md`](CLAUDE.md).

## Crate map

Every workspace member, its family and the workspace crates it may depend on (normal and build
dependencies; a dev-dependency does not count). `crates/ot-engine-server/tests/layering.rs` reads
this table: a member without a row, a row without a member, or a "may depend on" cell that
differs from the test's `allowed_internal()` fails it. A new crate or a new edge is added here
and there in the same commit, with the reason as a comment in the test.

<!-- BEGIN CRATE MAP -->
| Crate | Family | Purpose | May depend on |
|---|---|---|---|
| `ot-engine-align` | engine service | Word timing by CTC forced alignment: a wav2vec2 CTC model's emissions over small chunks of a transcript, Viterbi-aligned to its characters. | `ot-encoder` |
| `ot-engine-asr` | engine service | ASR backend traits, types, options, model descriptors, calibration and word validation. | `ot-engine-audio`, `ot-engine-core`, `ot-engine-gpu`, `ot-engine-vad`, `ot-whisper` |
| `ot-engine-assemble` | engine service | Transcript post-processing: sentence splitting, dedup, speaker assignment and boundary resolution. | nothing |
| `ot-engine-audio` | engine service | Sources, range cache, decoder supervision, sandbox, PcmSpool and waveform peaks. | `ot-engine-core` |
| `ot-engine-bench` | engine service | Load harness: paced simulated streams against /v1/live (ot-live-sim), and the profile tuner (ot-engine-bench tune). | `ot-engine-config`, `ot-engine-proto` |
| `ot-engine-config` | engine service | TOML schema, layered loading and validation of the engine configuration; pure. | nothing |
| `ot-engine-core` | engine service | Jobs, admission, class queue, stage DAG, cancellation, metrics, transfer meter and readiness; no GPU types. | nothing |
| `ot-engine-diar` | engine service | The speakrs adapter: runner, Embed and result mapping. | `ot-encoder`, `ot-engine-core`, `ot-engine-gpu` |
| `ot-engine-gpu` | engine service | NVML, the VRAM governor, model registry, dynamic batchers and runners, pinned staging, CUDA runtime glue, top-k and DevicePcm. | `ot-engine-config`, `ot-engine-core`, `ot-ptx-sm120`, `ot-ptx-sm75`, `ot-ptx-sm80` |
| `ot-engine-live` | engine service | Live sessions: the /v1/live wire protocol, live token check, sequence slots, the PCM ring, the session loop and the seams of the live models. | `ot-cluster`, `ot-diart`, `ot-engine-asr`, `ot-engine-assemble`, `ot-engine-audio`, `ot-engine-core`, `ot-engine-vad` |
| `ot-engine-playback` | engine service | On-demand HLS playback: sessions, a fragmented-MP4 segmenter, the playlist and a bounded segment cache over the sandboxed media child. | `ot-engine-audio` |
| `ot-engine-proto` | engine service | Contract v1 of ot-engine and the vendored KServe Open Inference Protocol v2: tonic and prost types generated from engine/proto at build time. | nothing |
| `ot-engine-server` | engine service | The `ot-engine` binary: tonic services, axum routes, auth, health and CLI. | any (the binary) |
| `ot-engine-text` | engine service | The engine's Text service glue: bounds, roles, class-queue admission, tokenization and the backend traits of the text models. | `ot-encoder`, `ot-engine-assemble`, `ot-engine-config`, `ot-engine-core`, `ot-engine-gpu`, `ot-pii`, `ot-spacy` |
| `ot-engine-vad` | engine service | Silero voice activity scan over PCM blocks: speech probabilities and regions, on the CPU or a CUDA card. | `ot-cpu`, `ot-engine-audio`, `ot-nn` |
| `ot-cluster` | model / numeric | Cross-file speaker clustering on the CPU: threshold-graph components, complete linkage and the scipy flat cut. | nothing |
| `ot-cpu` | model / numeric | The engine's CPU compute layer: single-precision matrix products on a maintained GEMM kernel and a bounded thread pool. | nothing |
| `ot-diart` | model / numeric | diart's online speaker diarization on the CPU: constrained incremental clustering, Hamming delayed aggregation and binarise. | nothing |
| `ot-encoder` | model / numeric | Native encoder runtime for the text and audio models (BERT family, DeBERTa-v2, wav2vec2): weight export, loading and the device paths. | `ot-cpu`, `ot-nn`, `ot-whisper` |
| `ot-encoder-bench` | model / numeric | Bench and leg binary of ot-encoder: export, host reference runs, and the device stage and sweep legs. | `ot-encoder` |
| `ot-nn` | model / numeric | Shared encoder kernels: the nn kernel areas and the reused Whisper areas on one runtime, their launchers, host references and kernel parity. | `ot-nn-ptx-sm75`, `ot-nn-ptx-sm80`, `ot-whisper` |
| `ot-pii` | model / numeric | Presidio-compatible PII analysis on the CPU: the recognizers, validators, context enhancer, spaCy NER and duplicate removal. | `ot-spacy` |
| `ot-spacy` | model / numeric | spaCy en_core_web_sm 3.8.0 on the CPU: the package reader, tokenizer, attribute ruler, lemmatizer and the whole pipeline. | `ot-spacy-nn` |
| `ot-spacy-nn` | model / numeric | CPU port of the thinc layers, the tagger, the transition-based parser and NER of spaCy en_core_web_sm 3.8.0, read from the original package files. | nothing |
| `ot-whisper` | model / numeric | Native Whisper runtime: weight export and loading, decode options, search semantics, quality rules, the host reference and the parity helpers. | `ot-cpu`, `ot-whisper-ptx-sm75`, `ot-whisper-ptx-sm80` |
| `ot-whisper-bench` | model / numeric | Bench and leg binary of ot-whisper: kernel, stage, pipeline and sweep legs. | `ot-engine-asr`, `ot-engine-core`, `ot-whisper` |
| `ot-nn-ptx-sm75` | kernel artefact | Generated PTX and cubin artifacts of the shared encoder kernels (ot-nn) for the sm75 tier. | nothing |
| `ot-nn-ptx-sm80` | kernel artefact | Generated PTX and cubin artifacts of the shared encoder kernels (ot-nn) for the sm80 tier. | nothing |
| `ot-ptx-sm120` | kernel artefact | Generated PTX kernel artifacts for sm120. | nothing |
| `ot-ptx-sm75` | kernel artefact | Generated PTX kernel artifacts for sm75. | nothing |
| `ot-ptx-sm80` | kernel artefact | Generated PTX kernel artifacts for sm80. | nothing |
| `ot-whisper-ptx-sm75` | kernel artefact | Generated PTX and cubin artifacts of the native Whisper kernels for the sm75 tier. | nothing |
| `ot-whisper-ptx-sm80` | kernel artefact | Generated PTX and cubin artifacts of the native Whisper kernels for the sm80 tier. | nothing |
| `ot-test-support` | tooling | Test helpers shared by the crates' tests (checkpoint rewriting, kernel-parity report, kernel manifest reader, live WebSocket client); a dev-dependency only. | nothing |
| `xtask` | tooling | Repository chores for the engine workspace, run as `cargo xtask <task>`. | nothing |
<!-- END CRATE MAP -->

## More

- [Engine kernels](../docs-site/docs/developer-guide/engine-kernels.md): CUDA kernels, the test
  FFmpeg, the VAD and the patched upstream crates.
- [Engine operations](../docs-site/docs/operations/engine-preview.md): models, configuration and
  which GPU the engine opens.
