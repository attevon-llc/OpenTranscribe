# Engine inventory (RS-1, R1, R2)

Taken on `317e394d8` (branch `docs/rs-1-engine-audit`, cut from `hardening/phase-1`), 2026-12-17.
Read-only: no code, baseline or hook changed. Nothing was compiled: the host was shared with GPU
tests, so every count below comes from `cargo metadata --no-deps --offline`, `rg`, `jscpd` and
Python reading the source. Where a list needs a compiler, the exact command is under "pending
wave run". Paths are repo-relative. Each finding names the work item that fixes it; RS-1 itself
fixes nothing (plan 10, RS-1 is read-only).

Sources read for this audit: the Cargo workspace and lints references
(<https://doc.rust-lang.org/cargo/reference/workspaces.html>,
<https://doc.rust-lang.org/cargo/reference/manifest.html#the-lints-section>); the rustc lint
listing (<https://doc.rust-lang.org/rustc/lints/listing/>); rust-analyzer's SCIP indexer
(`crates/rust-analyzer/src/cli/scip.rs`, <https://rust-lang.github.io/rust-analyzer/src/rust_analyzer/cli/scip.rs.html>)
and its open issues #23799 and #23710; the SCIP protocol (<https://github.com/scip-code/scip>);
cargo-workspace-unused-pub (<https://github.com/cpg314/cargo-workspace-unused-pub>); the tokio
docs for `spawn` and `spawn_blocking` (<https://docs.rs/tokio/latest/tokio/task/>) and
`TaskTracker` (<https://docs.rs/tokio-util/0.7.20/tokio_util/task/task_tracker/struct.TaskTracker.html>);
serde's container attributes (<https://serde.rs/container-attrs.html#deny_unknown_fields>);
cargo-shear 1.14.1 `--help`; cargo-deny 0.20.2.

## Summary: the ten lists

| # | List | Measured | Findings | Owner | verified |
|---|---|---|---|---|---|
| 1 | Crate map | 34 members: 15 engine service, 11 model and numeric, 7 kernel artefact, `xtask`; 269,888 lines of Rust | 0 layering violations; 3 allowed edges unused; 2 stale comments; 1 licence question | RS-3; owner decision | confirmed (34 members, 269,888 lines via wc over \*.rs per crate; edges and licences re-read from Cargo.toml and layering.rs) |
| 2 | Clones | jscpd 100 tokens: 105 clones; 24 across crates (11 source, 13 with a test side); 18 in-crate source | 6 shared helpers across crates, 4 generated, 1 kept by the layering; 1 test copying production code | RS-4, XL-G | confirmed (scripts/guards/baselines/duplicates.txt engine/ entries = 106 files, 210 fragments = 105 clones x 2; the 24/18/63 split not re-run) |
| 3 | Same-named public items | 41 top-level function names in more than one crate; 114 error types, 9 names in more than one crate | 4 one-concept duplicates (`py_strip` x3, hex encoding at 14 sites, `in_ranges` x2, `sigmoid` x2); 3 parallel error enums | RS-4 | corrected: 114 error types and 9 repeated names hold, but in 22 crates not 30; a col-0 pub/pub(crate) fn scan finds 43 repeated fn names (38 plain fn), not 41; findings unchanged |
| 4 | Async hazards | 1 unbounded channel, 12 detached spawns, 7 network clients, 4 blocking sites | 5 to fix (one fail-open end of stream) | RS-4 | corrected: 12 detached spawns not reproduced (9 statement-position tokio::spawn in crates/\*/src outside tests); 4 of the 5 fixes already landed on phase-0 by FX-1d (53903ae77) |
| 5 | Spikes | 18 binaries in `tools/engine-spikes` | 1 binary still run (`spike-speakrs-diarize`); 1 fixture generator still needed; nothing copied into `ot-engine-bench` | RS-2 (held) | corrected: 19 binaries not 18 (rg -c "^\[\[bin\]\]" tools/engine-spikes/crates/\*/Cargo.toml = 17, plus 2 in whisper-native) |
| 6 | Large files | 12 files of 860 lines or more (5 tests) | 2 mix concerns | RS-4 | confirmed (12 files >= 860 lines by wc -l, 5 of them under tests/) |
| 7 | Engine scripts | 13 `scripts/engine*`, `kernel-builder.sh`, proto and catalog generators, 11 `scripts/engine_fixtures/*`, `scripts/lib/engine-*` | 1 cargo-only script becomes `cargo xtask`; RS-5's "Done" line needs a fourth case | RS-5 | corrected: scripts/engine\_fixtures holds 10 files (9 .py + 1 .sh), not 11 (git ls-files); 9 scripts/engine\* + 4 scripts/lib/engine-\* = 13 holds |
| 8 | Unused `pub` | 4,982 `pub` items in library crates | at least 1,136 used only inside their own library, 16 of them named nowhere | RS-4 (fix), XL-G5 (guard) | confirmed (4,982 pub items, X 3,307, N 16 and I+T 1,659 re-counted by script; appendix has 1,120 I + 16 N = 1,136) |
| 9 | `#[expect]` and `#[ignore]` | 138 `#[expect]` outside tests (+156 in tests, 48 in kernels); 68 `#[ignore]` | 6 `#[expect]` to fix in code, 1 crate whose `unsafe_code` expects guard nothing; 55 ignored tests run by no script | RS-4, RS-5, TST-7 | confirmed (140 expect hits outside tests minus one string literal in xtask embeds.rs and one comment in ot-engine-audio lib.rs = 138; 68 #[ignore] by rg) |
| 10 | Kernel and fuzz workspaces | 4 extra workspaces, no `[lints]` | shear covers all; deny covers only advisories; no fmt, clippy or build gate; fuzz "run in CI" is false | RS-5 | confirmed (3 kernel workspaces + engine/fuzz each declare [workspace], none has [lints]) |

Counts that differ from plan 10's "Measured" table, with the reason: `#[ignore]` is 68 attributes,
not 85 (85 counted the 17 doc comments that mention `#[ignore]`); `#[expect]` outside tests is
138, not 139 (one hit is a string literal in `engine/xtask/src/kernels/embeds.rs`, one is
`engine/crates/ot-encoder/src/device/addmm_tests.rs`, a test module); in-crate source clones are
18, not 12 (this audit counts a clone as test-side only when one of its files is a test file or a
`*_tests.rs` module; commands below).

## 1. Crate map

Command: `cd engine && cargo metadata --format-version 1 --no-deps --offline`, edges compared
with `allowed_internal()` in `engine/crates/ot-engine-server/tests/layering.rs` (parsed per
tuple; dev-dependencies excluded, as the test excludes them). Families: "engine service" is the
`ot-engine-*` crates; "model / numeric" the runtimes and ports with no engine dependency;
"kernel artefacts" the generated `ot-*-ptx-sm*` crates (written by `cargo xtask kernels build`).
This table is the input RS-3 puts between the `CRATE MAP` markers of `engine/README.md`.

| Crate | Family | Licence | Lines | Purpose (manifest `description`) | May depend on (`allowed_internal()`) | Depends on today (normal + build) | Allowed but unused | verified |
|---|---|---|---|---|---|---|---|---|
| `ot-engine-align` | engine service | AGPL-3.0-or-later | 1,545 | Word timing by CTC forced alignment: a wav2vec2 CTC model's emissions over small chunks of a transcript, Viterbi-aligned to its characters. | ot-encoder | ot-encoder | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-asr` | engine service | AGPL-3.0-or-later | 18,321 | ASR backend traits, types, options, model descriptors, calibration and word validation. | ot-engine-audio, ot-engine-core, ot-engine-gpu, ot-engine-vad, ot-whisper | ot-engine-audio, ot-engine-core, ot-engine-gpu, ot-engine-vad, ot-whisper | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-assemble` | engine service | AGPL-3.0-or-later | 3,899 | Transcript post-processing: sentence splitting, dedup, speaker assignment and boundary resolution. | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-audio` | engine service | AGPL-3.0-or-later | 12,185 | Sources, range cache, decoder supervision, sandbox, PcmSpool and waveform peaks. | ot-engine-core | ot-engine-core | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-bench` | engine service | AGPL-3.0-or-later | 12,278 | Load harness: paced simulated streams against /v1/live (ot-live-sim), and the profile tuner (ot-engine-bench tune). | ot-engine-config, ot-engine-proto | ot-engine-config, ot-engine-proto | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-config` | engine service | AGPL-3.0-or-later | 8,005 | TOML schema, layered loading and validation of the engine configuration; pure. | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-core` | engine service | AGPL-3.0-or-later | 6,507 | Jobs, admission, class queue, stage DAG, cancellation, metrics, transfer meter and readiness; no GPU types. | ot-engine-config | nothing | ot-engine-config | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-diar` | engine service | AGPL-3.0-or-later | 8,912 | The speakrs adapter: runner, Embed and result mapping. | ot-encoder, ot-engine-audio, ot-engine-core, ot-engine-gpu | ot-encoder, ot-engine-core, ot-engine-gpu | ot-engine-audio | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-gpu` | engine service | AGPL-3.0-or-later | 14,412 | NVML, the VRAM governor, model registry, dynamic batchers and runners, pinned staging, CUDA runtime glue, top-k and DevicePcm. | ot-engine-config, ot-engine-core, ot-ptx-sm120, ot-ptx-sm75, ot-ptx-sm80 | ot-engine-config, ot-engine-core, ot-ptx-sm120, ot-ptx-sm75, ot-ptx-sm80 | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-live` | engine service | AGPL-3.0-or-later | 22,177 | Live sessions: the /v1/live wire protocol, live token check, sequence slots, the PCM ring and the session loop, and the seams the live ASR, ... | ot-cluster, ot-diart, ot-engine-asr, ot-engine-assemble, ot-engine-audio, ot-engine-core, ot-engine-vad | ot-cluster, ot-diart, ot-engine-asr, ot-engine-assemble, ot-engine-audio, ot-engine-core, ot-engine-vad | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-playback` | engine service | AGPL-3.0-or-later | 6,393 | On-demand HLS playback: sessions, a fragmented-MP4 segmenter, the playlist and a bounded segment cache over the sandboxed media child. | ot-engine-audio | ot-engine-audio | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-proto` | engine service | AGPL-3.0-or-later | 335 | Contract v1 of ot-engine and the vendored KServe Open Inference Protocol v2: tonic and prost types generated from engine/proto at build time. No ... | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-server` | engine service | AGPL-3.0-or-later | 44,668 | The `ot-engine` binary: tonic services, axum routes, auth, health and CLI. | any (the binary) | ot-cluster, ot-cpu, ot-engine-align, ot-engine-asr, ot-engine-assemble, ot-engine-audio, ot-engine-config, ot-engine-core, ot-engine-diar, ot-engine-gpu, ot-engine-live, ot-engine-playback, ot-engine-proto, ot-engine-text, ot-engine-vad, ot-whisper | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-text` | engine service | AGPL-3.0-or-later | 8,370 | The engine's Text service glue: bounds, roles, class-queue admission, tokenization and the backend traits of classification, reranking, ... | ot-encoder, ot-engine-assemble, ot-engine-config, ot-engine-core, ot-engine-gpu, ot-pii, ot-spacy | ot-encoder, ot-engine-assemble, ot-engine-config, ot-engine-core, ot-engine-gpu, ot-pii, ot-spacy | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-engine-vad` | engine service | AGPL-3.0-or-later | 4,689 | Silero voice activity scan over PCM blocks: speech probabilities and regions, on the CPU or a CUDA card. | ot-cpu, ot-engine-audio, ot-engine-core, ot-nn | ot-cpu, ot-engine-audio, ot-nn | ot-engine-core | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-cluster` | model / numeric | AGPL-3.0-or-later | 1,804 | Cross-file speaker clustering on the CPU: threshold-graph components, complete linkage and the scipy flat cut, with v0.7.0's exact flat clusters ... | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-cpu` | model / numeric | Apache-2.0 | 1,431 | The engine's CPU compute layer: single-precision matrix products on a maintained GEMM kernel and a bounded thread pool sized by the [cpu] budget, ... | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-diart` | model / numeric | AGPL-3.0-or-later | 2,965 | diart's online speaker diarization on the CPU: constrained incremental clustering, Hamming delayed aggregation and binarise, ported with parity ... | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-encoder` | model / numeric | Apache-2.0 | 15,584 | Native encoder runtime for the text and audio models (BERT, RoBERTa/XLM-R, DistilBERT, MPNet, DeBERTa-v2, wav2vec2): weight export and loading, ... | ot-cpu, ot-nn, ot-whisper | ot-cpu, ot-nn, ot-whisper | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-encoder-bench` | model / numeric | Apache-2.0 | 532 | Bench and leg binary of ot-encoder: export, host reference runs, and the device stage and sweep legs. | ot-encoder | ot-encoder | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-nn` | model / numeric | Apache-2.0 | 9,818 | Shared encoder kernels: the nn kernel areas and the reused Whisper areas on one runtime, their launchers, host references and kernel parity. | ot-nn-ptx-sm75, ot-nn-ptx-sm80, ot-whisper | ot-nn-ptx-sm75, ot-nn-ptx-sm80, ot-whisper | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-pii` | model / numeric | Apache-2.0 | 5,862 | Presidio-compatible PII analysis on the CPU in Rust: the recognizers, validators, context enhancer, spaCy NER (on ot-spacy) and duplicate removal ... | ot-spacy | ot-spacy | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-spacy` | model / numeric | Apache-2.0 | 4,624 | spaCy en_core_web_sm 3.8.0 on the CPU in Rust: the package reader, string hashing, lexeme attributes, the tokenizer, the attribute ruler, the rule ... | ot-spacy-nn | ot-spacy-nn | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-spacy-nn` | model / numeric | Apache-2.0 | 3,550 | CPU port of the thinc layers, the tagger, the transition-based parser and NER of spaCy en_core_web_sm 3.8.0, read from the original package files. | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-whisper` | model / numeric | Apache-2.0 | 42,358 | Native Whisper runtime: weight export and loading, decode options, search semantics, quality rules, the host reference and the parity helpers. | ot-cpu, ot-whisper-ptx-sm75, ot-whisper-ptx-sm80 | ot-cpu, ot-whisper-ptx-sm75, ot-whisper-ptx-sm80 | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-whisper-bench` | model / numeric | Apache-2.0 | 3,969 | Bench and leg binary of ot-whisper: kernel, stage, pipeline and sweep legs. | ot-engine-asr, ot-engine-core, ot-whisper | ot-engine-asr, ot-engine-core, ot-whisper | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-nn-ptx-sm75` | kernel artefacts | Apache-2.0 | 116 | Generated PTX and cubin artifacts of the shared encoder kernels (ot-nn) for the sm75 tier (Apache-2.0, like engine/kernels). | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-nn-ptx-sm80` | kernel artefacts | Apache-2.0 | 66 | Generated PTX and cubin artifacts of the shared encoder kernels (ot-nn) for the sm80 tier (Apache-2.0, like engine/kernels). | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-ptx-sm120` | kernel artefacts | Apache-2.0 | 5 | Generated PTX kernel artifacts for sm120 (Apache-2.0, like engine/kernels). | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-ptx-sm75` | kernel artefacts | Apache-2.0 | 67 | Generated PTX kernel artifacts for sm75 (Apache-2.0, like engine/kernels). | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-ptx-sm80` | kernel artefacts | Apache-2.0 | 5 | Generated PTX kernel artifacts for sm80 (Apache-2.0, like engine/kernels). | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-whisper-ptx-sm75` | kernel artefacts | Apache-2.0 | 109 | Generated PTX and cubin artifacts of the native Whisper kernels for the sm75 tier (Apache-2.0, like engine/kernels). | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `ot-whisper-ptx-sm80` | kernel artefacts | Apache-2.0 | 66 | Generated PTX and cubin artifacts of the native Whisper kernels for the sm80 tier (Apache-2.0, like engine/kernels). | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |
| `xtask` | tooling | AGPL-3.0-or-later | 4,261 | Repository chores for the engine workspace, run as `cargo xtask <task>`. | nothing | nothing | - | confirmed (lines via wc, licence, allowed\_internal() set and real normal+build deps re-derived by script) |

Result: every real edge is allowed (0 violations), and `allowed_internal()` names every member.

| Finding | Evidence | Fix | Owner | verified |
|---|---|---|---|---|
| Three allowed edges nobody uses | `ot-engine-core -> ot-engine-config`, `ot-engine-diar -> ot-engine-audio`, `ot-engine-vad -> ot-engine-core` are in `allowed_internal()` and in no manifest (table, last column) | Remove the three from the rows (and from the README map), so the map states the real graph; a later need adds the edge back with its reason | RS-3 | confirmed (core->config, diar->audio, vad->core are in allowed\_internal() and in no manifest; script) |
| Stale layering comment | The `ot-cluster` row says "only ot-engine-server (the Cluster RPC) depends on it"; `engine/crates/ot-engine-live/Cargo.toml` depends on it too (and `LIVE_DEPS` says so) | Reword to "the server (Cluster RPC) and the live crate (consolidation)" | RS-3 | confirmed (layering.rs comment "only ot-engine-server ... depends on it"; ot-engine-live/Cargo.toml:18 depends on ot-cluster) |
| Manifest points at a missing note | `engine/Cargo.toml` line 2: "Crate map and layering: the v0.8.0 engine foundation design notes" (not in the repo) | Point at `engine/README.md` (plan step RS-3.5) | RS-3 | confirmed (engine/Cargo.toml line 2; no such design note in the repo, rg) |
| Apache-2.0 bench on AGPL crates | `ot-whisper-bench` declares Apache-2.0 and normally depends on `ot-engine-asr` and `ot-engine-core` (AGPL-3.0-or-later); the workspace comment calls this "DN-2, provisional" | Owner decision: relicense the bench AGPL, or move the word-timing helper it needs out of `ot-engine-asr` into `ot-whisper` | owner (licence), then RS-3 | confirmed (ot-whisper-bench Apache-2.0, normal dep on ot-engine-asr and ot-engine-core; Cargo.toml comment DN-2) |

## 2. Clones (jscpd)

Command (the repo's pinned jscpd 5.4.3, the flags of `scripts/guards/check_duplicates.py`):
`frontend/node_modules/.bin/jscpd engine/crates engine/xtask --min-tokens 100 --format rust --ignore '**/target/**' --reporters json --output <dir>`.
Result: 105 clones (0.64 %). A clone is "test-side" when either file is under `tests/`,
`examples/`, `benches/` or is a `*_tests.rs` / `tests.rs` module. Every row below was diffed
line by line (Python `difflib`) and read.

Across crates, source on both sides (11):

| Clone | Class | Home and layering | Owner | verified |
|---|---|---|---|---|
| `ot-encoder/src/export/mod.rs:41-67` = `ot-whisper/src/export/mod.rs:37-63` (2 lines differ: imports) | shared helper | `ot-whisper::export` already owns the snapshot export that `ot-encoder` reuses (`ot_encoder::export::hf` names it); `ot-encoder -> ot-whisper` is allowed | RS-4 | confirmed (difflib: 27 lines each, only the use line differs) |
| `ot-encoder/src/export/mod.rs:69-90` = `ot-whisper/src/export/mod.rs:65-86` (identical) | shared helper | same | RS-4 | confirmed (difflib: identical, 22 lines) |
| `ot-encoder/src/manifest.rs:21-48` = `ot-whisper/src/manifest.rs:23-50` (only `MANIFEST_FORMAT` differs) | shared helper | `ot-encoder` already re-exports `Source`, `TensorEntry`, `WeightDtype` from `ot_whisper::manifest`; the reader becomes one function over the format string; edge allowed | RS-4 | confirmed (difflib: only MANIFEST\_FORMAT differs; ot-encoder manifest.rs:12 re-exports Source, TensorEntry, WeightDtype) |
| `ot-encoder/src/manifest.rs:72-99` = `ot-whisper/src/manifest.rs:272-299` (one field differs) | shared helper | the common manifest fields as one struct in `ot-whisper::manifest`, each crate adding its own; edge allowed | RS-4 | confirmed (difflib: one field line differs) |
| `ot-engine-asr/src/whisper/plan.rs:236-244` (`pad_chunks`) = `ot-engine-vad/src/regions.rs:105-113` (`pad_regions`), identical bodies | shared helper | one `pub fn` in `ot-engine-vad::regions`; `ot-engine-asr -> ot-engine-vad` is allowed | RS-4 | confirmed (difflib: only the fn name differs; ot-engine-vad is a non-optional dep of ot-engine-asr) |
| `ot-engine-bench/src/load/grpc.rs:25-35` = `ot-engine-server/src/client/diar.rs:73-83` (channel and size-limit setup) | coincidence under the layering | the bench may depend only on config and proto (`PROTO_USERS`); leave both, allowlist entry "bench may not depend on the server" | XL-G (allowlist) | confirmed (11 lines each, 1 line differs; bench may depend only on config and proto per allowed\_internal()) |
| `ot-nn-ptx-sm75/src/lib.rs:75-116` = `ot-nn-ptx-sm80/src/lib.rs:25-66` | generated | written by `cargo xtask kernels build` ("Generated ... do not edit"); allowlist | XL-G (allowlist) | confirmed (difflib equal up to 1 line; files carry "Generated by cargo xtask kernels build; do not edit") |
| `ot-nn-ptx-sm75/src/lib.rs:91-116` = `ot-ptx-sm75/src/lib.rs:42-67` | generated | same | XL-G | confirmed (difflib equal up to 1 line; files carry "Generated by cargo xtask kernels build; do not edit") |
| `ot-nn-ptx-sm75/src/lib.rs:91-116` = `ot-whisper-ptx-sm75/src/lib.rs:84-109` | generated | same | XL-G | confirmed (difflib equal up to 1 line; files carry "Generated by cargo xtask kernels build; do not edit") |
| `ot-whisper-ptx-sm75/src/lib.rs:68-109` = `ot-whisper-ptx-sm80/src/lib.rs:25-66` | generated | same | XL-G | confirmed (difflib equal up to 1 line; files carry "Generated by cargo xtask kernels build; do not edit") |
| `ot-pii/src/unicode.rs:116-130` = `ot-spacy/src/unicode.rs:15-29` (`in_ranges`, identical) | shared helper | make `ot_spacy::unicode::in_ranges` public and call it from `ot-pii`; `ot-pii -> ot-spacy` is allowed | RS-4 | confirmed (difflib identical, both pub(crate) in\_ranges; ot-spacy unicode is pub mod, ot-pii already imports it) |

Across crates with a test side (13): 10 are test fixtures written twice (wav2vec2 example
loaders, playback route fixtures, kernel-test launch helpers in `ot-nn/tests` and
`ot-whisper/tests`, `native_variants.rs` and `export_variants.rs`); they stay, counted in the
duplicates baseline (XL-G). One is a real defect:

| Finding | Evidence | Fix | Owner | verified |
|---|---|---|---|---|
| A test checks its own copy of production code | `engine/crates/ot-whisper/tests/model_metrics.rs:33-77` re-declares `EngineObserver`, the adapter of `engine/crates/ot-engine-asr/src/whisper/native/engine.rs:46-94`, and says "The adapter here is the binding the engine's native backend installs". The copies have already drifted: production converts with `u64::try_from(items).unwrap_or(u64::MAX)`, the test copy with `items as u64`. A regression in the real adapter cannot fail this test | Move the test to `engine/crates/ot-engine-asr/tests/` (it may dev-depend on `ot-whisper`) and drive the real `EngineObserver`; delete the copy. Watch it fail first by breaking one label in the real adapter | RS-4 | confirmed (model\_metrics.rs:33-77 vs native/engine.rs:46-94; drift u64::try\_from vs "as u64" present) |

Inside one crate, source files (18): `ot-encoder/src/device/exec.rs` and `exec32.rs` (3 clones:
the FP16 and FP32 paths of the same passes, `w.half` against `w.float`), `ot-engine-text/src/native/encoder.rs`
and `span.rs` (3: model registration and the batch `execute` of two model kinds),
`ot-engine-gpu/src/runner.rs:252-268` = `:293-309` (`spawn` and `spawn_continuous` thread setup),
`ot-engine-audio/src/spool/read.rs:123-134` = `:170-181` (identical readiness check),
`ot-engine-server/src/asr/recognise.rs:631-641` = `recognise/on_demand.rs:105-115` (decode
then words), `ot-nn/src/kernels/leg/fp32.rs` against `relattn.rs` and `span.rs` (3: FP32 and
FP16 measurement legs), `ot-whisper/src/align/dtw.rs:60-70` = `:119-129` (two DTW variants: one
forbids vertical moves; a coincidence), `ot-engine-server/src/models/nemo.rs:114-122` = `:144-152`
(two checkpoint JSON constants: data, a coincidence), and 4 inside `#[cfg(test)]` code in `src/`
(`ot-encoder/src/audio.rs` and `families/wav2vec2/plan.rs`, `families/wav2vec2.rs`,
`ot-engine-diar/src/result.rs`, `ot-engine-text/src/fake/tiny.rs`). RS-4 extracts one in-crate
helper for `spool/read.rs`, `gpu/runner.rs`, `text/native` registration and `recognise`; the
FP16/FP32 pairs stay until a generic over the element type is measured to cost nothing (record
them in the duplicates baseline with that reason); the two coincidences are allowlist entries.
Test-side in-crate clones: 63 (`ot-engine-server` 14, `ot-engine-live` 10, `ot-engine-playback`
9, `ot-whisper` 8, `ot-encoder` 6, others 1 to 3): counted by XL-G, no per-row triage here.

## 3. Same-named public items and repeated concepts

Command: a Python scan of `pub` / `pub(crate)` top-level `fn` in `engine/crates/*/src` (not
`src/bin`), and of `pub enum|struct|type` named `*Error` or `Result`. 41 function names occur in
more than one crate. Read one by one, 37 are different concepts under a common verb (`run`,
`load`, `router`, `rows`, `apply`, `parse`, `verify`, ...) or the generated `ptx`/`cubin` pair of
the kernel artefact crates. The concept search (sha256, hex, Python whitespace, softmax,
sigmoid, cosine, f16, model-dir resolution) found the same concept under different names too.

| Concept | Implementations | Agree? | One home | Owner | verified |
|---|---|---|---|---|---|
| Python `str.strip()` / `str.isspace` | `ot-whisper/src/search/quality.rs:105` `py_strip` (pub), `ot-engine-asr/src/whisper/mod.rs:32` `py_strip`, `ot-engine-assemble/src/text.rs:11` `is_py_space` + `py_strip`; the same `'\u{1c}'..='\u{1f}'` set is also inlined in `ot-engine-asr/src/whisper/split.rs`, `ot-engine-text/src/native/lexical/ptb.rs`, `ot-engine-text/src/native/punkt/fallback.rs` | yes, today | `ot-whisper` (`ot-engine-asr` depends on it); `ot-engine-assemble` and `ot-engine-text` may not reach `ot-whisper` under the layering, so either the helper moves to a leaf crate both may use, or each keeps one private copy with an allowlist reason. RS-4 decides by layering, not by loosening it | RS-4 | corrected: ot-whisper is an OPTIONAL dep of ot-engine-asr (feature native) while its py\_strip is unconditional; the inline set is in ptb.rs and fallback.rs, not asr split.rs |
| Lower-case hex of a digest | 14 sites in 10 crates (`ot-whisper/src/export/mod.rs:221` `hex`, `ot-engine-server/src/models/mod.rs:144` `hex`, `ot-engine-config/src/hash.rs:24`, `ot-engine-diar/src/bank.rs:229` `sha256_hex`, `ot-engine-bench/src/tune/cli.rs:175` `sha256_hex`, and inline `format!("{b:02x}")` in `ot-engine-vad/src/silero.rs:222`, `ot-engine-live/src/persist/uploader.rs:293`, `ot-engine-bench/src/tune/cell.rs:102`, `ot-engine-bench/src/mint.rs:68`, `ot-whisper/src/tune.rs:77`, `ot-pii/src/email.rs:212`, `ot-engine-gpu/src/nvml.rs:137`, `ot-engine-playback/src/service.rs:219`, `ot-engine-server/src/grpc/file_stream.rs:124`; `ot-engine-gpu/src/card.rs:32` is a PCI bus id, not a digest) | yes | not a hand-rolled helper: `base16ct` 1.0.0 (RustCrypto, already in `engine/Cargo.lock`) `base16ct::lower::encode_string`, added to `[workspace.dependencies]` with an exact pin (<https://docs.rs/base16ct/1.0.0>) | RS-4 | confirmed (14 sites in 10 crates re-read at the stated lines; card.rs:32 is a PCI id) |
| Sorted-range lookup | `ot-pii/src/unicode.rs:117`, `ot-spacy/src/unicode.rs:16` `in_ranges` | identical | `ot-spacy` (list 2) | RS-4 | confirmed (ot-pii unicode.rs:117 and ot-spacy unicode.rs:16 identical) |
| `1 / (1 + e^-x)` in f64 | `ot-encoder/src/reference/ops.rs:70` (scalar), `ot-nn/src/reference/head.rs:5` (slice) | yes | `ot-nn::reference::head` (`ot-encoder -> ot-nn` allowed); the scalar one maps over it | RS-4 | confirmed (ops.rs:70 scalar, head.rs:5 slice; ot-encoder -> ot-nn is allowed) |
| Softmax / log-softmax | `ot-whisper` x4 (reference, CPU, kernel launcher), `ot-nn` x2 (reference, kernel), `ot-engine-align/src/ctc.rs:90` | not compared: references are kept per kernel on purpose (each kernel's parity oracle); `ot-engine-align` may not reach `ot-nn` | no change; recorded as a negative result | - | confirmed (whisper 4 softmax fns, nn 2, align ctc.rs:90) |
| Cosine | `ot-diart/src/cluster.rs:232` (`cosine_distance`, f32 against f64), `ot-engine-assemble/src/recheck.rs:194` (returns `Option`), `ot-engine-live/src/diar/consolidate.rs:306` (0 for a zero vector), `ot-engine-diar/src/embed.rs:163` (mean pairwise) | no: each differs in its zero-vector rule or types, and each follows its oracle (diart, the v0.7.0 recheck). `ot-cluster` has no vector cosine (`components.rs:36` converts a distance) | no change; recorded as a negative result | - | confirmed (cosine at diart:232, assemble:194 Option, live consolidate:306, diar embed:163 mean pairwise) |

Error types: 114 `*Error`/`Result` types in 30 crates; 9 names repeat. Three are parallel copies
of one concept, all between `ot-encoder` and `ot-whisper`: `WeightsError` (variants `Manifest`,
`File`, `Mismatch` in both), `ManifestError` (`Io`, `Json`, `Invalid`; `ot-whisper` adds
`Vocab`), `ExportError` (the same 7 variants). They follow the cloned files of list 2: when the
shared manifest and export code moves to `ot-whisper`, `ot-encoder` uses those error types
(RS-4). The other six (`AlignError`, `ConfigError`, `DecodeError`, `DeviceError`, `Error` in the
three spaCy/PII crates, `TuneError`) name different failures and stay.

## 4. Async hazards

Command: `rg` over `engine/crates/*/src` and `engine/xtask/src` (tests, examples and benches
excluded) for `unbounded_channel`, `mpsc::channel(` (std), `tokio::spawn`/`spawn_blocking`/
`thread::spawn` in statement position, `Endpoint`/`Channel::from_shared`/`reqwest::Client`/
`object_store`, `std::fs` and `thread::sleep` inside `async fn` bodies, and `block_on`. Every hit
was read.

| Site | Kind | Verdict | Fix | Owner | verified |
|---|---|---|---|---|---|
| `engine/crates/ot-engine-audio/src/ffmpeg/decode.rs:86` and the contract at `:151` ("`Ok` after a complete decode (the stream then ends with `None`)") | end of stream = channel close | **fix (fail-open)**: a decode task that panics or is dropped at runtime shutdown also closes `blocks_tx`, and the readers (`wav.rs:172`, `wav.rs:226`, `ingest.rs:298`, `while let Some(..) = blocks.recv()`) take that as a complete decode, so truncated audio passes as whole | Send an explicit end item (`Ok(End { samples })`) or complete a oneshot after `drive` returns `Ok`, and make the readers fail on a close without it. Red test: abort the task mid-stream and assert an error, not a short PCM | RS-4 | confirmed (fixed on phase-0 by 91cf8d38b, merged in 53903ae77; still present at decode.rs:86/151 on this tree) |
| `engine/crates/ot-engine-live/src/session.rs:165` `tokio::spawn(report_end(..))` | detached task | fix: the end report (and the archive outcome it awaits) is outside the server's `TaskTracker` (`engine/crates/ot-engine-server/src/serve.rs:530`), so a drain can drop it; the API's sweeper finalises the session later, but the archive outcome the report carries can be lost | Spawn it on the tracker the server's drain waits on | RS-4 | confirmed (fixed on phase-0 by b75ac8de7, merged in 53903ae77; session.rs:165 on this tree) |
| `engine/crates/ot-engine-server/src/models/pull.rs:297` and `:313` | blocking I/O in `async fn fetch` | fix: `std::fs::File::create`, `write_all` per chunk and `sync_all` on multi-GB model files run on a runtime worker; it is reached from the server (`models/install.rs:435`, admin installs), not only the CLI | `tokio::fs::File` as `engine/crates/ot-engine-server/src/mirror/mod.rs:133` already does | RS-4 | confirmed (fixed on phase-0 by d04453dd3, merged in 53903ae77; pull.rs:297/313 on this tree) |
| `engine/crates/ot-engine-audio/src/spool/read.rs:161-163` | off-runtime wait | fix: `wait_for_more` returns `Wait::Ended` when there is no tokio runtime, so a caller on a plain OS thread reads a still-growing spool as ended. Today's only production caller (`engine/crates/ot-engine-server/src/asr/vad.rs:382`) runs on `spawn_blocking`, which has a runtime handle, so it is latent | Return an error (or take a `Handle`) instead of `Ended`; red test from a `std::thread` | RS-4 | confirmed (fixed on phase-0 by 101c46879, merged in 53903ae77; read.rs:161-163 on this tree; sole caller vad.rs:382 runs on spawn\_blocking) |
| `engine/crates/ot-cpu/src/ordered.rs:43` std `mpsc::channel()` | unbounded | safe: at most `n` items, all produced by the caller's own loop; memory bound = `n` items, the caller (`ot-engine-vad/src/silero.rs:405`) passes the number of VAD passes | - | - | confirmed (ordered.rs:43 std mpsc, silero.rs:405 passes passes.len()) |
| `ot-engine-playback/src/service.rs:332`, `ot-engine-server/src/playback.rs:70`, `ot-engine-text/src/lane.rs:116`, `ot-engine-audio/src/ffmpeg/runner.rs:667`, `:787`, `ot-engine-server/src/media.rs:54`, `ot-engine-server/src/mirror/mod.rs:203` | detached tasks | safe: each is bounded (one per session, one per child, one sweeper for the runtime's life), catches its own errors (the lane worker logs a panicking backend through `spawn_blocking`'s `JoinError`; media routes into the readiness latch; the mirror publish has `PUBLISH_TIMEOUT`) | - | - | confirmed (7 detached tokio::spawn sites re-read at the stated lines) |
| `ot-engine-server/src/live.rs:394` live control channel | no per-call `timeout` on the `Endpoint` | safe on the engine side: every call goes through `with_retry` (`ot-engine-live/src/control.rs:166`), which wraps each attempt in `tokio::time::timeout`. Only `checkpoint` sets `grpc-timeout`, so the API keeps working on an abandoned `heartbeat` / `session_ended` | Set `req.set_timeout` on all three calls | RS-4 | confirmed (live.rs:394 Endpoint has connect\_timeout only; control.rs with\_retry wraps each attempt in tokio::time::timeout; set\_timeout only at live.rs:458) |
| `ot-engine-server/src/client/diar.rs:92`, `ot-engine-bench/src/load/grpc.rs:69`, `ot-engine-audio/src/source/presigned.rs:56`, `ot-engine-server/src/models/pull.rs:203`, `ot-engine-bench/src/cell/engine.rs:74`, `ot-engine-bench/src/mint.rs:198`, `ot-engine-audio/src/source/object.rs:57` | network clients | safe: connect and call timeouts set (object_store's own 30 s request default applies to the S3 source) | - | - | confirmed (all 7 clients set connect and call timeouts; mint.rs:198 Client::new() has a per-request .timeout(10 s)) |
| Servers: `ot-engine-server/src/grpc/mod.rs:111` (tonic `timeout`), `http.rs:239`, `http/playback.rs:95`, `http/openai/*`, `oip/rest.rs:55` (`TimeoutLayer`, `DefaultBodyLimit`) | inbound limits | safe | - | - | confirmed (grpc/mod.rs:111 timeout, http.rs:239 and http/playback.rs:95 TimeoutLayer, oip/rest.rs:55 DefaultBodyLimit, openai uses both) |
| `ot-engine-gpu/src/registry.rs:694` `thread::sleep`; `ot-engine-diar/src/runner.rs:563`, `:672` `block_on` | blocking | safe: documented "call it on a model runner thread or the blocking pool"; the runner owns its OS thread and runtime | - | - | confirmed (registry.rs:694 thread::sleep, diar runner.rs:563 and :672 block\_on) |
| `ot-engine-audio/src/ffmpeg/runner.rs:464`, `ffmpeg/input.rs:113` `create_dir_all`; `ffmpeg/media.rs:264` `metadata` | blocking calls in async | safe in practice (one directory create or stat per job); listed so a reviewer does not re-derive it | - | - | confirmed (runner.rs:464, input.rs:113 create\_dir\_all; media.rs:264 metadata) |

Negative results: no `tokio::sync::mpsc::unbounded_channel`, crossbeam, flume or async-channel
unbounded queue in production code; no `std::sync::Mutex` guard is held across `.await`
(`clippy::await_holding_lock` is denied workspace-wide). The bench binaries (`ot-engine-bench`
CLIs) use `std::fs` inside their own single-purpose runtimes: not a hazard. Not checked: a
`VecDeque` that grows without a cap (50 production sites; reading each is RS-4's job when it
touches the crate).

## 5. `tools/engine-spikes`

Binaries (from `cargo metadata --no-deps` of both spike workspaces): `spike-asr` (6:
`spike-batching-asr`, `spike-parakeet`, `spike-redecode`, `spike-residency`, `spike-stream`,
`spike-whisper-ct2`), `spike-contention`, `spike-coresidency`, `spike-demux` (3: `spike-demux`,
`ot-demux-child`, `orphan-parent`), `spike-diar` (5: `spike-batching-diar`, `spike-embed-drift`,
`spike-speakrs-diarize`, `spike-speakrs-tune`, `spike-voiceprint-calib`), `spike-transfer`;
`whisper-native` (`whisper-native`, `xtask`). Command for each name `N`:
`rg -l --hidden -g '!.git' -g '!tools/engine-spikes/**' -e N -e N_with_underscores .`

| What outside `tools/` uses the spikes | Kind | Action | Owner | verified |
|---|---|---|---|---|
| `scripts/paper_bench/programme_legs.py:147-185` runs `spike-speakrs-diarize` (leg U); `run.py:60`, `cli.py:291` (`--spike-bin-dir`) | runs a binary | move into `ot-engine-bench` (plan RS-2.1) | RS-2 | confirmed (programme\_legs.py:147-185, run.py:60, cli.py:291 name the spike bin dir) |
| `backend/tests/unit/test_paper_bench_flag_contract.py:44` reads `tools/engine-spikes/crates/spike-diar/src`; `backend/tests/unit/test_paper_bench_programme.py:70` asserts the leg order by the binary's name | reads the source, names the binary | re-point (RS-2.2); `test_paper_bench_programme.py` is not in RS-2's "Owns" line yet (coordinator adds it) | RS-2 | confirmed (test\_paper\_bench\_flag\_contract.py:44, test\_paper\_bench\_programme.py:70-72) |
| `tools/engine-spikes/whisper-native/py/make_fixtures.py` writes the fixtures of `engine/crates/ot-engine-asr/tests/whisper_words.rs` (its header says so) | fixture generator still needed | move to `scripts/engine_fixtures/` before `tools/` is deleted; RS-2's "Owns" line does not name it yet | RS-2 (coordinator adds the path) | confirmed (make\_fixtures.py writes fw\_words fixtures; whisper\_words.rs:3-4 names it) |
| `engine/upstream/UPSTREAM_PRS.md:165-176` verifies the upstream patches with a command run in `tools/engine-spikes` | doc command | re-point at the engine workspace | RS-2 (coordinator adds the path) | confirmed (UPSTREAM\_PRS.md:170 and :176 name tools/engine-spikes) |
| `backend/tests/unit/test_orphan_check.py:95` names `ot-demux-child` as a process path string | test data only | none needed | - | confirmed (test\_orphan\_check.py:95 builds a path string with ot-demux-child) |
| `engine/rust-toolchain.toml` comment, `engine/deny.toml` comment, `engine/config/profiles/rtx3080ti-12g.toml`, `engine/config/defaults.toml` (`spike-redecode`), `engine/crates/ot-engine-asr/src/whisper/words.rs:13` ("Lifted from the S11 spike") | history comments | reword to name the commit (plan RS-2) | RS-2 | confirmed (rust-toolchain.toml, deny.toml, rtx3080ti-12g.toml, defaults.toml:843, words.rs:13 name the spikes) |
| Hooks, CI step, Dependabot, `scripts/dependency-audit.py`, `scripts/orphan_check.py`, `.gitignore`, `pyproject.toml:61` (ruff per-file ignores for `tools/engine-spikes/**`), `scripts/guards/check_ruff_ratchet.py:48`, `scripts/guards/tiers.toml` (`tools/engine-spikes/**` in `tier.precommit`), `backend/tests/unit/tooling/test_tool_scope_complete.py` (3 `Gap` rows naming RS-2), `scripts/guards/baselines/{ruff_families,test_skips}.txt` | gate wiring | delete with `tools/`; `pyproject.toml`, `check_ruff_ratchet.py`, `tiers.toml` and the two baselines are not in RS-2's "Owns" line yet | RS-2 (coordinator adds the paths) | confirmed (each listed file names engine-spikes, rg -c; also dependabot.yml and pre-commit.yml) |

Every other spike binary (16 of 18) has no caller outside history comments and design notes.
`ot-engine-bench` holds no copy of any spike code (`rg -n -i 'spike' engine/crates/ot-engine-bench/src`
is empty); it is a wire client, so `spike-speakrs-diarize` (which links speakrs) arrives there as
new code with its dependencies.

## 6. Large files (860 lines or more)

| File | Lines | One concern? | Action | Owner | verified |
|---|---|---|---|---|---|
| `engine/crates/ot-engine-config/tests/validate.rs` | 1,214 | yes: 52 validation tests | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-audio/tests/ffmpeg_media.rs` | 1,087 | no: probe, thumbnail and playback rendition tests (its own header lists the three) | split by feature, tests moved verbatim | RS-4 | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-whisper/tests/batch_invariance_gpu.rs` | 975 | yes: contract BI-1 | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-live/src/session.rs` | 970 | no: the start handshake (`await_start`, `parse_start`, `resolve_engine`, `refuse_*`, `check_lookahead`, about 230 lines) beside the running loop (`Running`, 340 lines) | move the handshake to `session/start.rs` | RS-4 | corrected: lines 970 and the verdict hold, but the start handshake (await\_start 212 to refuse\_lookahead ~375) is about 170 lines, not 230; Running is 530-870 |
| `engine/crates/ot-engine-playback/src/service.rs` | 954 | yes: the session table and its request paths (one `impl Playback`) | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-gpu/src/registry.rs` | 947 | yes: already split into seven submodules | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-live/src/asr/streaming.rs` | 937 | yes: the streaming engine | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-diar/src/runner.rs` | 937 | yes: the runner thread | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-server/src/models/nemo.rs` | 926 | no: a gzip/tar archive reader with its own decompression-ratio guard (`open_archive`, `copy_member`, `DEFLATE_MAX_RATIO`) beside the NeMo checkpoint table and vocab conversion | move the archive reader to `models/archive.rs` | RS-4 | confirmed (926 lines; DEFLATE\_MAX\_RATIO 288, open\_archive 294, copy\_member 314) |
| `engine/crates/ot-engine-config/src/validate.rs` | 898 | yes: already split (`fleet`, `mirror`, `live`) | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-asr/tests/parakeet_backend.rs` | 879 | yes | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |
| `engine/crates/ot-engine-server/tests/models_cli.rs` | 861 | yes | keep | - | confirmed (wc -l equals the stated lines; concern reading holds) |

None is over the file-size cap (`scripts/guards/check_file_size.py`).

## 7. Engine scripts

| Script | Needs | Verdict | Owner | verified |
|---|---|---|---|---|
| `scripts/engine-cargo-hook.sh` | cargo only | stays: the one entry of hooks and CI (plan RS-5) | - | confirmed (pre-commit entries and engine.yml call scripts/engine-cargo-hook.sh) |
| `scripts/lib/engine-patched-cargo.sh` | cargo only (`cargo fetch`, `cargo xtask upstream vendor`, then cargo with `--config patch...`, restoring `Cargo.lock`) | becomes `cargo xtask patched <cargo args>` with the same exit status; callers `scripts/run-diarization-gpu-tests.sh`, `scripts/voiceprint-short-clip-eval.sh` re-pointed | RS-5 | corrected: callers also include scripts/speaker\_bank/run-bank.sh:148, engine/README.md:117 and backend/tests/unit/test\_engine\_patched\_cargo\_paths.py:16 (rg); RS-5 must re-point them |
| `scripts/engine-spikes-gate.sh` | cargo only | deleted with the spikes | RS-2 | confirmed (cargo-only gate script; also named in tiers.toml, layout\_scripts.txt and engine-spikes-\* hooks) |
| `scripts/engine-image-build.sh`, `scripts/engine-test-ffmpeg.sh`, `scripts/kernel-builder.sh` | Docker | stay | - | confirmed (each runs docker) |
| `scripts/engine-smoke.sh`, `scripts/engine_probes.py`, `scripts/engine_probe_rss.py`, `scripts/engine_metrics_snapshot.py`, `scripts/engine-asr-runs.py` | the stack or a running engine | stay | - | confirmed (files exist; stack or engine based) |
| `scripts/gen-engine-proto.sh` | Python (`grpc_tools`) | stays | - | confirmed (gen-engine-proto.sh:97 grpc\_tools.protoc) |
| `scripts/generate-engine-model-catalog.py` | Python (imports the backend catalog) | stays | - | confirmed (inserts backend/ on sys.path, imports the catalog) |
| `scripts/engine_fixtures/*.py` (10) | Python oracles (NLTK, faster-whisper, `regex`) | stay | - | corrected: 9 .py files in scripts/engine\_fixtures (10 files with run\_parakeet\_baseline3.sh), not 10 .py |
| `scripts/engine_fixtures/run_parakeet_baseline3.sh`, `scripts/wn_oracle/run-*.sh`, `scripts/voiceprint-short-clip-eval.sh` | cargo plus a Python scorer and a GPU | stay | - | confirmed (run\_parakeet\_baseline3.sh, wn\_oracle run-\*.sh x4, voiceprint-short-clip-eval.sh exist) |
| `engine/crates/ot-engine-audio/tests/golden/make_waveform_golden.py`, `engine/crates/ot-whisper/tests/fixtures/synth/crisper/make_layout.py` | Python | stay beside their fixtures | - | confirmed (both files exist) |

Plan finding: RS-5's "Done: every remaining engine script needs Docker or the stack" is false for
the Python oracle generators, which need neither and cannot become `xtask`. The line should read
"needs Docker, the stack, a GPU or a Python oracle". Owner: the coordinator (plan text).

## 8. Public items no other crate uses

### Tool choice for XL-G5

| Candidate | Verdict | verified |
|---|---|---|
| `unreachable_pub` (denied today) | cannot see across crates: an item reachable from the library root is "reachable" even if no crate uses it (rustc lint listing) | confirmed (unreachable\_pub = "deny" at engine/Cargo.toml:313) |
| cargo-workspace-unused-pub 0.1.0 (cpg314) | rejected: reports `pub` methods only (its TODO: "Support other objects than only methods"), git-only install, no machine-readable output, no suppression. It runs rust-analyzer SCIP underneath anyway | n/a: claim about an external tool not checkable offline; moot, XL-G5 shipped the rust-analyzer scip guard |
| warnalyzer | rejected: built on save-analysis, which rustc removed | n/a: external tool claim, not checkable offline; moot after the tool choice |
| rustdoc JSON (`cargo +nightly rustdoc -- --output-format json`) | rejected: nightly only, and it lists items and signatures, not uses in function bodies | n/a: external tool claim, not checkable offline; moot after the tool choice |
| **rust-analyzer `scip`** | **chosen** | confirmed (scripts/guards/check\_unused\_pub.py uses rust-analyzer scip, PIN 1.97.1, pre-push) |

Choice: `rust-analyzer scip engine --config-path <cfg> --output <tmp>/index.scip`, from the
rust-analyzer component of the pinned engine toolchain (`engine/rust-toolchain.toml`, 1.97.1).
The guard pins it by `rust-analyzer --version` and exits 2 when it is missing. **It is not
installed today** (`rust-analyzer --version` says "Unknown binary 'rust-analyzer' in official
toolchain '1.97.1'"): the coordinator runs `rustup component add rust-analyzer --toolchain 1.97.1`
before XL-G5's real-tree run. How the guard must read it:

- An item is a `pub` item of a library target with a definition occurrence; it is **used** when
  any reference occurrence sits in a document outside that library's `src/` minus `src/bin/`
  (another crate, or the same package's `tests/`, `examples/`, `benches/` or binaries: narrowing
  it would break those). Classify by the referencing document's path, not by the SCIP package
  descriptor: rust-analyzer gives every target of a package one descriptor (issue #23799).
- Key: `<crate>::<module path>[::<impl type>]::<item>`, the key of the appendix below.
- Reading the index: the `protobuf` runtime already pinned in `backend/requirements.txt`
  (7.36.2) with modules generated from `scip.proto` at a pinned tag of
  <https://github.com/scip-code/scip> by `grpcio-tools` (pinned in
  `backend/requirements-dev.txt`). XL-G5's "Owns" line needs one more path for the vendored
  `scip.proto`.
- Stage: **pre-push**. rust-analyzer runs build scripts and starts the proc-macro server for
  `scip` (issue #23710); `--config-path` sets `cargo.targetDir` under
  `.claude/tmp/cargo-target/unused-pub`, so nothing lands in the tree.

### Count and list (text scan; the SCIP run is pending)

Until the tool runs, a compile-free text scan gives a **lower bound**: for each `pub` (not
`pub(crate)`) `fn|struct|enum|trait|type|const|static|union` in a library's `src/` (outside
`#[cfg(test)]` modules and `src/bin/`), the identifier is searched as a word in every other `.rs`
file of `engine/` (comments stripped). A name that also exists in another crate counts as "used"
even when it is a different item, so SCIP will find more, never fewer. Script:
`.claude/tmp/rs-1/unused_pub_scan.py` (scratch, deleted at the end of RS-1; the method is this
paragraph).

| Crate | pub items | used by another crate (X) | only by own tests, examples or binaries (T) | only inside its own library (I) | named nowhere (N) | verified |
|---|---|---|---|---|---|---|
| `ot-cluster` | 40 | 23 | 3 | 14 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-cpu` | 27 | 25 | 2 | 0 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-diart` | 64 | 55 | 7 | 2 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-encoder` | 329 | 228 | 16 | 82 | 3 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-align` | 35 | 24 | 3 | 8 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-asr` | 272 | 184 | 34 | 54 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-assemble` | 44 | 29 | 5 | 10 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-audio` | 254 | 173 | 20 | 60 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-bench` | 286 | 137 | 31 | 118 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-config` | 140 | 95 | 6 | 38 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-core` | 158 | 137 | 3 | 17 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-diar` | 173 | 115 | 25 | 31 | 2 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-gpu` | 320 | 258 | 34 | 28 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-live` | 389 | 260 | 70 | 58 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-playback` | 134 | 92 | 16 | 25 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-proto` | 2 | 2 | 0 | 0 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-server` | 616 | 289 | 69 | 257 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-text` | 166 | 113 | 23 | 30 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-engine-vad` | 67 | 58 | 6 | 1 | 2 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-nn` | 213 | 173 | 16 | 24 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-nn-ptx-sm75` | 2 | 2 | 0 | 0 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-nn-ptx-sm80` | 2 | 2 | 0 | 0 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-pii` | 48 | 39 | 5 | 3 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-ptx-sm75` | 2 | 2 | 0 | 0 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-spacy` | 119 | 67 | 18 | 33 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-spacy-nn` | 127 | 63 | 21 | 43 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-whisper` | 949 | 658 | 106 | 184 | 1 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-whisper-ptx-sm75` | 2 | 2 | 0 | 0 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| `ot-whisper-ptx-sm80` | 2 | 2 | 0 | 0 | 0 | confirmed (items, X, N and I+T re-counted per crate by script; I/T split depends on the unspecified rule and was not reproduced) |
| **total** | 4982 | 3307 | 539 | 1120 | 16 | confirmed (columns sum to 4,982, X 3,307, N 16, I+T 1,659 by script) |

Classes I and N (1,136 items) are the unused-`pub` findings RS-4 narrows to `pub(crate)` (then
`dead_code` names the dead ones). T items stay `pub`: their consumers are the package's own tests
or binaries. `ot-engine-server`'s 257 I items are inside the binary's library and used by
nothing but that library.

The 16 items named nowhere (`rg -w <name> engine` finds only the definition or a doc link; none
appears outside `engine/`), dead code today, deleted by RS-4:
`ot-engine-config::models_schema::AsrModelConfig`, `ot-engine-core::registry::live_jobs`,
`ot-engine-audio::spool::release_pages`, `ot-engine-diar::bank::LABELS_SCHEMA`,
`ot-engine-diar::fake::fail_once`, `ot-encoder::audio::feature_width`,
`ot-encoder::device::backend::weight_bytes`, `ot-encoder::layout::derived_shapes`,
`ot-whisper::manifest::encoder_head_dim`, `ot-engine-vad::frames::scanned_samples`,
`ot-engine-vad::frames::frame_range`, `ot-engine-live::asr::redecode::windows_dropped`,
`ot-engine-server::asr::recognise::parakeet_descriptors`, `ot-engine-playback::playlist::is_copy`,
`ot-pii::recognizer_names`, `ot-spacy::strings::symbol_count`.

The full I and N list (the initial `rust_unused_pub.txt` for XL-G5 if the tool is still missing
at its start) is the appendix.

## 9. `#[expect]` outside tests, and `#[ignore]`

### 9a. `#[expect]` (138 outside tests)

Command: every `#[expect(` / `#![expect(` attribute under `engine/` (multi-line attributes
joined), split by workspace and by test (under `tests/`, `examples/`, `benches/`, a `*_tests.rs`
module, or inside a `#[cfg(test)] mod`). Main workspace: 138 outside tests, 156 in tests; the
kernel workspaces: 48 (`ot-whisper-kernels` 34, `ot-nn-kernels` 13, `ot-engine-kernels` 1).
`clippy::allow_attributes` is denied, so there is no `#[allow]` to audit.

| Lint family | Count | Verdict | Owner | verified |
|---|---|---|---|---|
| `clippy::cast_*` only | 87 | keep: each is a float/int or 64-bit-to-float conversion that std offers no `From`/`TryFrom` for (spot-read 5: `ot-engine-audio/src/decoder.rs:118`, `waveform.rs:227`, `ot-engine-gpu/src/topk.rs:145`, `playlist.rs:72`); the reasons name the bound | - | confirmed (87 cast\_\* only; 44+19+17+3+2+1+1 by script) |
| `unsafe_code` | 27 | keep: FFI, mmap, `pre_exec`, landlock, each beside a `SAFETY:` note (`undocumented_unsafe_blocks` is denied). But see the `ot-nn` row below | - | confirmed (27 unsafe\_code expects outside tests; a 28th hit is a comment in ot-engine-audio lib.rs:8) |
| `clippy::panic` | 6 | keep: const evaluation of embedded kernels (`ot-engine-gpu`, `ot-nn`, `ot-whisper` `embedded.rs`); a missing artefact fails the build | - | confirmed (6 clippy::panic) |
| generated code (`ot-engine-proto/src/lib.rs:13`, `:31`) | 2 | keep: prost/tonic output | - | confirmed (ot-engine-proto lib.rs has 2 crate-level expects naming clippy::allow\_attributes) |
| `clippy::too_many_lines`, `clippy::trivially_copy_pass_by_ref`, `clippy::expect_used` | 2 + 1 + 2 | keep: kernel launch sequences; serde's `skip_serializing_if` signature; constant histogram bounds in the bench and a fixed budget in a test fake | - | confirmed (too\_many\_lines 2, trivially\_copy\_pass\_by\_ref 1, expect\_used 2) |
| `clippy::too_many_arguments` | 5 | fix 3: `ot-engine-audio/src/ffmpeg/runner.rs:615` and `ot-engine-core/src/transfer.rs:118`, `:141` take values that travel together (a launch spec; a transfer record) and become one struct. Keep 2 in `ot-whisper/src/kernels/dec/cross.rs` (they mirror kernel signatures) | RS-4 | confirmed (5; runner.rs:615, transfer.rs:118,141, cross.rs x2) |
| `dead_code` | 4 | fix 1: `ot-engine-server/src/http/openai/embeddings.rs:93` declares `user` only to ignore it, and `EmbeddingsBody` has no `deny_unknown_fields`, so serde already ignores the field: delete it. Keep 3 in `ot-engine-server/src/oip/rest.rs` (`deny_unknown_fields` needs the fields declared) | RS-4 | confirmed (4; embeddings.rs:93 has no deny\_unknown\_fields, oip/rest.rs has 3 expects under deny\_unknown\_fields) |
| `unreachable_patterns` | 1 | fix: `ot-engine-asr/src/whisper/native/mod.rs:425`; `PcmSource` is `#[non_exhaustive]` but defined in the same crate, where that has no effect, so the wildcard can never match. Delete the arm: a new variant then fails this match at compile time, which is what the reason wants | RS-4 | confirmed (native/mod.rs:425; PcmSource #[non\_exhaustive] at backend.rs:25 in the same crate) |
| `clippy::should_implement_trait` | 1 | fix: `ot-engine-asr/src/descriptors.rs:206` keeps an inherent `from_str` beside its `FromStr` impl; move the body into the trait impl and delete the inherent one | RS-4 | confirmed (descriptors.rs:206 inherent from\_str with should\_implement\_trait expect) |

| Finding | Evidence | Fix | Owner | verified |
|---|---|---|---|---|
| `ot-nn`'s nine `#[expect(unsafe_code)]` guard nothing | `engine/crates/ot-nn/src/lib.rs` has no `#![deny(unsafe_code)]` (the other crates with unsafe code have one: `ot-whisper`, `ot-encoder`, `ot-engine-gpu`, `ot-engine-audio`); `unsafe_code` is allow-by-default, so `engine/crates/ot-nn/src/kernels/leg/lstm.rs` holds an unsafe block outside every expectation and nothing reports it | Add `unsafe_code = "deny"` to `[workspace.lints.rust]` in `engine/Cargo.toml` (one place for every crate; the crates that forbid it keep `forbid`), then `#[expect(unsafe_code, reason)]` on `ot-nn`'s `mod leg`. Watch `cargo clippy -p ot-nn --all-targets` fail before the expect is added | RS-4 | confirmed (9 expect(unsafe\_code) in ot-nn/src/kernels.rs; no deny(unsafe\_code) in ot-nn lib.rs; mod leg has none; workspace lints lack unsafe\_code) |
| Crate roots without an unsafe policy | `ot-engine-bench`, `ot-spacy-nn` and the generated `ot-ptx-sm75`, `ot-nn-ptx-sm75`, `ot-nn-ptx-sm80`, `ot-whisper-ptx-sm75`, `ot-whisper-ptx-sm80` have no `forbid`/`deny(unsafe_code)`; none has unsafe code | covered by the workspace lint above | RS-4 | confirmed (rg: exactly these 8 crate roots lack forbid/deny(unsafe\_code); only ot-nn has unsafe code) |

Kernel workspaces (48): `clippy::too_many_arguments` 43 (kernel entry points mirror their launch
ABI: keep), `clippy::erasing_op` 4, `identity_op` 4, `eq_op` 2 (index arithmetic of unrolled
loops: keep), `manual_swap` 1, `too_many_lines` 1. No gate runs clippy on these crates (list 10),
so none of the 48 expectations is checked today.

### 9b. `#[ignore]` (68) and their tiers

Command: `rg -n --type rust '^\s*#\[(ignore|cfg_attr\(.*ignore)' engine` (68; every one carries a
reason; none is behind `cfg_attr`), the test name read from the next `fn`. What runs them:
`rg -n -- '--ignored|--include-ignored'` over the repo. Only `scripts/run-diarization-gpu-tests.sh`
runs ignored tests (13: `real_device`, `models_cuda`, `models_cpu`), and no test-matrix leg runs
that script: `scripts/run-dev-tests.sh --with-gpu-diarization` is "strict opt-in, never included
by --full/--fast", and `scripts/run-integration-tests.sh` only prints a note to run it. The other
55 run only when someone types the command in their doc comment.

Proposed tiers for `scripts/guards/tiers.toml` (the coordinator adds them, TST-7):

| Tier | Needs | Tests | Runs today | Should run | verified |
|---|---|---|---|---|---|
| `engine-gpu` | a card (never GPU 0), models, `--features` per test | 21 | 8 (`real_device`, `models_cuda`) through `scripts/run-diarization-gpu-tests.sh` | one GPU leg of the test matrix that runs every test of this tier | confirmed (21 rows tiered engine-gpu; 8 run via run-diarization-gpu-tests.sh) |
| `engine-models` | the provisioned model volume (`OT_ENGINE_TEST_MODELS`, NLTK `punkt_tab`, the spaCy 3.8.0 package of the backend venv) on the CPU | 23 | 5 (`models_cpu`) | a CPU leg of the same runner | confirmed (23 rows engine-models; 5 models\_cpu run by the script) |
| `engine-oracle` | data outside git that no script provisions (speaker bank, Earnings-21 and third-party parity sets, diart goldens, encoder oracle dumps, GLiNER mirror, a long VAD recording) | 21 | none | named "manual oracle runs" in the tier, with the generator script of each set; not a gate leg | confirmed (21 rows engine-oracle; nothing runs them) |
| `engine-manual` | not a test of the code: `ot-engine-diar/tests/bank_format.rs::regenerate_rust_fixture` rewrites a committed fixture; `ot-whisper/tests/cross_bw_gpu.rs::bandwidth` is a measurement; `ot-cpu/tests/packed.rs::on_this_host_...` needs an aarch64 or AVX-512 host | 3 | none | the fixture writer becomes a `cargo xtask` subcommand or a script under `scripts/engine_fixtures/` (RS-5); the measurement moves to `ot-whisper-bench` (RS-4); the packed test runs on the arm64 host in the release round | confirmed (3 rows engine-manual) |

| Finding | Evidence | Fix | Owner | verified |
|---|---|---|---|---|
| 55 ignored engine tests run in no gate, 8 GPU and 5 model tests only through an opt-in | above | one runner for the `engine-gpu` and `engine-models` tiers (extend `scripts/run-diarization-gpu-tests.sh` into an engine ignored-test runner), wired as a test-matrix leg | RS-5 (script), coordinator (matrix leg) | confirmed (68 ignore - 13 run by run-diarization-gpu-tests.sh = 55; no other script, workflow or hook uses --ignored) |
| `tiers.toml` says the wrong thing | `[tier.engine]`: "the ignored GPU ones run only through the script named here" (`scripts/run-diarization-gpu-tests.sh`): most ignored tests are not GPU tests and that script runs 3 of the 35 files with ignored tests; `runs` should name a leg id, CI job or hook id, and the script is none of those | replace with the tiers above | TST-7 / coordinator | confirmed (tiers.toml:86-87 says that; the script runs 3 of 35 files with ignored tests) |

| Tier | Test (`crate/path::fn`) | Reason in the attribute | What runs it today | verified |
|---|---|---|---|---|
| engine-gpu | `ot-encoder/tests/device_wav2vec2.rs::a_batched_ctc_clip_has_the_bytes_of_the_clip_alone` | needs a GPU, --features kernels and OT_ENCODER_W2V_CTC_DIR (wav2vec2_refs.py real-ctc) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-encoder/tests/device_wav2vec2.rs::a_batched_gender_clip_has_the_bytes_of_the_clip_alone` | needs a GPU, --features kernels and OT_ENCODER_W2V_DIR (wav2vec2_refs.py real) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-encoder/tests/device_wav2vec2.rs::device_ctc_model_matches_the_host_reference_and_pytorch` | needs a GPU, --features kernels and OT_ENCODER_W2V_CTC_DIR (wav2vec2_refs.py real-ctc) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-encoder/tests/device_wav2vec2.rs::device_gender_model_matches_the_host_reference_and_pytorch` | needs a GPU, --features kernels and OT_ENCODER_W2V_DIR (wav2vec2_refs.py real) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-asr/tests/native_alignatt_gpu.rs::alignatt_updates_emit_the_references_tokens_chunk_by_chunk` | needs a real GPU, the turbo export, the recording and the golden | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-asr/tests/native_concurrency_gpu.rs::a_job_decodes_bit_identically_alone_and_beside_other_jobs` | needs a real GPU, the turbo export and its tokenizer | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-asr/tests/native_registry_gpu.rs::fifty_lazy_load_evict_cycles_return_to_the_floor_with_identical_output` | needs a real GPU, the turbo export and its tokenizer | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-diar/tests/models_cuda.rs::a_short_file_embeds_like_the_same_voice_in_a_long_one_cuda` | needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card | run-diarization-gpu-tests.sh step models_cuda | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-diar/tests/models_cuda.rs::diarize_fixture_cuda` | needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card | run-diarization-gpu-tests.sh step models_cuda | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-diar/tests/models_cuda.rs::embed_equals_inline_centroid_direction_cuda` | needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card | run-diarization-gpu-tests.sh step models_cuda | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-diar/tests/models_cuda.rs::the_identity_names_the_voiceprint_recipe_cuda` | needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card | run-diarization-gpu-tests.sh step models_cuda | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-diar/tests/models_cuda.rs::the_smoke_run_passes_on_the_loaded_models_cuda` | needs OT_ENGINE_TEST_MODELS (speakrs model files) and a CUDA card | run-diarization-gpu-tests.sh step models_cuda | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-gpu/tests/real_device.rs::identity_ledger_and_sampler_on_the_card` | needs a real GPU (OT_ENGINE_TEST_GPU_ORDINAL) | run-diarization-gpu-tests.sh step real_device | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-gpu/tests/real_device.rs::pinned_round_trip_on_the_card` | needs a real GPU (OT_ENGINE_TEST_GPU_ORDINAL) | run-diarization-gpu-tests.sh step real_device | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-gpu/tests/real_device.rs::selection_proves_the_card_by_identity` | needs a real GPU (OT_ENGINE_TEST_GPU_ORDINAL) | run-diarization-gpu-tests.sh step real_device | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-server/tests/live_streaming_gpu.rs::the_live_path_finalises_nemos_streaming_words_at_fp32` | needs a CUDA card, the converted Nemotron set and stream_ref.py references | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-server/tests/live_streaming_gpu.rs::the_multilingual_live_path_finalises_nemos_streaming_words_at_fp32` | needs a CUDA card, the converted Nemotron 3.5 set and stream_ref.py references | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-text/tests/gliner_parity/gpu.rs::a_whitespace_free_chunk_past_512_tokens_runs_as_gliner_runs_it` | needs GPU 1, the nn kernels, the GLiNER-PII snapshot and the oracle outside git | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-text/tests/gliner_parity/gpu.rs::gliner_calls_and_the_analyzer_match_python_on_the_gpu` | needs GPU 1, the nn kernels, the GLiNER-PII snapshot and the oracle outside git | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-engine-vad/src/silero/probe.rs::p1_the_fp16_output_of_the_unchanged_kernel_against_the_cpu_port` | GPU wave: needs a card (never GPU 0), the weights and OT_VAD_PROBE_WAVS | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-gpu | `ot-whisper/tests/staging_gpu.rs::a_staging_buffer_dropped_with_a_copy_queued_waits_for_it` | needs a CUDA card: pending GPU smoke (run under compute-sanitizer) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-manual | `ot-cpu/tests/packed.rs::on_this_host_a_packed_product_equals_the_unpacked_one_bit_for_bit` | run on an aarch64 or AVX-512 host: identity of that host's kernel with matrixmultiply | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-manual | `ot-engine-diar/tests/bank_format.rs::regenerate_rust_fixture` | rewrites a committed fixture | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-manual | `ot-whisper/tests/cross_bw_gpu.rs::bandwidth` | a measurement: run with --include-ignored in a GPU window | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-assemble/tests/goldens.rs::assemble_equals_python_end_to_end` | needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-assemble/tests/goldens.rs::sentence_split_points_equal_nltk` | needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-assemble/tests/goldens.rs::split_and_clean_equal_python` | needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-assemble/tests/splitting.rs::splitting_keeps_every_word_in_order` | needs the NLTK punkt_tab English model: OT_PUNKT_PARAMS_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-diar/tests/models_cpu.rs::a_short_file_embeds_like_the_same_voice_in_a_long_one` | needs OT_ENGINE_TEST_MODELS (speakrs model files) | run-diarization-gpu-tests.sh step models_cpu | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-diar/tests/models_cpu.rs::diarize_fixture_cpu` | needs OT_ENGINE_TEST_MODELS (speakrs model files) | run-diarization-gpu-tests.sh step models_cpu | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-diar/tests/models_cpu.rs::embed_equals_inline_centroid_direction` | needs OT_ENGINE_TEST_MODELS (speakrs model files) | run-diarization-gpu-tests.sh step models_cpu | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-diar/tests/models_cpu.rs::the_identity_names_the_voiceprint_recipe` | needs OT_ENGINE_TEST_MODELS (speakrs model files) | run-diarization-gpu-tests.sh step models_cpu | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-diar/tests/models_cpu.rs::the_smoke_run_passes_on_the_loaded_models` | needs OT_ENGINE_TEST_MODELS (speakrs model files) | run-diarization-gpu-tests.sh step models_cpu | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-text/tests/lexical_goldens.rs::every_stopword_list_is_nltks_in_nltks_order` | needs NLTK's punkt_tab for the engine's Lexical backend: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-text/tests/lexical_goldens.rs::every_word_stems_as_nltks_snowball_does` | needs NLTK's punkt_tab for the engine's Lexical backend: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-text/tests/lexical_goldens.rs::word_tokenize_splits_sentences_first_as_nltk_does` | needs NLTK's punkt_tab: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-text/tests/native.rs::detect_pii_and_ner_equal_the_presidio_port_called_directly` | needs en_core_web_sm 3.8.0: OT_SPACY_PACKAGE=<the [sets.spacy] wheel> | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-text/tests/sentences_goldens.rs::every_case_splits_where_nltk_does` | needs NLTK's punkt_tab: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-text/tests/sentences_goldens.rs::texts_are_split_independently_and_in_order` | needs NLTK's punkt_tab: OT_PUNKT_TAB_DIR, NLTK_DATA or ~/nltk_data | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-vad/src/silero/host_parity.rs::the_gpu_paths_arithmetic_meets_faster_whisper_and_the_fp16_hidden_does_not` | needs silero_vad_v6.onnx in OT_ENGINE_TEST_MODELS (CPU only) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-engine-vad/tests/silero.rs::silero_matches_faster_whisper` | needs silero_vad_v6.onnx in OT_ENGINE_TEST_MODELS (CPU only) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-pii/tests/end_to_end.rs::in_house_sets_match_presidio_with_ot_spacy` | needs the installed en_core_web_sm 3.8.0; run with --ignored | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-spacy-nn/tests/nn/end_to_end.rs::annotations_and_moves_match_spacy` | needs OT_SPACY_PACKAGE_DIR (the model weights are not committed) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-spacy-nn/tests/nn/layers.rs::every_layer_matches_thinc` | needs OT_SPACY_PACKAGE_DIR (the model weights are not committed) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-spacy-nn/tests/nn/params.rs::every_parameter_matches_the_oracle_hash` | needs OT_SPACY_PACKAGE_DIR (the model weights are not committed) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-spacy/tests/parity.rs::the_full_package_reads_every_file` | needs the installed en_core_web_sm 3.8.0 (OT_SPACY_PACKAGE, default: the backend venv) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-models | `ot-spacy/tests/pipeline.rs::the_pipeline_matches_spacy_on_the_in_house_goldens` | needs the installed en_core_web_sm 3.8.0 (OT_SPACY_PACKAGE, default: the backend venv) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-cluster/tests/cluster/bank_parity.rs::labels_and_heights_equal_scipy_on_the_b3_sets` | leg C-2: reads the speaker bank by path | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-cluster/tests/cluster/bank_parity.rs::the_oracle_files_cover_a_real_clustering` | leg C-2: reads the speaker bank by path | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-diart/tests/parity.rs::aggregation_and_binarise_match_diart` | needs the diart goldens from scripts/live_goldens/gen_diart.py | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-diart/tests/parity.rs::clustering_matches_diart` | needs the diart goldens from scripts/live_goldens/gen_diart.py | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-encoder/tests/reference_real.rs::all_minilm_matches_sentence_transformers_encode` | needs OT_ENCODER_REAL_DIR and the model caches (scripts/encoder_oracle/real_refs.py) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-encoder/tests/reference_real.rs::ms_marco_cross_encoder_matches_predict` | needs OT_ENCODER_REAL_DIR and the model caches (scripts/encoder_oracle/real_refs.py) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-encoder/tests/reference_real.rs::toxic_bert_matches_the_text_classification_pipeline` | needs OT_ENCODER_REAL_DIR and the model caches (scripts/encoder_oracle/real_refs.py) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-encoder/tests/reference_wav2vec2.rs::ctc_model_matches_transformers` | needs OT_ENCODER_W2V_CTC_DIR and the align-en set (scripts/encoder_oracle/wav2vec2_refs.py real-ctc) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-encoder/tests/reference_wav2vec2.rs::gender_model_matches_the_speaker_attribute_service` | needs OT_ENCODER_W2V_DIR and the gender model cache (scripts/encoder_oracle/wav2vec2_refs.py real) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-encoder/tests/span_real.rs::the_host_reference_tracks_gliner_and_fp16_input_weights_stay_inside_the_bound` | needs the GLiNER-PII mirror and the gliner_refs.py oracle outside git | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-engine-text/tests/gliner_parity.rs::the_text_side_feeds_the_model_what_gliner_feeds_it` | needs the GLiNER-PII snapshot, its mirror and the gliner_refs.py oracle outside git | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-engine-vad/src/silero/host_parity.rs::on_a_long_recording_the_fp32_head_meets_the_bar_and_the_fp16_hidden_misses_it` | needs silero_vad_v6.onnx in OT_ENGINE_TEST_MODELS and OT_VAD_LONG_WAV (CPU only) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-pii/tests/end_to_end.rs::third_party_sets_match_presidio_with_ot_spacy` | needs en_core_web_sm 3.8.0 and the third-party parity sets outside git | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-pii/tests/golden_patterns.rs::third_party_sets_match_presidio` | needs the third-party parity sets outside git; run with --ignored | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-spacy-nn/tests/nn/end_to_end.rs::annotations_and_moves_match_spacy_on_earnings21` | needs OT_SPACY_PACKAGE_DIR and the Earnings-21 goldens outside git | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-spacy-nn/tests/nn/layers.rs::every_layer_matches_thinc_on_earnings21` | needs OT_SPACY_PACKAGE_DIR and the Earnings-21 goldens outside git | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-spacy-nn/tests/nn/replay.rs::ner_replay_matches_spacy_on_earnings21` | reads the Earnings-21 goldens outside git (OT_SPACY_E21_GOLDENS) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-spacy-nn/tests/nn/replay.rs::parser_replay_matches_spacy_on_earnings21` | reads the Earnings-21 goldens outside git (OT_SPACY_E21_GOLDENS) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-spacy/tests/parity.rs::earnings21_and_baseline3_tokens_match_python` | opt-in: oracle dumps outside git (OT_SPACY_PARITY_DIR, default .claude/work/model-parity/spacy) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-spacy/tests/parity.rs::tok_e21_windows_match_python_spacy` | opt-in: Earnings-21 windows outside git (OT_SPACY_TOK_E21_DIR, default benchmark/model_parity/spacy) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |
| engine-oracle | `ot-spacy/tests/pipeline.rs::the_pipeline_matches_spacy_on_earnings21_baseline3_and_tok_adv` | needs OT_SPACY_PACKAGE and the pipeline dumps outside git (OT_SPACY_PARITY_DIR) | none (doc-comment command only) | confirmed (test fn found with #[ignore] and the stated reason; runner column checked against rg of --ignored/--include-ignored) |

## 10. Kernel and fuzz workspaces

`engine/Cargo.toml` excludes `kernels` and `fuzz`; `engine/kernels/ot-engine-kernels`,
`ot-nn-kernels`, `ot-whisper-kernels` and `engine/fuzz` each declare their own `[workspace]`
(cudakit-build and cargo-fuzz require it), on their own toolchains (kernels: 1.99.1 from
`engine/kernels/rust-toolchain.toml`; fuzz: nightly).

| Gate | Kernel crates | Fuzz | Evidence | verified |
|---|---|---|---|---|
| Workspace lints | none (no `[lints]` table) | none | the manifests | confirmed (no [lints] in the 3 kernel and the fuzz manifests) |
| `engine-shear` | yes | yes | `SHEAR_WORKSPACES` in `scripts/engine-cargo-hook.sh` | confirmed (SHEAR\_WORKSPACES lists kernels x3 and fuzz) |
| `engine-deny` | no | no | `run_deny` runs `cargo deny check` in `engine/` only | confirmed (run\_deny is cargo deny check from engine/) |
| advisories | yes | yes | `scripts/dependency-audit.py:67` (`cargo deny check advisories` per workspace) | confirmed (dependency-audit.py CARGO\_DIRS at :65 includes fuzz and 3 kernels; check at :295) |
| licences, bans, sources | no | no | only `engine/deny.toml` exists; the kernel crates take `cuda-device` from a git rev of `NVIDIA/cuda-rust`, whose licence and source no gate checks | confirmed (only engine/deny.toml exists; kernels take cuda-device from a git rev) |
| fmt | no | no | `cargo fmt --all` formats workspace members only | confirmed (cargo fmt --all in engine/ only) |
| clippy | no | no | `run_clippy` is the engine workspace only; `cargo xtask kernels check` reads files and runs no lint | confirmed (run\_clippy covers the engine workspace and its feature legs only) |
| build | kernels: only in the kernel-builder image (`scripts/kernel-builder.sh`) | **never** | no workflow or script builds `engine/fuzz`; `engine/fuzz/Cargo.toml` says "run in CI", which is false | confirmed (no workflow or script builds engine/fuzz; Cargo.toml line 2 says run in CI) |

Which workspace lints they can inherit: they cannot use `[lints] workspace = true` (another
workspace); each manifest carries a `[lints]` table. Applicable to both: from
`[workspace.lints.rust]` `unsafe_op_in_unsafe_fn`, `unused_qualifications`, `unused_lifetimes`,
`redundant_lifetimes`, `single_use_lifetimes`, `unused_import_braces`, `unit_bindings`; from
clippy `undocumented_unsafe_blocks`, `allow_attributes`, `allow_attributes_without_reason`,
`dbg_macro`, `todo`, `unimplemented`, `derive_partial_eq_without_eq`, `unwrap_used`,
`expect_used`, `panic`. Not applicable: `unreachable_pub` (kernel entry points are `pub` for the
launch ABI), `missing_docs` (fuzz targets), the rustdoc table (no docs built).

| Finding | Fix | Owner | verified |
|---|---|---|---|
| Kernel and fuzz code is never formatted, linted or (fuzz) built, so its 48 `#[expect]` and its lints are unchecked | add `[lints]` to the four manifests; extend `fmt` and `clippy` of `scripts/engine-cargo-hook.sh` over `SHEAR_WORKSPACES` (as `shear` already loops), with the kernels' toolchain; build the fuzz targets in `.github/workflows/engine.yml` (`cargo +nightly fuzz build`) or delete the "run in CI" claim | RS-5 | confirmed (follows from rows 500-507) |
| `deny` checks licences, bans and sources only in `engine/` | loop `run_deny` over the same workspaces, with a `deny.toml` per workspace or `--config engine/deny.toml` | RS-5 | confirmed (run\_deny runs in engine/ only) |

## Pending wave run

None of these was run (no compile allowed in this lane):

- XL-G5's real-tree run: `rust-analyzer scip engine --config-path <cfg> --output .claude/tmp/unused-pub/index.scip` after `rustup component add rust-analyzer --toolchain 1.97.1`.
- The kernel crates under clippy: `cd engine/kernels/ot-whisper-kernels && cargo +1.99.1 clippy --locked -- -D warnings` (and the two others); proves whether the 48 expectations are fulfilled.
- The fuzz build: `cd engine/fuzz && cargo +nightly fuzz build`.
- The 68 ignored tests by tier, with the commands in their doc comments (GPU 1 or 2, never GPU 0).

## Appendix: public items used only inside their own library (I) or named nowhere (N)

Columns: key, class, kind, `file:line` (paths from the repo root). Text-scan lower bound,
taken on `317e394d8`.

```text
ot-cluster::cluster::Diagnostics  I  struct  engine/crates/ot-cluster/src/cluster.rs:44
ot-cluster::components::PairSink  I  trait  engine/crates/ot-cluster/src/components.rs:13
ot-cluster::components::PairSource  I  trait  engine/crates/ot-cluster/src/components.rs:56
ot-cluster::components::PairStats  I  struct  engine/crates/ot-cluster/src/components.rs:50
ot-cluster::condensed::condensed_index  I  fn  engine/crates/ot-cluster/src/condensed.rs:17
ot-cluster::condensed::condensed_len  I  fn  engine/crates/ot-cluster/src/condensed.rs:11
ot-cluster::condensed::distance_f32  I  fn  engine/crates/ot-cluster/src/condensed.rs:24
ot-cluster::geometry::of_members  I  fn  engine/crates/ot-cluster/src/geometry.rs:36
ot-cluster::geometry::singleton  I  fn  engine/crates/ot-cluster/src/geometry.rs:23
ot-cluster::gram::BAND_F32  I  const  engine/crates/ot-cluster/src/gram.rs:23
ot-cluster::gram::DEFAULT_BLOCK  I  const  engine/crates/ot-cluster/src/gram.rs:26
ot-cluster::normalise::Normalised::exact_dot  I  fn  engine/crates/ot-cluster/src/normalise.rs:111
ot-cluster::normalise::Normalised::request_row  I  fn  engine/crates/ot-cluster/src/normalise.rs:91
ot-cluster::normalise::Normalised::unit_f64  I  fn  engine/crates/ot-cluster/src/normalise.rs:102
ot-diart::aggregate::Aggregated  I  struct  engine/crates/ot-diart/src/aggregate.rs:17
ot-diart::cluster::LocalMap  I  struct  engine/crates/ot-diart/src/cluster.rs:96
ot-encoder::arena::BUDGET_BYTES  I  const  engine/crates/ot-encoder/src/arena.rs:23
ot-encoder::arena::DeviceArena  I  struct  engine/crates/ot-encoder/src/arena.rs:27
ot-encoder::audio::AudioDims::feature_width  N  fn  engine/crates/ot-encoder/src/audio.rs:67
ot-encoder::audio::ConvLayer  I  struct  engine/crates/ot-encoder/src/audio.rs:26
ot-encoder::audio::NORMALIZE_EPS  I  const  engine/crates/ot-encoder/src/audio.rs:62
ot-encoder::config::Dims::max_tokens  I  fn  engine/crates/ot-encoder/src/config.rs:112
ot-encoder::config::Family::from_model_type  I  fn  engine/crates/ot-encoder/src/config.rs:40
ot-encoder::config::Family::has_position_table  I  fn  engine/crates/ot-encoder/src/config.rs:61
ot-encoder::config::Family::is_audio  I  fn  engine/crates/ot-encoder/src/config.rs:73
ot-encoder::config::Relative::rel_rows  I  fn  engine/crates/ot-encoder/src/config.rs:210
ot-encoder::config::position_ids  I  fn  engine/crates/ot-encoder/src/config.rs:255
ot-encoder::device::backend::CudaEncoder::weight_bytes  N  fn  engine/crates/ot-encoder/src/device/backend.rs:113
ot-encoder::device::span::LEASED_LABELS  I  const  engine/crates/ot-encoder/src/device/span/mod.rs:62
ot-encoder::device::span::SPAN_CHUNK  I  const  engine/crates/ot-encoder/src/device/span/mod.rs:54
ot-encoder::emulate::Emulator  I  struct  engine/crates/ot-encoder/src/emulate.rs:61
ot-encoder::export::wav2vec2::fold_weight_norm  I  fn  engine/crates/ot-encoder/src/export/wav2vec2.rs:377
ot-encoder::families::bert::HEAD_DIMS  I  const  engine/crates/ot-encoder/src/families/bert.rs:21
ot-encoder::families::deberta::SCRATCH_BYTES  I  const  engine/crates/ot-encoder/src/families/deberta.rs:34
ot-encoder::families::deberta::chunk_items  I  fn  engine/crates/ot-encoder/src/families/deberta.rs:39
ot-encoder::families::wav2vec2::pad_taps  I  fn  engine/crates/ot-encoder/src/families/wav2vec2.rs:67
ot-encoder::families::wav2vec2::pass_scratch  I  fn  engine/crates/ot-encoder/src/families/wav2vec2.rs:114
ot-encoder::families::wav2vec2::plan::BUCKET_SECONDS  I  const  engine/crates/ot-encoder/src/families/wav2vec2/plan.rs:22
ot-encoder::families::wav2vec2::plan::PASS_SAMPLES  I  const  engine/crates/ot-encoder/src/families/wav2vec2/plan.rs:29
ot-encoder::families::wav2vec2::plan::max_class  I  fn  engine/crates/ot-encoder/src/families/wav2vec2/plan.rs:58
ot-encoder::families::wav2vec2::plan::product_rows  I  fn  engine/crates/ot-encoder/src/families/wav2vec2/plan.rs:117
ot-encoder::families::wav2vec2::plan::wave_len  I  fn  engine/crates/ot-encoder/src/families/wav2vec2/plan.rs:156
ot-encoder::graph::GraphSlots  I  struct  engine/crates/ot-encoder/src/graph.rs:123
ot-encoder::graph::MAX_PASS_TOKENS  I  const  engine/crates/ot-encoder/src/graph.rs:28
ot-encoder::graph::max_class  I  fn  engine/crates/ot-encoder/src/graph.rs:55
ot-encoder::head::DenseActivation  I  enum  engine/crates/ot-encoder/src/head.rs:55
ot-encoder::head::DenseLayer  I  struct  engine/crates/ot-encoder/src/head.rs:64
ot-encoder::head::Head::is_audio  I  fn  engine/crates/ot-encoder/src/head.rs:150
ot-encoder::head::PoolerActivation  I  enum  engine/crates/ot-encoder/src/head.rs:33
ot-encoder::head::Pooling  I  enum  engine/crates/ot-encoder/src/head.rs:43
ot-encoder::heads::classify::first_tokens  I  fn  engine/crates/ot-encoder/src/heads/classify.rs:14
ot-encoder::heads::device::DenseWeights  I  type  engine/crates/ot-encoder/src/heads/device.rs:202
ot-encoder::heads::device::TailWeights  I  type  engine/crates/ot-encoder/src/heads/device.rs:199
ot-encoder::heads::device::tail_weights  I  fn  engine/crates/ot-encoder/src/heads/device.rs:300
ot-encoder::layout::CONV_NORM_B  I  const  engine/crates/ot-encoder/src/layout.rs:243
ot-encoder::layout::CONV_NORM_W  I  const  engine/crates/ot-encoder/src/layout.rs:241
ot-encoder::layout::EMB_LN_B  I  const  engine/crates/ot-encoder/src/layout.rs:60
ot-encoder::layout::EMB_LN_W  I  const  engine/crates/ot-encoder/src/layout.rs:58
ot-encoder::layout::EMB_POS  I  const  engine/crates/ot-encoder/src/layout.rs:54
ot-encoder::layout::EMB_TYPE  I  const  engine/crates/ot-encoder/src/layout.rs:56
ot-encoder::layout::EMB_WORD  I  const  engine/crates/ot-encoder/src/layout.rs:52
ot-encoder::layout::HEAD_CLS_B  I  const  engine/crates/ot-encoder/src/layout.rs:69
ot-encoder::layout::HEAD_CLS_W  I  const  engine/crates/ot-encoder/src/layout.rs:67
ot-encoder::layout::HEAD_POOL_B  I  const  engine/crates/ot-encoder/src/layout.rs:65
ot-encoder::layout::HEAD_POOL_W  I  const  engine/crates/ot-encoder/src/layout.rs:63
ot-encoder::layout::LSTM_PARTS  I  const  engine/crates/ot-encoder/src/layout.rs:92
ot-encoder::layout::POS_CONV_B  I  const  engine/crates/ot-encoder/src/layout.rs:255
ot-encoder::layout::POS_K  I  const  engine/crates/ot-encoder/src/layout.rs:48
ot-encoder::layout::POS_Q  I  const  engine/crates/ot-encoder/src/layout.rs:46
ot-encoder::layout::PROJECTIONS  I  const  engine/crates/ot-encoder/src/layout.rs:102
ot-encoder::layout::PROJ_B  I  const  engine/crates/ot-encoder/src/layout.rs:251
ot-encoder::layout::PROJ_LN_B  I  const  engine/crates/ot-encoder/src/layout.rs:247
ot-encoder::layout::PROJ_LN_W  I  const  engine/crates/ot-encoder/src/layout.rs:245
ot-encoder::layout::PROJ_W  I  const  engine/crates/ot-encoder/src/layout.rs:249
ot-encoder::layout::REL_BIAS  I  const  engine/crates/ot-encoder/src/layout.rs:73
ot-encoder::layout::REL_EMB  I  const  engine/crates/ot-encoder/src/layout.rs:75
ot-encoder::layout::REL_LN_B  I  const  engine/crates/ot-encoder/src/layout.rs:79
ot-encoder::layout::REL_LN_W  I  const  engine/crates/ot-encoder/src/layout.rs:77
ot-encoder::layout::dense_b  I  fn  engine/crates/ot-encoder/src/layout.rs:156
ot-encoder::layout::dense_w  I  fn  engine/crates/ot-encoder/src/layout.rs:150
ot-encoder::layout::derived_shapes  N  fn  engine/crates/ot-encoder/src/layout.rs:329
ot-encoder::layout::manifest_shapes  I  fn  engine/crates/ot-encoder/src/layout.rs:313
ot-encoder::layout::span_shapes  I  fn  engine/crates/ot-encoder/src/layout.rs:120
ot-encoder::layout::wav2vec2_shapes  I  fn  engine/crates/ot-encoder/src/layout.rs:264
ot-encoder::program::Buf::HALF  I  const  engine/crates/ot-encoder/src/program.rs:61
ot-encoder::program::Buf::is_f32  I  fn  engine/crates/ot-encoder/src/program.rs:67
ot-encoder::program::HostTail  I  struct  engine/crates/ot-encoder/src/program.rs:272
ot-encoder::program::PassInputs  I  struct  engine/crates/ot-encoder/src/program.rs:499
ot-encoder::program::Program  I  struct  engine/crates/ot-encoder/src/program.rs:314
ot-encoder::program::Program::needs_at  I  fn  engine/crates/ot-encoder/src/program.rs:406
ot-encoder::program::Readback  I  enum  engine/crates/ot-encoder/src/program.rs:283
ot-encoder::reference::bert::HostEncoder::with_math  I  fn  engine/crates/ot-encoder/src/reference/bert.rs:139
ot-encoder::reference::gliner::HostSpan::with_math  I  fn  engine/crates/ot-encoder/src/reference/gliner.rs:93
ot-encoder::reference::ops::add_layer_norm  I  fn  engine/crates/ot-encoder/src/reference/ops.rs:17
ot-encoder::reference::relative::HostRelative  I  enum  engine/crates/ot-encoder/src/reference/relative.rs:98
ot-encoder::reference::relative::Projections  I  type  engine/crates/ot-encoder/src/reference/relative.rs:43
ot-encoder::reference::relative::projections  I  fn  engine/crates/ot-encoder/src/reference/relative.rs:50
ot-encoder::reference::wav2vec2::GROUP_NORM_EPS  I  const  engine/crates/ot-encoder/src/reference/wav2vec2.rs:46
ot-encoder::reference::wav2vec2::HostWav2vec2::with_math  I  fn  engine/crates/ot-encoder/src/reference/wav2vec2.rs:92
ot-encoder::span::SpanBatch::label_tokens  I  fn  engine/crates/ot-encoder/src/span.rs:124
ot-encoder::weights::table_digest  I  fn  engine/crates/ot-encoder/src/weights.rs:117
ot-engine-align::aligner::MAX_CHUNK_SECONDS  I  const  engine/crates/ot-engine-align/src/aligner.rs:16
ot-engine-align::ctc::CtcError  I  enum  engine/crates/ot-engine-align/src/ctc.rs:20
ot-engine-align::ctc::Emissions::with_wildcard  I  fn  engine/crates/ot-engine-align/src/ctc.rs:105
ot-engine-align::ctc::TokenSpan  I  struct  engine/crates/ot-engine-align/src/ctc.rs:260
ot-engine-align::text::Targets  I  struct  engine/crates/ot-engine-align/src/text.rs:82
ot-engine-align::text::Targets::has_wildcard  I  fn  engine/crates/ot-engine-align/src/text.rs:92
ot-engine-align::text::Vocabulary  I  struct  engine/crates/ot-engine-align/src/text.rs:21
ot-engine-align::text::Vocabulary::wildcard  I  fn  engine/crates/ot-engine-align/src/text.rs:70
ot-engine-asr::backend::OpenJob  I  trait  engine/crates/ot-engine-asr/src/backend.rs:257
ot-engine-asr::backend::SinkClosed  I  struct  engine/crates/ot-engine-asr/src/backend.rs:51
ot-engine-asr::parakeet::backend::ParakeetBackend::hard_seams  I  fn  engine/crates/ot-engine-asr/src/parakeet/backend.rs:234
ot-engine-asr::parakeet::exec::Dispatched  I  struct  engine/crates/ot-engine-asr/src/parakeet/exec.rs:250
ot-engine-asr::parakeet::exec::LaunchCap  I  struct  engine/crates/ot-engine-asr/src/parakeet/exec.rs:227
ot-engine-asr::parakeet::exec::LoadedParakeet  I  struct  engine/crates/ot-engine-asr/src/parakeet/exec.rs:68
ot-engine-asr::parakeet::exec::MEL_BINS  I  const  engine/crates/ot-engine-asr/src/parakeet/exec.rs:53
ot-engine-asr::parakeet::exec::SliceMeter  I  struct  engine/crates/ot-engine-asr/src/parakeet/exec.rs:273
ot-engine-asr::parakeet::exec::Slots::on_free  I  fn  engine/crates/ot-engine-asr/src/parakeet/exec.rs:131
ot-engine-asr::parakeet::exec::TOKEN_RECORD_BYTES  I  const  engine/crates/ot-engine-asr/src/parakeet/exec.rs:59
ot-engine-asr::parakeet::exec::feature_bytes  I  fn  engine/crates/ot-engine-asr/src/parakeet/exec.rs:447
ot-engine-asr::parakeet::exec::wait_loop  I  fn  engine/crates/ot-engine-asr/src/parakeet/exec.rs:452
ot-engine-asr::parakeet::rotation::Feed::pump  I  fn  engine/crates/ot-engine-asr/src/parakeet/rotation.rs:205
ot-engine-asr::parakeet::rotation::SliceJob  I  struct  engine/crates/ot-engine-asr/src/parakeet/rotation.rs:38
ot-engine-asr::parakeet::rotation::SliceJob::outstanding  I  fn  engine/crates/ot-engine-asr/src/parakeet/rotation.rs:94
ot-engine-asr::parakeet::slices::SlicePlanner  I  struct  engine/crates/ot-engine-asr/src/parakeet/slices.rs:177
ot-engine-asr::parakeet::slices::SlicePlanner::hard_seams  I  fn  engine/crates/ot-engine-asr/src/parakeet/slices.rs:202
ot-engine-asr::parakeet::slices::SliceRules::for_request  I  fn  engine/crates/ot-engine-asr/src/parakeet/slices.rs:64
ot-engine-asr::parakeet::slices::SliceRules::max_slice_bytes  I  fn  engine/crates/ot-engine-asr/src/parakeet/slices.rs:93
ot-engine-asr::parakeet::words::SegmentRules  I  struct  engine/crates/ot-engine-asr/src/parakeet/words.rs:34
ot-engine-asr::parakeet::words::mean_confidence  I  fn  engine/crates/ot-engine-asr/src/parakeet/words.rs:189
ot-engine-asr::parakeet::words::segments_from_words  I  fn  engine/crates/ot-engine-asr/src/parakeet/words.rs:154
ot-engine-asr::validate::END_SLACK_S  I  const  engine/crates/ot-engine-asr/src/validate.rs:8
ot-engine-asr::whisper::native::alignatt::AlignAttJob  I  struct  engine/crates/ot-engine-asr/src/whisper/native/alignatt.rs:47
ot-engine-asr::whisper::native::devpcm::JobPages  I  struct  engine/crates/ot-engine-asr/src/whisper/native/devpcm.rs:50
ot-engine-asr::whisper::native::devpcm::Unplaced  I  enum  engine/crates/ot-engine-asr/src/whisper/native/devpcm.rs:69
ot-engine-asr::whisper::native::devpcm::pages_of  I  fn  engine/crates/ot-engine-asr/src/whisper/native/devpcm.rs:28
ot-engine-asr::whisper::native::engine::Covered  I  struct  engine/crates/ot-engine-asr/src/whisper/native/engine.rs:174
ot-engine-asr::whisper::native::engine::Unbudgeted  I  struct  engine/crates/ot-engine-asr/src/whisper/native/engine.rs:212
ot-engine-asr::whisper::native::exec::Featurize  I  trait  engine/crates/ot-engine-asr/src/whisper/native/exec.rs:171
ot-engine-asr::whisper::native::exec::JobPlan  I  struct  engine/crates/ot-engine-asr/src/whisper/native/exec.rs:55
ot-engine-asr::whisper::native::exec::Lanes  I  type  engine/crates/ot-engine-asr/src/whisper/native/exec.rs:212
ot-engine-asr::whisper::native::exec::WindowAudio  I  enum  engine/crates/ot-engine-asr/src/whisper/native/exec.rs:146
ot-engine-asr::whisper::native::exec::detection_features  I  fn  engine/crates/ot-engine-asr/src/whisper/native/exec.rs:524
ot-engine-asr::whisper::native::exec::read_spans  I  fn  engine/crates/ot-engine-asr/src/whisper/native/exec.rs:158
ot-engine-asr::whisper::native::feed::Feed::pump  I  fn  engine/crates/ot-engine-asr/src/whisper/native/feed.rs:80
ot-engine-asr::whisper::native::filters::WindowFacts  I  struct  engine/crates/ot-engine-asr/src/whisper/native/filters.rs:24
ot-engine-asr::whisper::native::filters::drops_hallucination  I  fn  engine/crates/ot-engine-asr/src/whisper/native/filters.rs:41
ot-engine-asr::whisper::native::filters::normalise_segments  I  fn  engine/crates/ot-engine-asr/src/whisper/native/filters.rs:93
ot-engine-asr::whisper::native::filters::normalise_text  I  fn  engine/crates/ot-engine-asr/src/whisper/native/filters.rs:85
ot-engine-asr::whisper::native::layout::Layout::last_index  I  fn  engine/crates/ot-engine-asr/src/whisper/native/layout.rs:82
ot-engine-asr::whisper::native::segments::FileTimeline::is_placed  I  fn  engine/crates/ot-engine-asr/src/whisper/native/segments.rs:125
ot-engine-asr::whisper::native::segments::FileTimeline::unplaced  I  fn  engine/crates/ot-engine-asr/src/whisper/native/segments.rs:106
ot-engine-asr::whisper::native::segments::TimedWindow  I  struct  engine/crates/ot-engine-asr/src/whisper/native/segments.rs:58
ot-engine-asr::whisper::native::text::WhisperText::language_token  I  fn  engine/crates/ot-engine-asr/src/whisper/native/text.rs:111
ot-engine-asr::whisper::plan::CHUNK_LENGTH_S  I  const  engine/crates/ot-engine-asr/src/whisper/plan.rs:29
ot-engine-asr::whisper::plan::speech_place  I  fn  engine/crates/ot-engine-asr/src/whisper/plan.rs:314
ot-engine-asr::whisper::post::LOW_CONFIDENCE  I  const  engine/crates/ot-engine-asr/src/whisper/post.rs:32
ot-engine-asr::whisper::post::MAX_WORD_DURATION_S  I  const  engine/crates/ot-engine-asr/src/whisper/post.rs:29
ot-engine-asr::whisper::post::collect_segments  I  fn  engine/crates/ot-engine-asr/src/whisper/post.rs:39
ot-engine-asr::whisper::post::interpolate_low_confidence_words  I  fn  engine/crates/ot-engine-asr/src/whisper/post.rs:112
ot-engine-asr::whisper::post::validate_word_timestamps  I  fn  engine/crates/ot-engine-asr/src/whisper/post.rs:91
ot-engine-asr::whisper::split::WordSplit  I  type  engine/crates/ot-engine-asr/src/whisper/split.rs:29
ot-engine-asr::whisper::words::jump_times  I  fn  engine/crates/ot-engine-asr/src/whisper/words.rs:103
ot-engine-assemble::assemble::SOLO_SPEAKER  I  const  engine/crates/ot-engine-assemble/src/assemble.rs:14
ot-engine-assemble::error::AssembleError  I  enum  engine/crates/ot-engine-assemble/src/error.rs:5
ot-engine-assemble::punkt::params::PunktParams  I  struct  engine/crates/ot-engine-assemble/src/punkt/params.rs:31
ot-engine-assemble::recheck::DEFAULT_COSINE_MARGIN  I  const  engine/crates/ot-engine-assemble/src/recheck.rs:23
ot-engine-assemble::recheck::DEFAULT_MAX_WORD_DUR_S  I  const  engine/crates/ot-engine-assemble/src/recheck.rs:26
ot-engine-assemble::recheck::DISPUTED_MARGIN_S  I  const  engine/crates/ot-engine-assemble/src/recheck.rs:17
ot-engine-assemble::recheck::WINDOW_PAD_S  I  const  engine/crates/ot-engine-assemble/src/recheck.rs:20
ot-engine-assemble::resegment::MAX_MERGED_DURATION_S  I  const  engine/crates/ot-engine-assemble/src/resegment.rs:12
ot-engine-assemble::resegment::merge_consecutive_segments  I  fn  engine/crates/ot-engine-assemble/src/resegment.rs:87
ot-engine-assemble::smooth::smooth_word_speakers  I  fn  engine/crates/ot-engine-assemble/src/smooth.rs:63
ot-engine-audio::child::ExitKind::failure_reason  I  fn  engine/crates/ot-engine-audio/src/child.rs:55
ot-engine-audio::child::Spawned  I  struct  engine/crates/ot-engine-audio/src/child.rs:108
ot-engine-audio::child::close_inherited_on_exec  I  fn  engine/crates/ot-engine-audio/src/child.rs:165
ot-engine-audio::child::exit_kind  I  fn  engine/crates/ot-engine-audio/src/child.rs:290
ot-engine-audio::decoder::BLOCK_CHANNEL_CAPACITY  I  const  engine/crates/ot-engine-audio/src/decoder.rs:20
ot-engine-audio::decoder::MAX_BLOCK_SAMPLES  I  const  engine/crates/ot-engine-audio/src/decoder.rs:17
ot-engine-audio::decoder::StreamProbe  I  struct  engine/crates/ot-engine-audio/src/decoder.rs:83
ot-engine-audio::errors::CORRUPT  I  const  engine/crates/ot-engine-audio/src/errors.rs:76
ot-engine-audio::errors::DRM  I  const  engine/crates/ot-engine-audio/src/errors.rs:80
ot-engine-audio::errors::ErrorClass  I  enum  engine/crates/ot-engine-audio/src/errors.rs:58
ot-engine-audio::errors::GENERIC  I  const  engine/crates/ot-engine-audio/src/errors.rs:86
ot-engine-audio::errors::NO_OUTPUT  I  const  engine/crates/ot-engine-audio/src/errors.rs:83
ot-engine-audio::errors::NO_TRACK_PREFIX  I  const  engine/crates/ot-engine-audio/src/errors.rs:88
ot-engine-audio::errors::UNSUPPORTED  I  const  engine/crates/ot-engine-audio/src/errors.rs:78
ot-engine-audio::ffmpeg::args::AudioExportSpec  I  struct  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:126
ot-engine-audio::ffmpeg::args::ExportCodec  I  enum  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:101
ot-engine-audio::ffmpeg::args::OutputKind  I  enum  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:25
ot-engine-audio::ffmpeg::args::Recipe::audio_decode  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:186
ot-engine-audio::ffmpeg::args::Recipe::audio_span  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:195
ot-engine-audio::ffmpeg::args::Recipe::output_suffix  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:446
ot-engine-audio::ffmpeg::args::Recipe::probe_json  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:226
ot-engine-audio::ffmpeg::args::Recipe::wav_16k_mono  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:247
ot-engine-audio::ffmpeg::args::Tool  I  enum  engine/crates/ot-engine-audio/src/ffmpeg/args.rs:16
ot-engine-audio::ffmpeg::args::playback::PlaybackPipeline::decodes_on_gpu  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/args/playback.rs:75
ot-engine-audio::ffmpeg::input::needs_seeking  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/input.rs:37
ot-engine-audio::ffmpeg::log::InputStream  I  struct  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:33
ot-engine-audio::ffmpeg::log::LogParser  I  struct  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:92
ot-engine-audio::ffmpeg::log::LogParser::mentions  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:169
ot-engine-audio::ffmpeg::log::LogParser::mentions_lowercase  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:174
ot-engine-audio::ffmpeg::log::LogParser::partial_header  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:164
ot-engine-audio::ffmpeg::log::MAX_LINE  I  const  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:14
ot-engine-audio::ffmpeg::log::Mapped  I  struct  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:50
ot-engine-audio::ffmpeg::log::TAIL_LINES  I  const  engine/crates/ot-engine-audio/src/ffmpeg/log.rs:12
ot-engine-audio::ffmpeg::media::MAX_PROBE_BYTES  I  const  engine/crates/ot-engine-audio/src/ffmpeg/media.rs:31
ot-engine-audio::ffmpeg::media::MAX_THUMBNAIL_BYTES  I  const  engine/crates/ot-engine-audio/src/ffmpeg/media.rs:28
ot-engine-audio::ffmpeg::redact::MAX_EXPRESSION_BYTES  I  const  engine/crates/ot-engine-audio/src/ffmpeg/redact.rs:25
ot-engine-audio::ffmpeg::redact::gain_filter  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/redact.rs:110
ot-engine-audio::ffmpeg::redact::normalize_intervals  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/redact.rs:66
ot-engine-audio::ffmpeg::runner::Runner::start_concat  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/runner.rs:538
ot-engine-audio::ffmpeg::runner::Runner::start_seekable  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/runner.rs:433
ot-engine-audio::ffmpeg::runner::Runner::start_subtitle_mux  I  fn  engine/crates/ot-engine-audio/src/ffmpeg/runner.rs:457
ot-engine-audio::ffmpeg::runner::StartError  I  enum  engine/crates/ot-engine-audio/src/ffmpeg/runner.rs:137
ot-engine-audio::ffmpeg::verify::REQUIRED_DEMUXERS  I  const  engine/crates/ot-engine-audio/src/ffmpeg/verify.rs:39
ot-engine-audio::ffmpeg::verify::REQUIRED_ENCODERS  I  const  engine/crates/ot-engine-audio/src/ffmpeg/verify.rs:21
ot-engine-audio::ffmpeg::verify::REQUIRED_MUXERS  I  const  engine/crates/ot-engine-audio/src/ffmpeg/verify.rs:34
ot-engine-audio::ingest::SpoolTap  I  type  engine/crates/ot-engine-audio/src/ingest.rs:99
ot-engine-audio::sandbox::DENIED  I  const  engine/crates/ot-engine-audio/src/sandbox.rs:125
ot-engine-audio::sandbox::Denied  I  struct  engine/crates/ot-engine-audio/src/sandbox.rs:109
ot-engine-audio::sandbox::Prepared::enter  I  fn  engine/crates/ot-engine-audio/src/sandbox.rs:259
ot-engine-audio::sandbox::SandboxError  I  enum  engine/crates/ot-engine-audio/src/sandbox.rs:52
ot-engine-audio::source::object::ObjectRangeSource  I  struct  engine/crates/ot-engine-audio/src/source/object.rs:79
ot-engine-audio::source::scratch::ScratchFileSource  I  struct  engine/crates/ot-engine-audio/src/source/scratch.rs:21
ot-engine-audio::spool::PcmSpool::release_pages  N  fn  engine/crates/ot-engine-audio/src/spool/mod.rs:201
ot-engine-audio::spool::writer::SpoolReader  I  struct  engine/crates/ot-engine-audio/src/spool/writer.rs:189
ot-engine-audio::ssrf::PolicyResolver  I  struct  engine/crates/ot-engine-audio/src/ssrf.rs:143
ot-engine-audio::ssrf::SsrfError  I  enum  engine/crates/ot-engine-audio/src/ssrf.rs:25
ot-engine-audio::ssrf::SsrfPolicy::check_url  I  fn  engine/crates/ot-engine-audio/src/ssrf.rs:70
ot-engine-audio::stage::FetchedJob  I  struct  engine/crates/ot-engine-audio/src/stage.rs:26
ot-engine-audio::waveform::MAX_BUCKETS  I  const  engine/crates/ot-engine-audio/src/waveform.rs:23
ot-engine-audio::waveform::RESOLUTIONS  I  const  engine/crates/ot-engine-audio/src/waveform.rs:17
ot-engine-audio::waveform::Waveform  I  struct  engine/crates/ot-engine-audio/src/waveform.rs:30
ot-engine-bench::capacity::cli::bound_row  I  fn  engine/crates/ot-engine-bench/src/capacity/cli.rs:214
ot-engine-bench::capacity::engine::Engine::partial_transit_bound_ms  I  fn  engine/crates/ot-engine-bench/src/capacity/engine.rs:71
ot-engine-bench::capacity::engine::Engine::server_keys  I  fn  engine/crates/ot-engine-bench/src/capacity/engine.rs:82
ot-engine-bench::capacity::engine::Engine::set_slots  I  fn  engine/crates/ot-engine-bench/src/capacity/engine.rs:54
ot-engine-bench::capacity::knee::Knee  I  struct  engine/crates/ot-engine-bench/src/capacity/knee.rs:35
ot-engine-bench::capacity::knee::Trial  I  struct  engine/crates/ot-engine-bench/src/capacity/knee.rs:25
ot-engine-bench::capacity::report::EngineResult  I  struct  engine/crates/ot-engine-bench/src/capacity/report.rs:19
ot-engine-bench::capacity::report::EngineResult::kept_any  I  fn  engine/crates/ot-engine-bench/src/capacity/report.rs:55
ot-engine-bench::capacity::report::REPORT_SCHEMA  I  const  engine/crates/ot-engine-bench/src/capacity/report.rs:15
ot-engine-bench::capacity::trial::BatchSide  I  enum  engine/crates/ot-engine-bench/src/capacity/trial.rs:46
ot-engine-bench::capacity::trial::CellError  I  enum  engine/crates/ot-engine-bench/src/capacity/trial.rs:196
ot-engine-bench::capacity::trial::LiveCell  I  trait  engine/crates/ot-engine-bench/src/capacity/trial.rs:180
ot-engine-bench::capacity::trial::MixError  I  enum  engine/crates/ot-engine-bench/src/capacity/trial.rs:33
ot-engine-bench::capacity::trial::ProcessCells  I  struct  engine/crates/ot-engine-bench/src/capacity/trial.rs:219
ot-engine-bench::capacity::trial::check_batch_ran  I  fn  engine/crates/ot-engine-bench/src/capacity/trial.rs:128
ot-engine-bench::capacity::trial::lag_bounds  I  fn  engine/crates/ot-engine-bench/src/capacity/trial.rs:276
ot-engine-bench::capacity::trial::lag_key  I  fn  engine/crates/ot-engine-bench/src/capacity/trial.rs:115
ot-engine-bench::capacity::trial::mix_for  I  fn  engine/crates/ot-engine-bench/src/capacity/trial.rs:61
ot-engine-bench::cell::detach::UNREACHABLE_CONTROL_URL  I  const  engine/crates/ot-engine-bench/src/cell/detach.rs:13
ot-engine-bench::cell::detach::detach_control  I  fn  engine/crates/ot-engine-bench/src/cell/detach.rs:17
ot-engine-bench::cell::detach::write_detached  I  fn  engine/crates/ot-engine-bench/src/cell/detach.rs:28
ot-engine-bench::cell::engine::EngineProc  I  struct  engine/crates/ot-engine-bench/src/cell/engine.rs:24
ot-engine-bench::cell::engine::EngineProc::wait_ready  I  fn  engine/crates/ot-engine-bench/src/cell/engine.rs:85
ot-engine-bench::cell::engine::connect_addr  I  fn  engine/crates/ot-engine-bench/src/cell/engine.rs:168
ot-engine-bench::cell::engine::count_oom_lines  I  fn  engine/crates/ot-engine-bench/src/cell/engine.rs:180
ot-engine-bench::cell::measure::Observed  I  struct  engine/crates/ot-engine-bench/src/cell/measure.rs:120
ot-engine-bench::cell::measure::live_rows  I  fn  engine/crates/ot-engine-bench/src/cell/measure.rs:73
ot-engine-bench::cell::prom::Buckets::quantile  I  fn  engine/crates/ot-engine-bench/src/cell/prom.rs:182
ot-engine-bench::cell::prom::Scrape  I  struct  engine/crates/ot-engine-bench/src/cell/prom.rs:26
ot-engine-bench::cell::vram::FORBIDDEN_ENV  I  const  engine/crates/ot-engine-bench/src/cell/vram.rs:21
ot-engine-bench::cell::vram::FileProbe  I  struct  engine/crates/ot-engine-bench/src/cell/vram.rs:73
ot-engine-bench::cell::vram::NvmlProbe  I  struct  engine/crates/ot-engine-bench/src/cell/vram.rs:34
ot-engine-bench::cell::vram::Peak  I  struct  engine/crates/ot-engine-bench/src/cell/vram.rs:116
ot-engine-bench::cell::vram::VramSampler  I  struct  engine/crates/ot-engine-bench/src/cell/vram.rs:125
ot-engine-bench::cell::vram::refuse_forbidden  I  fn  engine/crates/ot-engine-bench/src/cell/vram.rs:100
ot-engine-bench::client::ClientError  I  enum  engine/crates/ot-engine-bench/src/client.rs:31
ot-engine-bench::client::RunClock::us_at  I  fn  engine/crates/ot-engine-bench/src/client.rs:72
ot-engine-bench::load::arrivals::Order  I  struct  engine/crates/ot-engine-bench/src/load/arrivals.rs:20
ot-engine-bench::load::arrivals::PlannedJob  I  struct  engine/crates/ot-engine-bench/src/load/arrivals.rs:64
ot-engine-bench::load::arrivals::closed_loop_preview  I  fn  engine/crates/ot-engine-bench/src/load/arrivals.rs:96
ot-engine-bench::load::arrivals::poisson  I  fn  engine/crates/ot-engine-bench/src/load/arrivals.rs:76
ot-engine-bench::load::batch::BatchJob  I  struct  engine/crates/ot-engine-bench/src/load/batch.rs:26
ot-engine-bench::load::batch::BatchStats  I  struct  engine/crates/ot-engine-bench/src/load/batch.rs:61
ot-engine-bench::load::batch::BatchTarget  I  trait  engine/crates/ot-engine-bench/src/load/batch.rs:52
ot-engine-bench::load::corpus::Skipped  I  struct  engine/crates/ot-engine-bench/src/load/corpus.rs:30
ot-engine-bench::load::hist::HistSummary  I  struct  engine/crates/ot-engine-bench/src/load/hist.rs:38
ot-engine-bench::load::hist::LatencyHist  I  struct  engine/crates/ot-engine-bench/src/load/hist.rs:23
ot-engine-bench::load::lag::Lag  I  struct  engine/crates/ot-engine-bench/src/load/lag.rs:23
ot-engine-bench::load::lag::LagSink  I  struct  engine/crates/ot-engine-bench/src/load/lag.rs:94
ot-engine-bench::load::lag::LagSummary  I  struct  engine/crates/ot-engine-bench/src/load/lag.rs:32
ot-engine-bench::load::mix::Arrival  I  enum  engine/crates/ot-engine-bench/src/load/mix.rs:59
ot-engine-bench::load::mix::AsrSpec  I  struct  engine/crates/ot-engine-bench/src/load/mix.rs:115
ot-engine-bench::load::mix::BatchSpec  I  struct  engine/crates/ot-engine-bench/src/load/mix.rs:154
ot-engine-bench::load::mix::CorpusFormat  I  enum  engine/crates/ot-engine-bench/src/load/mix.rs:126
ot-engine-bench::load::mix::JobClass  I  enum  engine/crates/ot-engine-bench/src/load/mix.rs:91
ot-engine-bench::load::mix::LIVE_ENGINES  I  const  engine/crates/ot-engine-bench/src/load/mix.rs:35
ot-engine-bench::load::mix::LiveSpec  I  struct  engine/crates/ot-engine-bench/src/load/mix.rs:177
ot-engine-bench::load::mix::MIX_SCHEMA  I  const  engine/crates/ot-engine-bench/src/load/mix.rs:32
ot-engine-bench::load::mix::MixError  I  enum  engine/crates/ot-engine-bench/src/load/mix.rs:190
ot-engine-bench::load::run::Corpora  I  struct  engine/crates/ot-engine-bench/src/load/run.rs:41
ot-engine-bench::load::run::live_plan  I  fn  engine/crates/ot-engine-bench/src/load/run.rs:90
ot-engine-bench::load::summary::BatchReport  I  struct  engine/crates/ot-engine-bench/src/load/summary.rs:37
ot-engine-bench::load::summary::LiveReport  I  struct  engine/crates/ot-engine-bench/src/load/summary.rs:66
ot-engine-bench::load::summary::REPORT_SCHEMA  I  const  engine/crates/ot-engine-bench/src/load/summary.rs:14
ot-engine-bench::mint::ApiSession  I  struct  engine/crates/ot-engine-bench/src/mint.rs:129
ot-engine-bench::mint::DEFAULT_ENGINE_NAME  I  const  engine/crates/ot-engine-bench/src/mint.rs:74
ot-engine-bench::mint::LIFETIME_S  I  const  engine/crates/ot-engine-bench/src/mint.rs:23
ot-engine-bench::mint::MintError  I  enum  engine/crates/ot-engine-bench/src/mint.rs:27
ot-engine-bench::mint::absolute_ws_url  I  fn  engine/crates/ot-engine-bench/src/mint.rs:156
ot-engine-bench::mint::mint_api  I  fn  engine/crates/ot-engine-bench/src/mint.rs:186
ot-engine-bench::mint::signing_key_from_pem  I  fn  engine/crates/ot-engine-bench/src/mint.rs:52
ot-engine-bench::mint_args::MintArgs::default_engine_name  I  fn  engine/crates/ot-engine-bench/src/mint_args.rs:63
ot-engine-bench::mint_args::MintArgs::default_ws_url  I  fn  engine/crates/ot-engine-bench/src/mint_args.rs:56
ot-engine-bench::mint_args::MintMode  I  enum  engine/crates/ot-engine-bench/src/mint_args.rs:13
ot-engine-bench::pacer::Pacer  I  struct  engine/crates/ot-engine-bench/src/pacer.rs:21
ot-engine-bench::protocol::AUDIO_HEADER_LEN  I  const  engine/crates/ot-engine-bench/src/protocol.rs:16
ot-engine-bench::protocol::KIND_AUDIO  I  const  engine/crates/ot-engine-bench/src/protocol.rs:18
ot-engine-bench::protocol::STOP_FRAME  I  const  engine/crates/ot-engine-bench/src/protocol.rs:68
ot-engine-bench::protocol::SUBPROTOCOL  I  const  engine/crates/ot-engine-bench/src/protocol.rs:10
ot-engine-bench::protocol::TOKEN_SUBPROTOCOL_PREFIX  I  const  engine/crates/ot-engine-bench/src/protocol.rs:12
ot-engine-bench::protocol::audio_frame  I  fn  engine/crates/ot-engine-bench/src/protocol.rs:73
ot-engine-bench::protocol::clock_frame  I  fn  engine/crates/ot-engine-bench/src/protocol.rs:63
ot-engine-bench::report::Lateness  I  struct  engine/crates/ot-engine-bench/src/report.rs:88
ot-engine-bench::schedule::COPY_OFFSET_S  I  const  engine/crates/ot-engine-bench/src/schedule.rs:14
ot-engine-bench::schedule::PlanError  I  enum  engine/crates/ot-engine-bench/src/schedule.rs:57
ot-engine-bench::schedule::SessionPlan  I  struct  engine/crates/ot-engine-bench/src/schedule.rs:29
ot-engine-bench::sim::PlayError  I  struct  engine/crates/ot-engine-bench/src/sim.rs:235
ot-engine-bench::sim::RunLog::lateness  I  fn  engine/crates/ot-engine-bench/src/sim.rs:167
ot-engine-bench::tune::cell::CellCache  I  struct  engine/crates/ot-engine-bench/src/tune/cell.rs:144
ot-engine-bench::tune::cell::CellContext  I  struct  engine/crates/ot-engine-bench/src/tune/cell.rs:82
ot-engine-bench::tune::cell::CellError  I  enum  engine/crates/ot-engine-bench/src/tune/cell.rs:109
ot-engine-bench::tune::cell::CellRecord  I  struct  engine/crates/ot-engine-bench/src/tune/cell.rs:19
ot-engine-bench::tune::cell::CellRecord::throughput  I  fn  engine/crates/ot-engine-bench/src/tune/cell.rs:33
ot-engine-bench::tune::constraints::Constraints  I  struct  engine/crates/ot-engine-bench/src/tune/constraints.rs:32
ot-engine-bench::tune::constraints::Constraints::from_thresholds  I  fn  engine/crates/ot-engine-bench/src/tune/constraints.rs:68
ot-engine-bench::tune::constraints::DEFAULT_LIVE_KEYS  I  const  engine/crates/ot-engine-bench/src/tune/constraints.rs:23
ot-engine-bench::tune::constraints::MIN_HEADROOM  I  const  engine/crates/ot-engine-bench/src/tune/constraints.rs:18
ot-engine-bench::tune::constraints::ThresholdsError  I  enum  engine/crates/ot-engine-bench/src/tune/constraints.rs:41
ot-engine-bench::tune::constraints::Violation  I  enum  engine/crates/ot-engine-bench/src/tune/constraints.rs:130
ot-engine-bench::tune::measure::CELL_SCHEMA  I  const  engine/crates/ot-engine-bench/src/tune/measure.rs:13
ot-engine-bench::tune::measure::CellEvaluator  I  trait  engine/crates/ot-engine-bench/src/tune/measure.rs:134
ot-engine-bench::tune::measure::EvalError  I  enum  engine/crates/ot-engine-bench/src/tune/measure.rs:108
ot-engine-bench::tune::measure::LiveP95  I  struct  engine/crates/ot-engine-bench/src/tune/measure.rs:18
ot-engine-bench::tune::measure::MeasurementError  I  enum  engine/crates/ot-engine-bench/src/tune/measure.rs:53
ot-engine-bench::tune::measure::RunSpec  I  struct  engine/crates/ot-engine-bench/src/tune/measure.rs:98
ot-engine-bench::tune::outcome::Confirmed  I  struct  engine/crates/ot-engine-bench/src/tune/outcome.rs:84
ot-engine-bench::tune::outcome::Fate  I  enum  engine/crates/ot-engine-bench/src/tune/outcome.rs:51
ot-engine-bench::tune::outcome::Measured::feasible  I  fn  engine/crates/ot-engine-bench/src/tune/outcome.rs:43
ot-engine-bench::tune::outcome::StopReason  I  enum  engine/crates/ot-engine-bench/src/tune/outcome.rs:96
ot-engine-bench::tune::outcome::TraceRow  I  struct  engine/crates/ot-engine-bench/src/tune/outcome.rs:69
ot-engine-bench::tune::process::ProcessEvaluator  I  struct  engine/crates/ot-engine-bench/src/tune/process.rs:34
ot-engine-bench::tune::process::ProcessEvaluator::with_limits  I  fn  engine/crates/ot-engine-bench/src/tune/process.rs:61
ot-engine-bench::tune::proposal::ProposalError  I  enum  engine/crates/ot-engine-bench/src/tune/proposal.rs:35
ot-engine-bench::tune::space::AsrModel  I  enum  engine/crates/ot-engine-bench/src/tune/space.rs:32
ot-engine-bench::tune::space::Knob  I  enum  engine/crates/ot-engine-bench/src/tune/space.rs:65
ot-engine-bench::tune::space::Setting  I  enum  engine/crates/ot-engine-bench/src/tune/space.rs:85
ot-engine-bench::tune::summary::TUNING_SCHEMA  I  const  engine/crates/ot-engine-bench/src/tune/summary.rs:13
ot-engine-bench::tune::summary::markdown  I  fn  engine/crates/ot-engine-bench/src/tune/summary.rs:86
ot-engine-config::derived::DerivedProfile::for_card  I  fn  engine/crates/ot-engine-config/src/derived.rs:70
ot-engine-config::derived::DerivedProfile::profile_text_with  I  fn  engine/crates/ot-engine-config/src/derived.rs:159
ot-engine-config::env::EnvSource  I  trait  engine/crates/ot-engine-config/src/env.rs:13
ot-engine-config::error::Issue  I  struct  engine/crates/ot-engine-config/src/error.rs:7
ot-engine-config::live_schema::LIVE_TICK_ENGINES  I  const  engine/crates/ot-engine-config/src/live_schema.rs:513
ot-engine-config::live_schema::LiveAimdConfig  I  struct  engine/crates/ot-engine-config/src/live_schema.rs:519
ot-engine-config::live_schema::LiveArchiveConfig  I  struct  engine/crates/ot-engine-config/src/live_schema.rs:407
ot-engine-config::live_schema::LiveConfig::control_problems  I  fn  engine/crates/ot-engine-config/src/live_schema.rs:536
ot-engine-config::live_schema::LiveConfig::total_slots  I  fn  engine/crates/ot-engine-config/src/live_schema.rs:454
ot-engine-config::live_schema::LiveEndpointConfig  I  struct  engine/crates/ot-engine-config/src/live_schema.rs:374
ot-engine-config::live_schema::LiveEndpointRedecode  I  struct  engine/crates/ot-engine-config/src/live_schema.rs:394
ot-engine-config::live_schema::LiveRedecodeConfig  I  struct  engine/crates/ot-engine-config/src/live_schema.rs:307
ot-engine-config::live_schema::LiveRedecodeWhisper  I  struct  engine/crates/ot-engine-config/src/live_schema.rs:350
ot-engine-config::live_schema::RedecodeSessions  I  struct  engine/crates/ot-engine-config/src/live_schema.rs:586
ot-engine-config::models_schema::AlignModelConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:370
ot-engine-config::models_schema::AlignModelsConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:359
ot-engine-config::models_schema::AsrModelConfig  N  struct  engine/crates/ot-engine-config/src/models_schema.rs:94
ot-engine-config::models_schema::DiarBatching  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:389
ot-engine-config::models_schema::EmbedBatching  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:401
ot-engine-config::models_schema::GenderModelConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:343
ot-engine-config::models_schema::ModelsConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:14
ot-engine-config::models_schema::NativeLaneConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:183
ot-engine-config::models_schema::NativeWhisperConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:125
ot-engine-config::models_schema::ScriptrsConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:213
ot-engine-config::models_schema::SlicesConfig  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:236
ot-engine-config::models_schema::VramLease  I  struct  engine/crates/ot-engine-config/src/models_schema.rs:379
ot-engine-config::pending::PendingField  I  struct  engine/crates/ot-engine-config/src/pending.rs:7
ot-engine-config::schema::AdmissionConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:455
ot-engine-config::schema::AuthConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:574
ot-engine-config::schema::CatalogConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:67
ot-engine-config::schema::EdgesConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:479
ot-engine-config::schema::LidConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:231
ot-engine-config::schema::ObservabilityConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:592
ot-engine-config::schema::OpenAiConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:100
ot-engine-config::schema::ScratchConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:515
ot-engine-config::schema::ServerConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:528
ot-engine-config::schema::ShutdownConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:584
ot-engine-config::schema::VadConfig  I  struct  engine/crates/ot-engine-config/src/schema.rs:209
ot-engine-config::validate::BudgetSummary  I  struct  engine/crates/ot-engine-config/src/validate.rs:18
ot-engine-core::admission::Admission::cost_of  I  fn  engine/crates/ot-engine-core/src/admission.rs:219
ot-engine-core::admission::Admission::record_rejection  I  fn  engine/crates/ot-engine-core/src/admission.rs:298
ot-engine-core::admission::AdmissionSnapshot  I  struct  engine/crates/ot-engine-core/src/admission.rs:134
ot-engine-core::class::AudioSeconds::sanitized  I  fn  engine/crates/ot-engine-core/src/class.rs:74
ot-engine-core::dag::Envelope  I  struct  engine/crates/ot-engine-core/src/dag.rs:41
ot-engine-core::dag::HeadSlot  I  struct  engine/crates/ot-engine-core/src/dag.rs:289
ot-engine-core::dag::PipelineBuilder  I  struct  engine/crates/ot-engine-core/src/dag.rs:330
ot-engine-core::dag::ReplyRx  I  type  engine/crates/ot-engine-core/src/dag.rs:38
ot-engine-core::dag::ReplyTx  I  type  engine/crates/ot-engine-core/src/dag.rs:36
ot-engine-core::job::PROGRESS_INTERVAL  I  const  engine/crates/ot-engine-core/src/job.rs:56
ot-engine-core::job::ProgressTx  I  struct  engine/crates/ot-engine-core/src/job.rs:61
ot-engine-core::job::TransferTotals  I  struct  engine/crates/ot-engine-core/src/job.rs:97
ot-engine-core::live_metrics::LATENCY_BUCKETS_MS  I  const  engine/crates/ot-engine-core/src/live_metrics.rs:27
ot-engine-core::queue::DEFAULT_SHARE_WINDOW  I  const  engine/crates/ot-engine-core/src/queue.rs:29
ot-engine-core::registry::DrainReport  I  struct  engine/crates/ot-engine-core/src/registry.rs:180
ot-engine-core::registry::ForgetReport  I  struct  engine/crates/ot-engine-core/src/registry.rs:160
ot-engine-core::registry::HoldingsReport  I  struct  engine/crates/ot-engine-core/src/registry.rs:169
ot-engine-core::registry::JobRegistry::live_jobs  N  fn  engine/crates/ot-engine-core/src/registry.rs:722
ot-engine-diar::backend::Finisher  I  trait  engine/crates/ot-engine-diar/src/backend.rs:52
ot-engine-diar::bank::KEY_SCHEMA  I  const  engine/crates/ot-engine-diar/src/bank.rs:30
ot-engine-diar::bank::LABELS_SCHEMA  N  const  engine/crates/ot-engine-diar/src/bank.rs:32
ot-engine-diar::bank::POLICY_VERSION  I  const  engine/crates/ot-engine-diar/src/bank.rs:35
ot-engine-diar::embed::Pooled  I  struct  engine/crates/ot-engine-diar/src/embed.rs:128
ot-engine-diar::error::DiarError::into_engine  I  fn  engine/crates/ot-engine-diar/src/error.rs:48
ot-engine-diar::error::DiarError::is_device_fault  I  fn  engine/crates/ot-engine-diar/src/error.rs:42
ot-engine-diar::fake::FakeBackend::fail_once  N  fn  engine/crates/ot-engine-diar/src/fake.rs:181
ot-engine-diar::fake::FakeInference  I  struct  engine/crates/ot-engine-diar/src/fake.rs:139
ot-engine-diar::gender::DEFAULT_MAX_CLIP_SECONDS  I  const  engine/crates/ot-engine-diar/src/gender.rs:41
ot-engine-diar::gender::MAX_WINDOWS  I  const  engine/crates/ot-engine-diar/src/gender.rs:37
ot-engine-diar::gender::MERGE_GAP_S  I  const  engine/crates/ot-engine-diar/src/gender.rs:33
ot-engine-diar::gender::MIN_MAX_CLIP_SECONDS  I  const  engine/crates/ot-engine-diar/src/gender.rs:43
ot-engine-diar::gender::MIN_SPAN_S  I  const  engine/crates/ot-engine-diar/src/gender.rs:35
ot-engine-diar::h2d::UpstreamTransfer  I  struct  engine/crates/ot-engine-diar/src/h2d.rs:15
ot-engine-diar::h2d::estimate  I  fn  engine/crates/ot-engine-diar/src/h2d.rs:43
ot-engine-diar::live::LOCAL_SPEAKERS  I  const  engine/crates/ot-engine-diar/src/live.rs:72
ot-engine-diar::live::LocalActivity  I  struct  engine/crates/ot-engine-diar/src/live.rs:16
ot-engine-diar::live::decode_powerset  I  fn  engine/crates/ot-engine-diar/src/live.rs:88
ot-engine-diar::recipe::model_identity  I  fn  engine/crates/ot-engine-diar/src/recipe.rs:30
ot-engine-diar::result::RawCentroid  I  struct  engine/crates/ot-engine-diar/src/result.rs:27
ot-engine-diar::result::RawDiarization  I  struct  engine/crates/ot-engine-diar/src/result.rs:40
ot-engine-diar::result::dense_centroid_rows  I  fn  engine/crates/ot-engine-diar/src/result.rs:149
ot-engine-diar::result::map_result  I  fn  engine/crates/ot-engine-diar/src/result.rs:83
ot-engine-diar::result::overlap_regions  I  fn  engine/crates/ot-engine-diar/src/result.rs:118
ot-engine-diar::speakrs_backend::SpeakrsInference  I  struct  engine/crates/ot-engine-diar/src/speakrs_backend.rs:27
ot-engine-diar::stage::EmbedItemResult  I  struct  engine/crates/ot-engine-diar/src/stage.rs:215
ot-engine-diar::tune::TuneReport  I  struct  engine/crates/ot-engine-diar/src/tune.rs:53
ot-engine-diar::tune::TuneRow  I  struct  engine/crates/ot-engine-diar/src/tune.rs:40
ot-engine-diar::types::DiarTimings  I  struct  engine/crates/ot-engine-diar/src/types.rs:130
ot-engine-diar::types::OverlapInfo  I  struct  engine/crates/ot-engine-diar/src/types.rs:104
ot-engine-diar::types::SpeakerLabel  I  struct  engine/crates/ot-engine-diar/src/types.rs:33
ot-engine-diar::types::SpeakerLabel::from_index  I  fn  engine/crates/ot-engine-diar/src/types.rs:40
ot-engine-gpu::batcher::BatchItem  I  struct  engine/crates/ot-engine-gpu/src/batcher.rs:214
ot-engine-gpu::batcher::BatcherCore::flush_within  I  fn  engine/crates/ot-engine-gpu/src/batcher.rs:438
ot-engine-gpu::batcher::BatcherCore::poll_within  I  fn  engine/crates/ot-engine-gpu/src/batcher.rs:368
ot-engine-gpu::batcher::LiveShare::permille  I  fn  engine/crates/ot-engine-gpu/src/batcher.rs:164
ot-engine-gpu::caps::ClassCap::note_success  I  fn  engine/crates/ot-engine-gpu/src/caps.rs:58
ot-engine-gpu::caps::REGROW_AFTER  I  const  engine/crates/ot-engine-gpu/src/caps.rs:18
ot-engine-gpu::card::VerifiedCard  I  struct  engine/crates/ot-engine-gpu/src/card.rs:148
ot-engine-gpu::cuda::CudaPinned  I  struct  engine/crates/ot-engine-gpu/src/cuda.rs:98
ot-engine-gpu::device::CopySpan  I  struct  engine/crates/ot-engine-gpu/src/device.rs:23
ot-engine-gpu::device::CopyToken  I  struct  engine/crates/ot-engine-gpu/src/device.rs:32
ot-engine-gpu::fake::FakeBuffer  I  struct  engine/crates/ot-engine-gpu/src/fake.rs:193
ot-engine-gpu::fake::FakeEvent  I  struct  engine/crates/ot-engine-gpu/src/fake.rs:211
ot-engine-gpu::fake::FakePinned  I  struct  engine/crates/ot-engine-gpu/src/fake.rs:204
ot-engine-gpu::governor::EvictingGovernor::release_unused  I  fn  engine/crates/ot-engine-gpu/src/governor.rs:612
ot-engine-gpu::governor::NoEvents  I  struct  engine/crates/ot-engine-gpu/src/governor.rs:462
ot-engine-gpu::governor::external::ExternalLease::declared_bytes  I  fn  engine/crates/ot-engine-gpu/src/governor/external.rs:82
ot-engine-gpu::governor::live::LiveClaim  I  struct  engine/crates/ot-engine-gpu/src/governor/live.rs:103
ot-engine-gpu::pcm::PcmView  I  struct  engine/crates/ot-engine-gpu/src/pcm.rs:118
ot-engine-gpu::registry::ModelRegistry::release_unused  I  fn  engine/crates/ot-engine-gpu/src/registry.rs:774
ot-engine-gpu::registry::health::LoadFailure  I  struct  engine/crates/ot-engine-gpu/src/registry/health.rs:52
ot-engine-gpu::registry::health::ModelHealth  I  struct  engine/crates/ot-engine-gpu/src/registry/health.rs:63
ot-engine-gpu::runtime::OtKernels  I  enum  engine/crates/ot-engine-gpu/src/runtime.rs:44
ot-engine-gpu::sched::AimdCounts  I  struct  engine/crates/ot-engine-gpu/src/sched.rs:312
ot-engine-gpu::sched::LivePermit  I  struct  engine/crates/ot-engine-gpu/src/sched.rs:199
ot-engine-gpu::staging::PinnedBlock  I  struct  engine/crates/ot-engine-gpu/src/staging.rs:164
ot-engine-gpu::topk::CHUNKS  I  const  engine/crates/ot-engine-gpu/src/topk.rs:30
ot-engine-gpu::topk::MERGE  I  const  engine/crates/ot-engine-gpu/src/topk.rs:32
ot-engine-gpu::topk::bench::summarize  I  fn  engine/crates/ot-engine-gpu/src/topk/bench.rs:79
ot-engine-live::asr::ResolveError  I  enum  engine/crates/ot-engine-live/src/asr/mod.rs:162
ot-engine-live::asr::StopFlush  I  type  engine/crates/ot-engine-live/src/asr/mod.rs:117
ot-engine-live::asr::alignatt::AUDIO_MAX_S  I  const  engine/crates/ot-engine-live/src/asr/alignatt.rs:36
ot-engine-live::asr::alignatt::FRAME_THRESHOLD  I  const  engine/crates/ot-engine-live/src/asr/alignatt.rs:55
ot-engine-live::asr::oldest::OldestFormer  I  struct  engine/crates/ot-engine-live/src/asr/oldest.rs:36
ot-engine-live::asr::oldest::OldestFormer::next_batch  I  fn  engine/crates/ot-engine-live/src/asr/oldest.rs:89
ot-engine-live::asr::redecode::RedecodeEngine::windows_dropped  N  fn  engine/crates/ot-engine-live/src/asr/redecode.rs:344
ot-engine-live::asr::resolve_auto  I  fn  engine/crates/ot-engine-live/src/asr/mod.rs:190
ot-engine-live::asr::stream_words::StreamWords  I  struct  engine/crates/ot-engine-live/src/asr/stream_words.rs:19
ot-engine-live::asr::stream_words::StreamWords::with_offset_ms  I  fn  engine/crates/ot-engine-live/src/asr/stream_words.rs:43
ot-engine-live::asr::window::SessionCore  I  struct  engine/crates/ot-engine-live/src/asr/window.rs:185
ot-engine-live::auth::AUDIENCE  I  const  engine/crates/ot-engine-live/src/auth.rs:33
ot-engine-live::auth::ISSUER  I  const  engine/crates/ot-engine-live/src/auth.rs:31
ot-engine-live::auth::JTI_TTL_S  I  const  engine/crates/ot-engine-live/src/auth.rs:41
ot-engine-live::auth::KeyDirError  I  struct  engine/crates/ot-engine-live/src/auth.rs:119
ot-engine-live::auth::LEEWAY_S  I  const  engine/crates/ot-engine-live/src/auth.rs:37
ot-engine-live::auth::MAX_LIFETIME_S  I  const  engine/crates/ot-engine-live/src/auth.rs:39
ot-engine-live::clock::ClockEstimator  I  struct  engine/crates/ot-engine-live/src/clock.rs:47
ot-engine-live::clock::ClockEstimator::observe_probe  I  fn  engine/crates/ot-engine-live/src/clock.rs:54
ot-engine-live::clock::ClockEstimator::observe_rtt  I  fn  engine/crates/ot-engine-live/src/clock.rs:60
ot-engine-live::clock::ClockEstimator::offset_us  I  fn  engine/crates/ot-engine-live/src/clock.rs:67
ot-engine-live::control::Retryable  I  trait  engine/crates/ot-engine-live/src/control.rs:130
ot-engine-live::latency::LatencyProbe  I  struct  engine/crates/ot-engine-live/src/latency.rs:39
ot-engine-live::persist::PARTS_ROOT  I  const  engine/crates/ot-engine-live/src/persist/mod.rs:45
ot-engine-live::persist::SEGMENT_DIGITS  I  const  engine/crates/ot-engine-live/src/persist/mod.rs:49
ot-engine-live::persist::SEGMENT_EXTENSION  I  const  engine/crates/ot-engine-live/src/persist/mod.rs:47
ot-engine-live::persist::parse_segment_key  I  fn  engine/crates/ot-engine-live/src/persist/mod.rs:72
ot-engine-live::persist::parts_prefix  I  fn  engine/crates/ot-engine-live/src/persist/mod.rs:53
ot-engine-live::persist::segment_key  I  fn  engine/crates/ot-engine-live/src/persist/mod.rs:60
ot-engine-live::protocol::AudioFormat  I  enum  engine/crates/ot-engine-live/src/protocol.rs:92
ot-engine-live::protocol::AudioHeader::LEN  I  const  engine/crates/ot-engine-live/src/protocol.rs:624
ot-engine-live::protocol::EngineChoice  I  enum  engine/crates/ot-engine-live/src/protocol.rs:65
ot-engine-live::protocol::MAX_PAYLOAD_BYTES  I  const  engine/crates/ot-engine-live/src/protocol.rs:23
ot-engine-live::protocol::MIN_PAYLOAD_BYTES  I  const  engine/crates/ot-engine-live/src/protocol.rs:21
ot-engine-live::protocol::PROTOCOL  I  const  engine/crates/ot-engine-live/src/protocol.rs:13
ot-engine-live::protocol::ServerEvent::droppable  I  fn  engine/crates/ot-engine-live/src/protocol.rs:522
ot-engine-live::protocol::TOKEN_PROTOCOL_PREFIX  I  const  engine/crates/ot-engine-live/src/protocol.rs:15
ot-engine-live::revoke::CHANNEL  I  const  engine/crates/ot-engine-live/src/revoke.rs:24
ot-engine-live::revoke::Registration  I  struct  engine/crates/ot-engine-live/src/revoke.rs:40
ot-engine-live::ring::RingRead  I  struct  engine/crates/ot-engine-live/src/ring.rs:29
ot-engine-live::segments::LABEL_WAIT_MAX_S  I  const  engine/crates/ot-engine-live/src/segments.rs:31
ot-engine-live::segments::SegmentLog  I  struct  engine/crates/ot-engine-live/src/segments.rs:74
ot-engine-live::segments::SegmentLog::ack_checkpoint  I  fn  engine/crates/ot-engine-live/src/segments.rs:167
ot-engine-live::segments::SegmentLog::diarized_to  I  fn  engine/crates/ot-engine-live/src/segments.rs:128
ot-engine-live::segments::SegmentLog::take_checkpoint  I  fn  engine/crates/ot-engine-live/src/segments.rs:140
ot-engine-live::service::LiveService::count_busy  I  fn  engine/crates/ot-engine-live/src/service.rs:143
ot-engine-live::sink::EventSink::ack_checkpoint  I  fn  engine/crates/ot-engine-live/src/sink.rs:154
ot-engine-live::sink::EventSink::diarized_to  I  fn  engine/crates/ot-engine-live/src/sink.rs:149
ot-engine-live::sink::EventSink::tail_segments  I  fn  engine/crates/ot-engine-live/src/sink.rs:161
ot-engine-live::sink::EventSink::take_checkpoint  I  fn  engine/crates/ot-engine-live/src/sink.rs:142
ot-engine-live::voiceprint::index::VoiceprintIndex::any_profile  I  fn  engine/crates/ot-engine-live/src/voiceprint/index.rs:287
ot-engine-live::voiceprint::index::VoiceprintIndex::set_bands  I  fn  engine/crates/ot-engine-live/src/voiceprint/index.rs:263
ot-engine-live::voiceprint::store::IndexStatus  I  struct  engine/crates/ot-engine-live/src/voiceprint/store.rs:64
ot-engine-live::voiceprint::store::IndexStore::drop_index  I  fn  engine/crates/ot-engine-live/src/voiceprint/store.rs:456
ot-engine-live::voiceprint::store::IndexStore::refresh  I  fn  engine/crates/ot-engine-live/src/voiceprint/store.rs:465
ot-engine-live::voiceprint::store::IndexStore::tokens_of  I  fn  engine/crates/ot-engine-live/src/voiceprint/store.rs:319
ot-engine-live::voiceprint::store::org_of  I  fn  engine/crates/ot-engine-live/src/voiceprint/store.rs:159
ot-engine-live::voiceprint::store::owner_of  I  fn  engine/crates/ot-engine-live/src/voiceprint/store.rs:153
ot-engine-live::voiceprint::sync::CHANNEL  I  const  engine/crates/ot-engine-live/src/voiceprint/sync.rs:51
ot-engine-playback::backend::VideoCodec::copyable  I  fn  engine/crates/ot-engine-playback/src/backend.rs:70
ot-engine-playback::backend::VideoCodec::ffmpeg_name  I  fn  engine/crates/ot-engine-playback/src/backend.rs:54
ot-engine-playback::backend::VideoCodec::mp4_tag  I  fn  engine/crates/ot-engine-playback/src/backend.rs:76
ot-engine-playback::boxes::BoxStream::next_box  I  fn  engine/crates/ot-engine-playback/src/boxes.rs:70
ot-engine-playback::boxes::InitInfo  I  struct  engine/crates/ot-engine-playback/src/boxes.rs:99
ot-engine-playback::boxes::MOOF  I  const  engine/crates/ot-engine-playback/src/boxes.rs:34
ot-engine-playback::boxes::fragment_start_s  I  fn  engine/crates/ot-engine-playback/src/boxes.rs:162
ot-engine-playback::boxes::parse_init  I  fn  engine/crates/ot-engine-playback/src/boxes.rs:112
ot-engine-playback::boxes::shift_fragment  I  fn  engine/crates/ot-engine-playback/src/boxes.rs:190
ot-engine-playback::cache::Cache::add_bytes  I  fn  engine/crates/ot-engine-playback/src/cache.rs:130
ot-engine-playback::cache::Cache::remove_rendition  I  fn  engine/crates/ot-engine-playback/src/cache.rs:179
ot-engine-playback::cache::Cache::source_path  I  fn  engine/crates/ot-engine-playback/src/cache.rs:93
ot-engine-playback::job::JobContext  I  struct  engine/crates/ot-engine-playback/src/job.rs:84
ot-engine-playback::job::JobEnd  I  enum  engine/crates/ot-engine-playback/src/job.rs:28
ot-engine-playback::job::RenditionFiles  I  struct  engine/crates/ot-engine-playback/src/job.rs:46
ot-engine-playback::job::RenditionFiles::init_path  I  fn  engine/crates/ot-engine-playback/src/job.rs:71
ot-engine-playback::job::RenditionFiles::segment_path  I  fn  engine/crates/ot-engine-playback/src/job.rs:77
ot-engine-playback::keyframes::MAX_SEGMENTS  I  const  engine/crates/ot-engine-playback/src/keyframes.rs:31
ot-engine-playback::playlist::BadDuration  I  struct  engine/crates/ot-engine-playback/src/playlist.rs:23
ot-engine-playback::playlist::INIT_URI  I  const  engine/crates/ot-engine-playback/src/playlist.rs:18
ot-engine-playback::playlist::SegmentPlan::copy_seek_ms  I  fn  engine/crates/ot-engine-playback/src/playlist.rs:152
ot-engine-playback::playlist::SegmentPlan::copy_video_tag  I  fn  engine/crates/ot-engine-playback/src/playlist.rs:170
ot-engine-playback::playlist::SegmentPlan::is_copy  N  fn  engine/crates/ot-engine-playback/src/playlist.rs:137
ot-engine-playback::service::rendition_key  I  fn  engine/crates/ot-engine-playback/src/service.rs:205
ot-engine-playback::settings::PlaybackSettings::max_registered  I  fn  engine/crates/ot-engine-playback/src/settings.rs:61
ot-engine-playback::splitter::Splitter::current_segment  I  fn  engine/crates/ot-engine-playback/src/splitter.rs:99
ot-engine-server::align::ALIGN_FEATURE  I  const  engine/crates/ot-engine-server/src/align/mod.rs:33
ot-engine-server::align::Alignment::report_roles  I  fn  engine/crates/ot-engine-server/src/align/mod.rs:193
ot-engine-server::align::Alignment::with_registry  I  fn  engine/crates/ot-engine-server/src/align/mod.rs:166
ot-engine-server::align::HeldAligner  I  struct  engine/crates/ot-engine-server/src/align/mod.rs:103
ot-engine-server::align::ServedAligner  I  struct  engine/crates/ot-engine-server/src/align/mod.rs:49
ot-engine-server::align::load_from_config  I  fn  engine/crates/ot-engine-server/src/align/mod.rs:235
ot-engine-server::align::model::AlignModel  I  struct  engine/crates/ot-engine-server/src/align/model.rs:29
ot-engine-server::align::pass::align_segments  I  fn  engine/crates/ot-engine-server/src/align/pass.rs:13
ot-engine-server::align_span::MAX_SPAN_S  I  const  engine/crates/ot-engine-server/src/align_span.rs:17
ot-engine-server::align_span::MAX_TEXT_BYTES  I  const  engine/crates/ot-engine-server/src/align_span.rs:19
ot-engine-server::align_span::SegmentAligner  I  trait  engine/crates/ot-engine-server/src/align_span.rs:24
ot-engine-server::align_span::align_span  I  fn  engine/crates/ot-engine-server/src/align_span.rs:119
ot-engine-server::asr::PROVIDER  I  const  engine/crates/ot-engine-server/src/asr/mod.rs:55
ot-engine-server::asr::SLOT  I  const  engine/crates/ot-engine-server/src/asr/mod.rs:52
ot-engine-server::asr::hot_list::HotList  I  struct  engine/crates/ot-engine-server/src/asr/hot_list.rs:17
ot-engine-server::asr::hot_list::HotList::is_withdrawn  I  fn  engine/crates/ot-engine-server/src/asr/hot_list.rs:94
ot-engine-server::asr::hot_list::HotList::push_unless  I  fn  engine/crates/ot-engine-server/src/asr/hot_list.rs:113
ot-engine-server::asr::hot_list::HotList::withdraw  I  fn  engine/crates/ot-engine-server/src/asr/hot_list.rs:126
ot-engine-server::asr::load::load_from_config  I  fn  engine/crates/ot-engine-server/src/asr/load.rs:258
ot-engine-server::asr::load::load_from_config  I  fn  engine/crates/ot-engine-server/src/asr/load.rs:26
ot-engine-server::asr::recognise::Accepted::with_scan  I  fn  engine/crates/ot-engine-server/src/asr/recognise.rs:163
ot-engine-server::asr::recognise::Decoding  I  struct  engine/crates/ot-engine-server/src/asr/recognise.rs:108
ot-engine-server::asr::recognise::Decoding::fire  I  fn  engine/crates/ot-engine-server/src/asr/recognise.rs:120
ot-engine-server::asr::recognise::LidSettings  I  struct  engine/crates/ot-engine-server/src/asr/recognise.rs:41
ot-engine-server::asr::recognise::ParakeetModel  I  struct  engine/crates/ot-engine-server/src/asr/recognise.rs:67
ot-engine-server::asr::recognise::Recogniser::early_scan  I  fn  engine/crates/ot-engine-server/src/asr/recognise.rs:381
ot-engine-server::asr::recognise::Recogniser::live_sources  I  fn  engine/crates/ot-engine-server/src/asr/recognise.rs:268
ot-engine-server::asr::recognise::Recogniser::parakeet_descriptors  N  fn  engine/crates/ot-engine-server/src/asr/recognise.rs:289
ot-engine-server::asr::recognise::Recogniser::parakeet_models  I  fn  engine/crates/ot-engine-server/src/asr/recognise.rs:259
ot-engine-server::asr::recognise::Recogniser::with_parakeet  I  fn  engine/crates/ot-engine-server/src/asr/recognise.rs:250
ot-engine-server::asr::recognise::Served  I  struct  engine/crates/ot-engine-server/src/asr/recognise.rs:59
ot-engine-server::asr::recognise::Transcript  I  struct  engine/crates/ot-engine-server/src/asr/recognise.rs:171
ot-engine-server::asr::recognise::on_demand::Recogniser::on_demand_ids  I  fn  engine/crates/ot-engine-server/src/asr/recognise/on_demand.rs:70
ot-engine-server::asr::recognise::on_demand::Recogniser::on_demand_models  I  fn  engine/crates/ot-engine-server/src/asr/recognise/on_demand.rs:64
ot-engine-server::asr::recognise::on_demand::Recogniser::with_on_demand  I  fn  engine/crates/ot-engine-server/src/asr/recognise/on_demand.rs:56
ot-engine-server::asr::recognise::on_demand::WhisperModel  I  struct  engine/crates/ot-engine-server/src/asr/recognise/on_demand.rs:16
ot-engine-server::asr::vad::EarlyScan  I  struct  engine/crates/ot-engine-server/src/asr/vad.rs:148
ot-engine-server::asr::vad::LeasedVad  I  struct  engine/crates/ot-engine-server/src/asr/vad.rs:433
ot-engine-server::asr::vad::PlanFeed  I  struct  engine/crates/ot-engine-server/src/asr/vad.rs:74
ot-engine-server::asr::vad::PlannedScan  I  struct  engine/crates/ot-engine-server/src/asr/vad.rs:138
ot-engine-server::asr::vad::ScanTask  I  type  engine/crates/ot-engine-server/src/asr/vad.rs:58
ot-engine-server::asr::vad::Scanned  I  struct  engine/crates/ot-engine-server/src/asr/vad.rs:46
ot-engine-server::asr::vad::SileroFile  I  struct  engine/crates/ot-engine-server/src/asr/vad.rs:476
ot-engine-server::asr::vad::VadPool::scan_growing  I  fn  engine/crates/ot-engine-server/src/asr/vad.rs:340
ot-engine-server::card_rules::CardRules  I  struct  engine/crates/ot-engine-server/src/card_rules.rs:25
ot-engine-server::card_rules::CardRulesError  I  struct  engine/crates/ot-engine-server/src/card_rules.rs:14
ot-engine-server::card_rules::card_facts  I  fn  engine/crates/ot-engine-server/src/card_rules.rs:106
ot-engine-server::card_rules::card_facts_system  I  fn  engine/crates/ot-engine-server/src/card_rules.rs:141
ot-engine-server::catalog::CatalogPolicy  I  struct  engine/crates/ot-engine-server/src/catalog.rs:42
ot-engine-server::catalog::CatalogPolicy::offers  I  fn  engine/crates/ot-engine-server/src/catalog.rs:62
ot-engine-server::catalog::NotOffered  I  struct  engine/crates/ot-engine-server/src/catalog.rs:22
ot-engine-server::cpu::CpuBudget  I  struct  engine/crates/ot-engine-server/src/cpu.rs:49
ot-engine-server::cpu::CpuBudget::for_this_host  I  fn  engine/crates/ot-engine-server/src/cpu.rs:89
ot-engine-server::cpu::CpuBudget::lower_priority  I  fn  engine/crates/ot-engine-server/src/cpu.rs:106
ot-engine-server::cpu::CpuBudget::vad_threads  I  fn  engine/crates/ot-engine-server/src/cpu.rs:132
ot-engine-server::cpu::VAD_DRIVER_THREADS  I  const  engine/crates/ot-engine-server/src/cpu.rs:161
ot-engine-server::cpu::VAD_ENCODE_THREADS  I  const  engine/crates/ot-engine-server/src/cpu.rs:164
ot-engine-server::cpu::VadThreads  I  struct  engine/crates/ot-engine-server/src/cpu.rs:168
ot-engine-server::cpu::reserve_vad_threads  I  fn  engine/crates/ot-engine-server/src/cpu.rs:188
ot-engine-server::cpu::take_vad_threads  I  fn  engine/crates/ot-engine-server/src/cpu.rs:196
ot-engine-server::decode_settings::DecodeSettingsError  I  enum  engine/crates/ot-engine-server/src/decode_settings.rs:29
ot-engine-server::decode_settings::REAP_GRACE  I  const  engine/crates/ot-engine-server/src/decode_settings.rs:23
ot-engine-server::decode_settings::runner_settings  I  fn  engine/crates/ot-engine-server/src/decode_settings.rs:55
ot-engine-server::decode_settings::ssrf_policy  I  fn  engine/crates/ot-engine-server/src/decode_settings.rs:87
ot-engine-server::diar::GENDER_FEATURES  I  const  engine/crates/ot-engine-server/src/diar/mod.rs:43
ot-engine-server::diar::GENDER_MODEL_ID  I  const  engine/crates/ot-engine-server/src/diar/mod.rs:46
ot-engine-server::diar::LIVE_MODEL_ID  I  const  engine/crates/ot-engine-server/src/diar/mod.rs:37
ot-engine-server::diar::MODEL_ID  I  const  engine/crates/ot-engine-server/src/diar/mod.rs:35
ot-engine-server::diar::PROVIDER  I  const  engine/crates/ot-engine-server/src/diar/mod.rs:39
ot-engine-server::diar::embedder::EmbedAudio  I  enum  engine/crates/ot-engine-server/src/diar/embedder.rs:30
ot-engine-server::diar::embedder::EmbedIn  I  struct  engine/crates/ot-engine-server/src/diar/embedder.rs:43
ot-engine-server::diar::embedder::EmbedSetup  I  struct  engine/crates/ot-engine-server/src/diar/embedder.rs:94
ot-engine-server::diar::embedder::Embedder::serves_gender  I  fn  engine/crates/ot-engine-server/src/diar/embedder.rs:156
ot-engine-server::diar::gender::load_from_config  I  fn  engine/crates/ot-engine-server/src/diar/gender.rs:83
ot-engine-server::diar::health::ModelInfo::health_fields  I  fn  engine/crates/ot-engine-server/src/diar/health.rs:48
ot-engine-server::diar::speakrs::load_from_config  I  fn  engine/crates/ot-engine-server/src/diar/speakrs.rs:22
ot-engine-server::diar::speakrs::load_from_config  I  fn  engine/crates/ot-engine-server/src/diar/speakrs.rs:222
ot-engine-server::gpu_glue::CardLedger  I  struct  engine/crates/ot-engine-server/src/gpu_glue.rs:29
ot-engine-server::gpu_glue::GovernorCapacity  I  struct  engine/crates/ot-engine-server/src/gpu_glue.rs:326
ot-engine-server::gpu_glue::MetricsSink  I  struct  engine/crates/ot-engine-server/src/gpu_glue.rs:204
ot-engine-server::gpu_glue::PinnedTransfers  I  struct  engine/crates/ot-engine-server/src/gpu_glue.rs:297
ot-engine-server::gpu_glue::SampledCard  I  struct  engine/crates/ot-engine-server/src/gpu_glue.rs:162
ot-engine-server::gpu_glue::sampler_over  I  fn  engine/crates/ot-engine-server/src/gpu_glue.rs:175
ot-engine-server::grpc::CONCURRENCY_PER_CONNECTION  I  const  engine/crates/ot-engine-server/src/grpc/mod.rs:41
ot-engine-server::grpc::GrpcParts  I  struct  engine/crates/ot-engine-server/src/grpc/mod.rs:52
ot-engine-server::grpc::KEEPALIVE_INTERVAL  I  const  engine/crates/ot-engine-server/src/grpc/mod.rs:45
ot-engine-server::grpc::KEEPALIVE_TIMEOUT  I  const  engine/crates/ot-engine-server/src/grpc/mod.rs:47
ot-engine-server::grpc::MAX_CONCURRENT_STREAMS  I  const  engine/crates/ot-engine-server/src/grpc/mod.rs:43
ot-engine-server::grpc::TCP_KEEPALIVE  I  const  engine/crates/ot-engine-server/src/grpc/mod.rs:49
ot-engine-server::grpc::admin_models::model_of  I  fn  engine/crates/ot-engine-server/src/grpc/admin_models.rs:25
ot-engine-server::grpc::admin_models::set_precision  I  fn  engine/crates/ot-engine-server/src/grpc/admin_models.rs:191
ot-engine-server::grpc::auth::RequireSecret  I  struct  engine/crates/ot-engine-server/src/grpc/auth.rs:11
ot-engine-server::grpc::convert::DEFAULT_DEADLINE  I  const  engine/crates/ot-engine-server/src/grpc/convert.rs:18
ot-engine-server::grpc::convert::job_spec  I  fn  engine/crates/ot-engine-server/src/grpc/convert.rs:61
ot-engine-server::grpc::convert::progress_stage  I  fn  engine/crates/ot-engine-server/src/grpc/convert.rs:81
ot-engine-server::grpc::convert::result_events  I  fn  engine/crates/ot-engine-server/src/grpc/convert.rs:122
ot-engine-server::grpc::convert::uuid_field  I  fn  engine/crates/ot-engine-server/src/grpc/convert.rs:29
ot-engine-server::grpc::convert::wire_events  I  fn  engine/crates/ot-engine-server/src/grpc/convert.rs:144
ot-engine-server::grpc::convert::wire_gender  I  fn  engine/crates/ot-engine-server/src/grpc/convert.rs:172
ot-engine-server::grpc::embed::EmbedService  I  struct  engine/crates/ot-engine-server/src/grpc/embed.rs:27
ot-engine-server::grpc::file_stream::Chunked  I  trait  engine/crates/ot-engine-server/src/grpc/file_stream.rs:15
ot-engine-server::grpc::file_stream::FileStream  I  type  engine/crates/ot-engine-server/src/grpc/file_stream.rs:77
ot-engine-server::grpc::file_stream::file_stream  I  fn  engine/crates/ot-engine-server/src/grpc/file_stream.rs:88
ot-engine-server::grpc::jobs::GetEvents  I  type  engine/crates/ot-engine-server/src/grpc/jobs.rs:20
ot-engine-server::grpc::jobs::MAX_HOLDINGS_REFS  I  const  engine/crates/ot-engine-server/src/grpc/jobs.rs:23
ot-engine-server::grpc::jobs::SubmitEvents  I  type  engine/crates/ot-engine-server/src/grpc/jobs.rs:18
ot-engine-server::grpc::media::MediaGrpc  I  struct  engine/crates/ot-engine-server/src/grpc/media.rs:84
ot-engine-server::grpc::media::Parts  I  struct  engine/crates/ot-engine-server/src/grpc/media.rs:52
ot-engine-server::grpc::status::DOMAIN  I  const  engine/crates/ot-engine-server/src/grpc/status.rs:18
ot-engine-server::grpc::status::status_with_reason  I  fn  engine/crates/ot-engine-server/src/grpc/status.rs:73
ot-engine-server::grpc::status::to_job_error  I  fn  engine/crates/ot-engine-server/src/grpc/status.rs:99
ot-engine-server::grpc::status::to_status  I  fn  engine/crates/ot-engine-server/src/grpc/status.rs:93
ot-engine-server::grpc::text::TextGrpc  I  struct  engine/crates/ot-engine-server/src/grpc/text.rs:26
ot-engine-server::grpc::text::text_status  I  fn  engine/crates/ot-engine-server/src/grpc/text.rs:47
ot-engine-server::healthcheck::CheckError  I  enum  engine/crates/ot-engine-server/src/healthcheck.rs:24
ot-engine-server::healthcheck::TIMEOUT  I  const  engine/crates/ot-engine-server/src/healthcheck.rs:20
ot-engine-server::healthcheck::loopback  I  fn  engine/crates/ot-engine-server/src/healthcheck.rs:47
ot-engine-server::http::CONCURRENCY  I  const  engine/crates/ot-engine-server/src/http.rs:95
ot-engine-server::http::REQUEST_TIMEOUT  I  const  engine/crates/ot-engine-server/src/http.rs:93
ot-engine-server::http::X_PRIORITY  I  const  engine/crates/ot-engine-server/src/http.rs:64
ot-engine-server::http::class_of_value  I  fn  engine/crates/ot-engine-server/src/http.rs:71
ot-engine-server::http::not_ready_reason  I  fn  engine/crates/ot-engine-server/src/http.rs:135
ot-engine-server::http::openai::formats::Seg  I  struct  engine/crates/ot-engine-server/src/http/openai/formats.rs:99
ot-engine-server::http::openai::formats::full_text  I  fn  engine/crates/ot-engine-server/src/http/openai/formats.rs:154
ot-engine-server::http::openai::models::Listed  I  struct  engine/crates/ot-engine-server/src/http/openai/models.rs:26
ot-engine-server::http::openai::transcriptions::DEFAULT_ALIAS  I  const  engine/crates/ot-engine-server/src/http/openai/transcriptions.rs:45
ot-engine-server::http::playback::SWEEP_INTERVAL  I  const  engine/crates/ot-engine-server/src/http/playback.rs:49
ot-engine-server::image_tiers::ImageFamily  I  enum  engine/crates/ot-engine-server/src/image_tiers.rs:16
ot-engine-server::image_tiers::ImageFamily::BUILT  I  const  engine/crates/ot-engine-server/src/image_tiers.rs:32
ot-engine-server::image_tiers::check_built  I  fn  engine/crates/ot-engine-server/src/image_tiers.rs:95
ot-engine-server::image_tiers::image_for  I  fn  engine/crates/ot-engine-server/src/image_tiers.rs:62
ot-engine-server::ingest::JobPcm  I  trait  engine/crates/ot-engine-server/src/ingest/mod.rs:25
ot-engine-server::ingest::PcmTap  I  type  engine/crates/ot-engine-server/src/ingest/mod.rs:32
ot-engine-server::ingest::audio::AudioIngest::ensure_verified  I  fn  engine/crates/ot-engine-server/src/ingest/audio.rs:261
ot-engine-server::ingest::audio::AudioIngest::open_scratch_part  I  fn  engine/crates/ot-engine-server/src/ingest/audio.rs:186
ot-engine-server::ingest::f32le_samples  I  fn  engine/crates/ot-engine-server/src/ingest/mod.rs:93
ot-engine-server::jobs::ASR_FEATURES  I  const  engine/crates/ot-engine-server/src/jobs/mod.rs:36
ot-engine-server::jobs::AsrPart  I  struct  engine/crates/ot-engine-server/src/jobs/mod.rs:64
ot-engine-server::jobs::DiarPart  I  struct  engine/crates/ot-engine-server/src/jobs/mod.rs:39
ot-engine-server::jobs::JobParts  I  struct  engine/crates/ot-engine-server/src/jobs/mod.rs:86
ot-engine-server::jobs::assemble::AssembleStage  I  struct  engine/crates/ot-engine-server/src/jobs/assemble.rs:21
ot-engine-server::jobs::assigned::to_assembly  I  fn  engine/crates/ot-engine-server/src/jobs/assigned.rs:136
ot-engine-server::jobs::assigned::without_fillers  I  fn  engine/crates/ot-engine-server/src/jobs/assigned.rs:199
ot-engine-server::jobs::request::DEFAULT_OVERLAP_MIN_S  I  const  engine/crates/ot-engine-server/src/jobs/request.rs:21
ot-engine-server::jobs::request::DiarAsk  I  struct  engine/crates/ot-engine-server/src/jobs/request.rs:24
ot-engine-server::jobs::request::RequestStage  I  struct  engine/crates/ot-engine-server/src/jobs/request.rs:77
ot-engine-server::jobs::work::Diarized  I  struct  engine/crates/ot-engine-server/src/jobs/work.rs:26
ot-engine-server::jobs::work::WorkStage  I  struct  engine/crates/ot-engine-server/src/jobs/work.rs:70
ot-engine-server::jobs::work::Worked  I  struct  engine/crates/ot-engine-server/src/jobs/work.rs:45
ot-engine-server::live_asr::LiveAsrDeps  I  struct  engine/crates/ot-engine-server/src/live_asr.rs:54
ot-engine-server::live_capacity::announce  I  fn  engine/crates/ot-engine-server/src/live_capacity.rs:28
ot-engine-server::live_capacity::warning  I  fn  engine/crates/ot-engine-server/src/live_capacity.rs:14
ot-engine-server::live_stream::READY_LEAD_SAMPLES  I  const  engine/crates/ot-engine-server/src/live_stream.rs:112
ot-engine-server::live_stream::StreamingSettings::for_lookahead  I  fn  engine/crates/ot-engine-server/src/live_stream.rs:84
ot-engine-server::live_stream::registry::RegistryStreaming  I  struct  engine/crates/ot-engine-server/src/live_stream/registry.rs:90
ot-engine-server::media::ALIGN_FEATURE  I  const  engine/crates/ot-engine-server/src/media.rs:33
ot-engine-server::mirror::Boot  I  struct  engine/crates/ot-engine-server/src/mirror/mod.rs:183
ot-engine-server::mirror::Boot::publish_in_background  I  fn  engine/crates/ot-engine-server/src/mirror/mod.rs:199
ot-engine-server::mirror::boot  I  fn  engine/crates/ot-engine-server/src/mirror/mod.rs:229
ot-engine-server::mirror::kernel_cache::INDEX  I  const  engine/crates/ot-engine-server/src/mirror/kernel_cache.rs:24
ot-engine-server::mirror::kernel_cache::INDEX_SCHEMA  I  const  engine/crates/ot-engine-server/src/mirror/kernel_cache.rs:22
ot-engine-server::mirror::models::ModelsSync  I  struct  engine/crates/ot-engine-server/src/mirror/models.rs:14
ot-engine-server::models::ModelsError  I  enum  engine/crates/ot-engine-server/src/models/mod.rs:36
ot-engine-server::models::ModelsError::not_accepted  I  fn  engine/crates/ot-engine-server/src/models/mod.rs:131
ot-engine-server::models::acceptance::Acceptance  I  struct  engine/crates/ot-engine-server/src/models/acceptance.rs:37
ot-engine-server::models::acceptance::LOG_DIR  I  const  engine/crates/ot-engine-server/src/models/acceptance.rs:26
ot-engine-server::models::acceptance::LOG_FILE  I  const  engine/crates/ot-engine-server/src/models/acceptance.rs:28
ot-engine-server::models::acceptance::ModelSet::licence_path  I  fn  engine/crates/ot-engine-server/src/models/acceptance.rs:100
ot-engine-server::models::acceptance::ModelSet::licence_version  I  fn  engine/crates/ot-engine-server/src/models/acceptance.rs:81
ot-engine-server::models::acceptance::TOKEN_HEX  I  const  engine/crates/ot-engine-server/src/models/acceptance.rs:32
ot-engine-server::models::acceptance::is_accepted  I  fn  engine/crates/ot-engine-server/src/models/acceptance.rs:233
ot-engine-server::models::convert::pickle_to_safetensors  I  fn  engine/crates/ot-engine-server/src/models/convert.rs:251
ot-engine-server::models::export::export_provisioned  I  fn  engine/crates/ot-engine-server/src/models/export.rs:172
ot-engine-server::models::export::is_exported  I  fn  engine/crates/ot-engine-server/src/models/export.rs:229
ot-engine-server::models::export::native_set  I  fn  engine/crates/ot-engine-server/src/models/export.rs:36
ot-engine-server::models::install::precision::Installer::precision_pending  I  fn  engine/crates/ot-engine-server/src/models/install/precision.rs:84
ot-engine-server::models::install::precision::Installer::precisions  I  fn  engine/crates/ot-engine-server/src/models/install/precision.rs:47
ot-engine-server::models::install::precision::Installer::start_precision  I  fn  engine/crates/ot-engine-server/src/models/install/precision.rs:105
ot-engine-server::models::install::precision::Installer::with_served  I  fn  engine/crates/ot-engine-server/src/models/install/precision.rs:39
ot-engine-server::models::manifest::ConvertedFile  I  struct  engine/crates/ot-engine-server/src/models/manifest.rs:79
ot-engine-server::models::manifest::ModelSet  I  struct  engine/crates/ot-engine-server/src/models/manifest.rs:43
ot-engine-server::models::manifest::PICKLE_TO_SAFETENSORS  I  const  engine/crates/ot-engine-server/src/models/manifest.rs:93
ot-engine-server::models::manifest::ZIP_MEMBER  I  const  engine/crates/ot-engine-server/src/models/manifest.rs:97
ot-engine-server::models::manifest::convert_command  I  fn  engine/crates/ot-engine-server/src/models/manifest.rs:101
ot-engine-server::models::nemo::STREAMING_VOCAB  I  const  engine/crates/ot-engine-server/src/models/nemo.rs:60
ot-engine-server::models::nemo::STREAMING_WEIGHTS  I  const  engine/crates/ot-engine-server/src/models/nemo.rs:58
ot-engine-server::models::nemo::TDT_VOCAB  I  const  engine/crates/ot-engine-server/src/models/nemo.rs:64
ot-engine-server::models::nemo::TDT_WEIGHTS  I  const  engine/crates/ot-engine-server/src/models/nemo.rs:62
ot-engine-server::models::nemo::streaming_vocab  I  fn  engine/crates/ot-engine-server/src/models/nemo.rs:366
ot-engine-server::models::nemo::streaming_weights  I  fn  engine/crates/ot-engine-server/src/models/nemo.rs:423
ot-engine-server::models::nemo::tdt_vocab  I  fn  engine/crates/ot-engine-server/src/models/nemo.rs:383
ot-engine-server::models::nemo::tdt_weights  I  fn  engine/crates/ot-engine-server/src/models/nemo.rs:442
ot-engine-server::models::precision::Lane::precisions  I  fn  engine/crates/ot-engine-server/src/models/precision.rs:68
ot-engine-server::models::precision::StartedAt  I  struct  engine/crates/ot-engine-server/src/models/precision.rs:82
ot-engine-server::models::provision::GENDER_SET  I  const  engine/crates/ot-engine-server/src/models/provision.rs:379
ot-engine-server::models::provision::Marker  I  struct  engine/crates/ot-engine-server/src/models/provision.rs:30
ot-engine-server::models::provision::SERVED_SET  I  const  engine/crates/ot-engine-server/src/models/provision.rs:377
ot-engine-server::models::provision::file_digest  I  fn  engine/crates/ot-engine-server/src/models/provision.rs:98
ot-engine-server::models::provision::file_matches  I  fn  engine/crates/ot-engine-server/src/models/provision.rs:371
ot-engine-server::models::provision::read_marker  I  fn  engine/crates/ot-engine-server/src/models/provision.rs:119
ot-engine-server::models::provision::serve_status  I  fn  engine/crates/ot-engine-server/src/models/provision.rs:389
ot-engine-server::models::pull::DEFAULT_ENDPOINT  I  const  engine/crates/ot-engine-server/src/models/pull.rs:32
ot-engine-server::models::pull::Pulled  I  struct  engine/crates/ot-engine-server/src/models/pull.rs:86
ot-engine-server::models::pull::Watch  I  struct  engine/crates/ot-engine-server/src/models/pull.rs:62
ot-engine-server::models::pull::pull_licence  I  fn  engine/crates/ot-engine-server/src/models/pull.rs:160
ot-engine-server::models::pull::pull_watched  I  fn  engine/crates/ot-engine-server/src/models/pull.rs:134
ot-engine-server::oip::InferError  I  struct  engine/crates/ot-engine-server/src/oip/mod.rs:88
ot-engine-server::oip::InferError::not_found  I  fn  engine/crates/ot-engine-server/src/oip/mod.rs:125
ot-engine-server::oip::InferOutput  I  struct  engine/crates/ot-engine-server/src/oip/mod.rs:81
ot-engine-server::oip::InferRequest  I  struct  engine/crates/ot-engine-server/src/oip/mod.rs:54
ot-engine-server::oip::PLATFORM  I  const  engine/crates/ot-engine-server/src/oip/mod.rs:38
ot-engine-server::oip::Repository  I  struct  engine/crates/ot-engine-server/src/oip/mod.rs:155
ot-engine-server::oip::SERVER_NAME  I  const  engine/crates/ot-engine-server/src/oip/mod.rs:34
ot-engine-server::oip::TensorMeta  I  struct  engine/crates/ot-engine-server/src/oip/mod.rs:43
ot-engine-server::oip::embed::EmbedModel  I  struct  engine/crates/ot-engine-server/src/oip/embed.rs:26
ot-engine-server::oip::grpc::OipService  I  struct  engine/crates/ot-engine-server/src/oip/grpc.rs:23
ot-engine-server::oip::rest::model_router  I  fn  engine/crates/ot-engine-server/src/oip/rest.rs:52
ot-engine-server::oip::rest::open_router  I  fn  engine/crates/ot-engine-server/src/oip/rest.rs:42
ot-engine-server::oip::rest::parse_tail  I  fn  engine/crates/ot-engine-server/src/oip/rest.rs:125
ot-engine-server::oip::tensor::Datatype  I  enum  engine/crates/ot-engine-server/src/oip/tensor.rs:22
ot-engine-server::oip::tensor::data_from_contents  I  fn  engine/crates/ot-engine-server/src/oip/tensor.rs:308
ot-engine-server::oip::tensor::data_from_json  I  fn  engine/crates/ot-engine-server/src/oip/tensor.rs:229
ot-engine-server::oip::tensor::data_from_raw  I  fn  engine/crates/ot-engine-server/src/oip/tensor.rs:343
ot-engine-server::oip::tensor::data_to_contents  I  fn  engine/crates/ot-engine-server/src/oip/tensor.rs:419
ot-engine-server::oip::tensor::data_to_json  I  fn  engine/crates/ot-engine-server/src/oip/tensor.rs:280
ot-engine-server::playback_gpu::NVDEC_MODEL  I  const  engine/crates/ot-engine-server/src/playback_gpu.rs:22
ot-engine-server::playback_gpu::NVENC_MODEL  I  const  engine/crates/ot-engine-server/src/playback_gpu.rs:20
ot-engine-server::playback_metrics::PlaybackSink  I  struct  engine/crates/ot-engine-server/src/playback_metrics.rs:17
ot-engine-server::provenance::announce  I  fn  engine/crates/ot-engine-server/src/provenance.rs:123
ot-engine-server::provenance::warnings  I  fn  engine/crates/ot-engine-server/src/provenance.rs:98
ot-engine-server::registry_record::Advertiser  I  struct  engine/crates/ot-engine-server/src/registry_record.rs:202
ot-engine-server::registry_record::Advertiser::mark_draining  I  fn  engine/crates/ot-engine-server/src/registry_record.rs:314
ot-engine-server::registry_record::Advertiser::withdraw  I  fn  engine/crates/ot-engine-server/src/registry_record.rs:322
ot-engine-server::registry_record::RedisRecordStore  I  struct  engine/crates/ot-engine-server/src/registry_record.rs:56
ot-engine-server::role_health::RoleHealth  I  struct  engine/crates/ot-engine-server/src/role_health.rs:91
ot-engine-server::role_health::RoleHealth::verbose  I  fn  engine/crates/ot-engine-server/src/role_health.rs:182
ot-engine-server::role_health::RoleReport  I  struct  engine/crates/ot-engine-server/src/role_health.rs:76
ot-engine-server::role_health::RoleSet  I  struct  engine/crates/ot-engine-server/src/role_health.rs:38
ot-engine-server::secret::Secret::header_value  I  fn  engine/crates/ot-engine-server/src/secret.rs:89
ot-engine-server::secret::SecretError  I  enum  engine/crates/ot-engine-server/src/secret.rs:19
ot-engine-server::selftest::SelftestCtx  I  struct  engine/crates/ot-engine-server/src/selftest.rs:15
ot-engine-server::serve::Bound  I  struct  engine/crates/ot-engine-server/src/serve.rs:103
ot-engine-server::serve::CLOSE_GRACE  I  const  engine/crates/ot-engine-server/src/serve.rs:52
ot-engine-server::serve::ServeError  I  enum  engine/crates/ot-engine-server/src/serve.rs:56
ot-engine-server::serve::shutdown_signal  I  fn  engine/crates/ot-engine-server/src/serve.rs:638
ot-engine-server::settings::SettingsError  I  enum  engine/crates/ot-engine-server/src/settings.rs:22
ot-engine-server::speakers::cluster::ClusterService  I  struct  engine/crates/ot-engine-server/src/speakers/cluster.rs:46
ot-engine-server::speakers::cluster::MAX_COMPONENT  I  const  engine/crates/ot-engine-server/src/speakers/cluster.rs:34
ot-engine-server::speakers::cluster::MAX_CONCURRENT  I  const  engine/crates/ot-engine-server/src/speakers/cluster.rs:36
ot-engine-server::speakers::cluster::MAX_ID_BYTES  I  const  engine/crates/ot-engine-server/src/speakers/cluster.rs:38
ot-engine-server::speakers::cluster::MAX_VECTORS  I  const  engine/crates/ot-engine-server/src/speakers/cluster.rs:32
ot-engine-server::state::EngineInfo  I  struct  engine/crates/ot-engine-server/src/state.rs:74
ot-engine-server::state::Features::require  I  fn  engine/crates/ot-engine-server/src/state.rs:54
ot-engine-server::state::UnknownFeature  I  struct  engine/crates/ot-engine-server/src/state.rs:20
ot-engine-server::text::AdmittedAudio  I  struct  engine/crates/ot-engine-server/src/text.rs:39
ot-engine-server::text::native_backends  I  fn  engine/crates/ot-engine-server/src/text.rs:307
ot-engine-server::vram_table::CONTEXT_ROW  I  const  engine/crates/ot-engine-server/src/vram_table.rs:19
ot-engine-server::vram_table::precision_of  I  fn  engine/crates/ot-engine-server/src/vram_table.rs:37
ot-engine-text::backend::Classifier  I  trait  engine/crates/ot-engine-text/src/backend.rs:88
ot-engine-text::backend::Reranker  I  trait  engine/crates/ot-engine-text/src/backend.rs:100
ot-engine-text::fake::FakeLexical  I  struct  engine/crates/ot-engine-text/src/fake.rs:350
ot-engine-text::fake::FakeNer  I  struct  engine/crates/ot-engine-text/src/fake.rs:215
ot-engine-text::fake::FakePii  I  struct  engine/crates/ot-engine-text/src/fake.rs:263
ot-engine-text::fake::FakeReranker  I  struct  engine/crates/ot-engine-text/src/fake.rs:106
ot-engine-text::fake::FakeSentences  I  struct  engine/crates/ot-engine-text/src/fake.rs:313
ot-engine-text::fake::tiny::gliner_tokenizer_json  I  fn  engine/crates/ot-engine-text/src/fake/tiny.rs:113
ot-engine-text::gliner::EncodedText  I  struct  engine/crates/ot-engine-text/src/gliner.rs:81
ot-engine-text::gliner::GlinerError  I  enum  engine/crates/ot-engine-text/src/gliner.rs:40
ot-engine-text::gliner::SpanRunner  I  trait  engine/crates/ot-engine-text/src/gliner.rs:93
ot-engine-text::lane::NoAudio  I  struct  engine/crates/ot-engine-text/src/lane.rs:54
ot-engine-text::limits::MAX_CODE_POINTS  I  const  engine/crates/ot-engine-text/src/limits.rs:18
ot-engine-text::limits::MAX_DOCUMENT_CODE_POINTS  I  const  engine/crates/ot-engine-text/src/limits.rs:22
ot-engine-text::limits::MAX_WORDS  I  const  engine/crates/ot-engine-text/src/limits.rs:25
ot-engine-text::limits::check_documents  I  fn  engine/crates/ot-engine-text/src/limits.rs:66
ot-engine-text::limits::check_text  I  fn  engine/crates/ot-engine-text/src/limits.rs:47
ot-engine-text::limits::check_texts  I  fn  engine/crates/ot-engine-text/src/limits.rs:57
ot-engine-text::native::encoder::EncoderModel  I  struct  engine/crates/ot-engine-text/src/native/encoder.rs:326
ot-engine-text::native::encoder::NativeError  I  enum  engine/crates/ot-engine-text/src/native/encoder.rs:49
ot-engine-text::native::lexical::LEXICAL_REVISION  I  const  engine/crates/ot-engine-text/src/native/lexical/mod.rs:33
ot-engine-text::native::lexical::LexicalError  I  enum  engine/crates/ot-engine-text/src/native/lexical/mod.rs:94
ot-engine-text::native::placement::ARENA_MODEL  I  const  engine/crates/ot-engine-text/src/native/placement.rs:28
ot-engine-text::native::punkt::PUNKT_REVISION  I  const  engine/crates/ot-engine-text/src/native/punkt/mod.rs:25
ot-engine-text::native::roles::EncoderRole  I  struct  engine/crates/ot-engine-text/src/native/roles.rs:48
ot-engine-text::native::spacy::Threads  I  struct  engine/crates/ot-engine-text/src/native/spacy.rs:30
ot-engine-text::offsets::CodePointIndex  I  struct  engine/crates/ot-engine-text/src/offsets.rs:13
ot-engine-text::offsets::CodePointIndex::code_point  I  fn  engine/crates/ot-engine-text/src/offsets.rs:41
ot-engine-text::roles::MissingRoles  I  struct  engine/crates/ot-engine-text/src/roles.rs:95
ot-engine-text::tokenize::TokenizeError  I  enum  engine/crates/ot-engine-text/src/tokenize.rs:24
ot-engine-vad::frames::VadFrames::frame_range  N  fn  engine/crates/ot-engine-vad/src/frames.rs:84
ot-engine-vad::frames::VadFrames::scanned_samples  N  fn  engine/crates/ot-engine-vad/src/frames.rs:72
ot-engine-vad::silero::device::SileroGpu  I  struct  engine/crates/ot-engine-vad/src/silero/device.rs:289
ot-nn::kernels::conv::NORM_THREADS  I  const  engine/crates/ot-nn/src/kernels/conv.rs:21
ot-nn::kernels::deberta::DebertaRel  I  struct  engine/crates/ot-nn/src/kernels/deberta.rs:59
ot-nn::kernels::deberta::REL  I  const  engine/crates/ot-nn/src/kernels/deberta.rs:38
ot-nn::kernels::deberta::REL_F32  I  const  engine/crates/ot-nn/src/kernels/deberta.rs:41
ot-nn::kernels::deberta::RelTerms  I  type  engine/crates/ot-nn/src/kernels/deberta.rs:66
ot-nn::kernels::deberta::row_stride  I  fn  engine/crates/ot-nn/src/kernels/deberta.rs:52
ot-nn::kernels::leg::relattn::deberta_rel_rows  I  fn  engine/crates/ot-nn/src/kernels/leg/relattn.rs:101
ot-nn::kernels::leg::relattn::deberta_unfused_rows  I  fn  engine/crates/ot-nn/src/kernels/leg/relattn.rs:165
ot-nn::kernels::leg::relattn::relbias_rows  I  fn  engine/crates/ot-nn/src/kernels/leg/relattn.rs:24
ot-nn::kernels::lstm::LstmRecurrence  I  struct  engine/crates/ot-nn/src/kernels/lstm.rs:52
ot-nn::kernels::lstm::bilstm::BiLstm::scratch_with  I  fn  engine/crates/ot-nn/src/kernels/lstm/bilstm.rs:149
ot-nn::kernels::lstm::head::head_shared_bytes  I  fn  engine/crates/ot-nn/src/kernels/lstm/head.rs:30
ot-nn::kernels::lstm::schedule::Schedule  I  struct  engine/crates/ot-nn/src/kernels/lstm/schedule.rs:42
ot-nn::kernels::lstm::schedule::Schedule::state_words  I  fn  engine/crates/ot-nn/src/kernels/lstm/schedule.rs:161
ot-nn::kernels::lstm::schedule::TILE_HEIGHTS  I  const  engine/crates/ot-nn/src/kernels/lstm/schedule.rs:12
ot-nn::kernels::lstm::schedule::WeightsIn  I  enum  engine/crates/ot-nn/src/kernels/lstm/schedule.rs:16
ot-nn::kernels::lstm::schedule::WeightsIn::ORDER  I  const  engine/crates/ot-nn/src/kernels/lstm/schedule.rs:26
ot-nn::kernels::pool::POOL_THREADS  I  const  engine/crates/ot-nn/src/kernels/pool.rs:20
ot-nn::kernels::span::MarkerInputs  I  type  engine/crates/ot-nn/src/kernels/span.rs:25
ot-nn::kernels::span::SPAN_THREADS  I  const  engine/crates/ot-nn/src/kernels/span.rs:21
ot-nn::reference::attn::masked_with_bias  I  fn  engine/crates/ot-nn/src/reference/attn.rs:42
ot-nn::reference::conv::channel_stats_over  I  fn  engine/crates/ot-nn/src/reference/conv.rs:86
ot-nn::reference::deberta::p2c_index  I  fn  engine/crates/ot-nn/src/reference/deberta.rs:98
ot-nn::reference::relbias::MAX_DISTANCE  I  const  engine/crates/ot-nn/src/reference/relbias.rs:16
ot-pii::Analyzer::recognizer_names  N  fn  engine/crates/ot-pii/src/lib.rs:164
ot-pii::gliner::decode::DecodedSpan  I  struct  engine/crates/ot-pii/src/gliner/decode.rs:13
ot-pii::pipeline::NlpArtifacts::from_document  I  fn  engine/crates/ot-pii/src/pipeline.rs:53
ot-pii::remove_duplicates  I  fn  engine/crates/ot-pii/src/lib.rs:73
ot-spacy-nn::greedy::arg_max_if_valid  I  fn  engine/crates/ot-spacy-nn/src/greedy.rs:49
ot-spacy-nn::hash::murmurhash3_x86_128_uint64  I  fn  engine/crates/ot-spacy-nn/src/hash.rs:21
ot-spacy-nn::layers::gemm::matmul_nt  I  fn  engine/crates/ot-spacy-nn/src/layers/gemm.rs:14
ot-spacy-nn::layers::hashembed::HashEmbed  I  struct  engine/crates/ot-spacy-nn/src/layers/hashembed.rs:16
ot-spacy-nn::layers::hashembed::HashEmbed::from_node  I  fn  engine/crates/ot-spacy-nn/src/layers/hashembed.rs:27
ot-spacy-nn::layers::layernorm::LayerNorm::from_node  I  fn  engine/crates/ot-spacy-nn/src/layers/layernorm.rs:32
ot-spacy-nn::layers::linear::Linear::from_node  I  fn  engine/crates/ot-spacy-nn/src/layers/linear.rs:23
ot-spacy-nn::layers::linear::Linear::n_in  I  fn  engine/crates/ot-spacy-nn/src/layers/linear.rs:43
ot-spacy-nn::layers::linear::Linear::n_out  I  fn  engine/crates/ot-spacy-nn/src/layers/linear.rs:37
ot-spacy-nn::layers::maxout::Maxout  I  struct  engine/crates/ot-spacy-nn/src/layers/maxout.rs:12
ot-spacy-nn::layers::maxout::Maxout::from_node  I  fn  engine/crates/ot-spacy-nn/src/layers/maxout.rs:24
ot-spacy-nn::layers::maxout::Maxout::n_in  I  fn  engine/crates/ot-spacy-nn/src/layers/maxout.rs:41
ot-spacy-nn::layers::maxout::Maxout::n_out  I  fn  engine/crates/ot-spacy-nn/src/layers/maxout.rs:47
ot-spacy-nn::layers::window::seq2col  I  fn  engine/crates/ot-spacy-nn/src/layers/window.rs:9
ot-spacy-nn::moves::MoveClass  I  struct  engine/crates/ot-spacy-nn/src/moves.rs:16
ot-spacy-nn::moves::read_moves  I  fn  engine/crates/ot-spacy-nn/src/moves.rs:28
ot-spacy-nn::nonproj::Tree::set_children_from_heads  I  fn  engine/crates/ot-spacy-nn/src/nonproj.rs:46
ot-spacy-nn::parser_model::ParserModel::n_classes  I  fn  engine/crates/ot-spacy-nn/src/parser_model.rs:116
ot-spacy-nn::state::EntSpan  I  struct  engine/crates/ot-spacy-nn/src/state.rs:43
ot-spacy-nn::state::State::add_arc  I  fn  engine/crates/ot-spacy-nn/src/state.rs:306
ot-spacy-nn::state::State::arcs  I  fn  engine/crates/ot-spacy-nn/src/state.rs:342
ot-spacy-nn::state::State::buffer_length  I  fn  engine/crates/ot-spacy-nn/src/state.rs:186
ot-spacy-nn::state::State::cannot_sent_start  I  fn  engine/crates/ot-spacy-nn/src/state.rs:204
ot-spacy-nn::state::State::close_ent  I  fn  engine/crates/ot-spacy-nn/src/state.rs:362
ot-spacy-nn::state::State::entity_is_open  I  fn  engine/crates/ot-spacy-nn/src/state.rs:230
ot-spacy-nn::state::State::force_final  I  fn  engine/crates/ot-spacy-nn/src/state.rs:287
ot-spacy-nn::state::State::has_head  I  fn  engine/crates/ot-spacy-nn/src/state.rs:224
ot-spacy-nn::state::State::is_sent_start  I  fn  engine/crates/ot-spacy-nn/src/state.rs:210
ot-spacy-nn::state::State::is_unshiftable  I  fn  engine/crates/ot-spacy-nn/src/state.rs:252
ot-spacy-nn::state::State::last_ent  I  fn  engine/crates/ot-spacy-nn/src/state.rs:236
ot-spacy-nn::state::State::left_child  I  fn  engine/crates/ot-spacy-nn/src/state.rs:168
ot-spacy-nn::state::State::open_ent  I  fn  engine/crates/ot-spacy-nn/src/state.rs:353
ot-spacy-nn::state::State::right_child  I  fn  engine/crates/ot-spacy-nn/src/state.rs:174
ot-spacy-nn::state::State::set_reshiftable  I  fn  engine/crates/ot-spacy-nn/src/state.rs:261
ot-spacy-nn::state::State::set_sent_start  I  fn  engine/crates/ot-spacy-nn/src/state.rs:218
ot-spacy-nn::state::State::stack_depth  I  fn  engine/crates/ot-spacy-nn/src/state.rs:192
ot-spacy-nn::state::State::unshift  I  fn  engine/crates/ot-spacy-nn/src/state.rs:293
ot-spacy-nn::tagger::Tagger  I  struct  engine/crates/ot-spacy-nn/src/tagger.rs:13
ot-spacy-nn::thinc_bytes::Node::int_attr  I  fn  engine/crates/ot-spacy-nn/src/thinc_bytes.rs:85
ot-spacy-nn::thinc_bytes::Param  I  struct  engine/crates/ot-spacy-nn/src/thinc_bytes.rs:18
ot-spacy-nn::tok2vec::Tok2Vec  I  struct  engine/crates/ot-spacy-nn/src/tok2vec.rs:45
ot-spacy-nn::tok2vec::Tok2Vec::from_model  I  fn  engine/crates/ot-spacy-nn/src/tok2vec.rs:59
ot-spacy-nn::tok2vec::Tok2VecLayers  I  struct  engine/crates/ot-spacy-nn/src/tok2vec.rs:36
ot-spacy::annotation::Annotation  I  struct  engine/crates/ot-spacy/src/annotation.rs:6
ot-spacy::annotation::Annotation::morph_str  I  fn  engine/crates/ot-spacy/src/annotation.rs:26
ot-spacy::attribute_ruler::RuleAttrs  I  struct  engine/crates/ot-spacy/src/attribute_ruler.rs:36
ot-spacy::attribute_ruler::UNIVERSAL_POS  I  const  engine/crates/ot-spacy/src/attribute_ruler.rs:29
ot-spacy::config::Config::sections  I  fn  engine/crates/ot-spacy/src/config.rs:63
ot-spacy::language::PIPELINE  I  const  engine/crates/ot-spacy/src/language.rs:34
ot-spacy::language::token_features  I  fn  engine/crates/ot-spacy/src/language.rs:93
ot-spacy::lemmatizer::Lemmatizer::rule_lemmatize  I  fn  engine/crates/ot-spacy/src/lemmatizer.rs:89
ot-spacy::lemmatizer::is_base_form  I  fn  engine/crates/ot-spacy/src/lemmatizer.rs:157
ot-spacy::lexeme::Interned  I  struct  engine/crates/ot-spacy/src/lexeme.rs:21
ot-spacy::lexeme::Lexeme  I  struct  engine/crates/ot-spacy/src/lexeme.rs:39
ot-spacy::lexeme::like_num  I  fn  engine/crates/ot-spacy/src/lexeme.rs:153
ot-spacy::lexeme::word_shape  I  fn  engine/crates/ot-spacy/src/lexeme.rs:124
ot-spacy::matcher::TokenSpec  I  struct  engine/crates/ot-spacy/src/matcher.rs:112
ot-spacy::matcher::TokenView  I  struct  engine/crates/ot-spacy/src/matcher.rs:57
ot-spacy::matcher::parse_pattern  I  fn  engine/crates/ot-spacy/src/matcher.rs:178
ot-spacy::morphology::feats_to_dict  I  fn  engine/crates/ot-spacy/src/morphology.rs:28
ot-spacy::package::ComponentFiles  I  struct  engine/crates/ot-spacy/src/package.rs:91
ot-spacy::package::FileCheck  I  struct  engine/crates/ot-spacy/src/package.rs:102
ot-spacy::package::Meta  I  struct  engine/crates/ot-spacy/src/package.rs:33
ot-spacy::package::SpecialToken  I  struct  engine/crates/ot-spacy/src/package.rs:52
ot-spacy::package::TokenizerData  I  struct  engine/crates/ot-spacy/src/package.rs:61
ot-spacy::regex_compat::PyRegex  I  struct  engine/crates/ot-spacy/src/regex_compat.rs:51
ot-spacy::regex_compat::PyRegex::find_all  I  fn  engine/crates/ot-spacy/src/regex_compat.rs:127
ot-spacy::strings::HASH_SEED  I  const  engine/crates/ot-spacy/src/strings.rs:15
ot-spacy::strings::StringStore  I  struct  engine/crates/ot-spacy/src/strings.rs:56
ot-spacy::strings::symbol_count  N  fn  engine/crates/ot-spacy/src/strings.rs:50
ot-spacy::strings::symbol_id  I  fn  engine/crates/ot-spacy/src/strings.rs:24
ot-spacy::strings::symbol_name  I  fn  engine/crates/ot-spacy/src/strings.rs:42
ot-spacy::unicode::is_alpha  I  fn  engine/crates/ot-spacy/src/unicode.rs:37
ot-spacy::unicode::is_punct_char  I  fn  engine/crates/ot-spacy/src/unicode.rs:52
ot-spacy::unicode::is_upper  I  fn  engine/crates/ot-spacy/src/unicode.rs:47
ot-spacy::unicode::str_is_digit  I  fn  engine/crates/ot-spacy/src/unicode.rs:62
ot-spacy::unicode::str_is_space  I  fn  engine/crates/ot-spacy/src/unicode.rs:57
ot-whisper::align::dtw::negative_dtw_without_vertical  I  fn  engine/crates/ot-whisper/src/align/dtw.rs:110
ot-whisper::alignatt::AlignAttConfig::first_attend_frame  I  fn  engine/crates/ot-whisper/src/alignatt.rs:66
ot-whisper::alignatt::AlignAttError  I  enum  engine/crates/ot-whisper/src/alignatt.rs:106
ot-whisper::cuda::align::DeviceAligner  I  struct  engine/crates/ot-whisper/src/cuda/align.rs:64
ot-whisper::cuda::align::DeviceAligner::read_capture  I  fn  engine/crates/ot-whisper/src/cuda/align.rs:166
ot-whisper::cuda::align::capture_pitch  I  fn  engine/crates/ot-whisper/src/cuda/align.rs:38
ot-whisper::cuda::bias_form::ProbeProducts  I  struct  engine/crates/ot-whisper/src/cuda/bias_form.rs:87
ot-whisper::cuda::bias_form::probe_rows  I  fn  engine/crates/ot-whisper/src/cuda/bias_form.rs:53
ot-whisper::cuda::decoder::DeviceDecoder  I  struct  engine/crates/ot-whisper/src/cuda/decoder.rs:132
ot-whisper::cuda::decoder::StepBuffers  I  struct  engine/crates/ot-whisper/src/cuda/decoder.rs:79
ot-whisper::cuda::encoder::INT8_CHUNK_WINDOWS  I  const  engine/crates/ot-whisper/src/cuda/encoder.rs:47
ot-whisper::cuda::encoder::int8_scratch_lens  I  fn  engine/crates/ot-whisper/src/cuda/encoder.rs:61
ot-whisper::cuda::gemm::with_bias  I  fn  engine/crates/ot-whisper/src/cuda/gemm.rs:54
ot-whisper::cuda::gemm::without_bias  I  fn  engine/crates/ot-whisper/src/cuda/gemm.rs:66
ot-whisper::cuda::invariant::ProductKey  I  struct  engine/crates/ot-whisper/src/cuda/invariant.rs:52
ot-whisper::cuda::invariant::ProductKey::without_bias  I  fn  engine/crates/ot-whisper/src/cuda/invariant.rs:85
ot-whisper::cuda::invariant::choose_invariant  I  fn  engine/crates/ot-whisper/src/cuda/invariant.rs:122
ot-whisper::cuda::pass::PassBuffers  I  struct  engine/crates/ot-whisper/src/cuda/pass.rs:129
ot-whisper::cuda::record::GroupRecord  I  struct  engine/crates/ot-whisper/src/cuda/record.rs:92
ot-whisper::cuda::record::GroupRecord::unpack  I  fn  engine/crates/ot-whisper/src/cuda/record.rs:143
ot-whisper::cuda::record::StateRecord  I  struct  engine/crates/ot-whisper/src/cuda/record.rs:45
ot-whisper::cuda::record::StateRecord::unpack  I  fn  engine/crates/ot-whisper/src/cuda/record.rs:76
ot-whisper::cuda::record::UploadRecord  I  struct  engine/crates/ot-whisper/src/cuda/record.rs:157
ot-whisper::cuda::staging::words_mut  I  fn  engine/crates/ot-whisper/src/cuda/staging.rs:180
ot-whisper::cuda::state::LaneBuffers  I  struct  engine/crates/ot-whisper/src/cuda/state.rs:32
ot-whisper::cuda::state::LaneBuffers::read_group  I  fn  engine/crates/ot-whisper/src/cuda/state.rs:274
ot-whisper::cuda::state::LaneBuffers::read_group_bytes  I  fn  engine/crates/ot-whisper/src/cuda/state.rs:185
ot-whisper::cuda::state::LaneBuffers::read_state_bytes  I  fn  engine/crates/ot-whisper/src/cuda/state.rs:179
ot-whisper::cuda::state::LaneBuffers::upload_group  I  fn  engine/crates/ot-whisper/src/cuda/state.rs:195
ot-whisper::cuda::state::LaneBuffers::upload_group_bytes  I  fn  engine/crates/ot-whisper/src/cuda/state.rs:173
ot-whisper::cuda::state::pack_words  I  fn  engine/crates/ot-whisper/src/cuda/state.rs:81
ot-whisper::cuda::unfused::Planner  I  type  engine/crates/ot-whisper/src/cuda/unfused.rs:36
ot-whisper::cuda::unfused::UnfusedAttention  I  struct  engine/crates/ot-whisper/src/cuda/unfused.rs:43
ot-whisper::cuda::weights::DeviceWeights::has_int8  I  fn  engine/crates/ot-whisper/src/cuda/weights.rs:115
ot-whisper::cuda::weights::Int8Weight  I  struct  engine/crates/ot-whisper/src/cuda/weights.rs:55
ot-whisper::encoder::Gemm::flops  I  fn  engine/crates/ot-whisper/src/encoder.rs:40
ot-whisper::encoder::attention_flops  I  fn  engine/crates/ot-whisper/src/encoder.rs:107
ot-whisper::encoder::gemms  I  fn  engine/crates/ot-whisper/src/encoder.rs:48
ot-whisper::export::tokenizer::SnapshotTokenizer  I  struct  engine/crates/ot-whisper/src/export/tokenizer.rs:41
ot-whisper::kernels::dec::CacheMut  I  struct  engine/crates/ot-whisper/src/kernels/dec.rs:94
ot-whisper::kernels::dec::cross::capture_len  I  fn  engine/crates/ot-whisper/src/kernels/dec/cross.rs:157
ot-whisper::kernels::dec::gemv::MAX_ROWS  I  const  engine/crates/ot-whisper/src/kernels/dec/gemv.rs:14
ot-whisper::kernels::enc::ENC_ENTRIES  I  const  engine/crates/ot-whisper/src/kernels/enc.rs:14
ot-whisper::kernels::enc::EncoderGlue::add_pos  I  fn  engine/crates/ot-whisper/src/kernels/enc.rs:262
ot-whisper::kernels::enc::EncoderGlue::im2col1  I  fn  engine/crates/ot-whisper/src/kernels/enc.rs:166
ot-whisper::kernels::enc::EncoderGlue::im2col2  I  fn  engine/crates/ot-whisper/src/kernels/enc.rs:212
ot-whisper::kernels::enc::EncoderGlue::softmax_rows  I  fn  engine/crates/ot-whisper/src/kernels/enc.rs:134
ot-whisper::kernels::enc::EncoderGlue::xkv_pack  I  fn  engine/crates/ot-whisper/src/kernels/enc.rs:438
ot-whisper::kernels::enc::GELU_ENTRIES  I  const  engine/crates/ot-whisper/src/kernels/enc.rs:522
ot-whisper::kernels::enc::Im2col  I  struct  engine/crates/ot-whisper/src/kernels/enc.rs:45
ot-whisper::kernels::enc::LN_EPS  I  const  engine/crates/ot-whisper/src/kernels/enc.rs:41
ot-whisper::kernels::enc::Positions  I  struct  engine/crates/ot-whisper/src/kernels/enc.rs:79
ot-whisper::kernels::enc::XkvPack  I  struct  engine/crates/ot-whisper/src/kernels/enc.rs:68
ot-whisper::kernels::launch::ELEMENT_THREADS  I  const  engine/crates/ot-whisper/src/kernels/launch.rs:7
ot-whisper::kernels::launch::QUAD_BYTES  I  const  engine/crates/ot-whisper/src/kernels/launch.rs:49
ot-whisper::kernels::launch::check_quads  I  fn  engine/crates/ot-whisper/src/kernels/launch.rs:58
ot-whisper::kernels::leg::attn::unfused_rows  I  fn  engine/crates/ot-whisper/src/kernels/leg/attn.rs:100
ot-whisper::kernels::leg::dec::SelfInputs  I  struct  engine/crates/ot-whisper/src/kernels/leg/dec.rs:121
ot-whisper::kernels::leg::dec::own_history  I  fn  engine/crates/ot-whisper/src/kernels/leg/dec.rs:63
ot-whisper::kernels::leg::dec::shared_history  I  fn  engine/crates/ot-whisper/src/kernels/leg/dec.rs:73
ot-whisper::kernels::leg::enc::gelu_rows  I  fn  engine/crates/ot-whisper/src/kernels/leg/enc.rs:35
ot-whisper::kernels::leg::lane_image::LaneImage  I  struct  engine/crates/ot-whisper/src/kernels/leg/lane_image.rs:13
ot-whisper::kernels::leg::magnitudes  I  fn  engine/crates/ot-whisper/src/kernels/leg.rs:138
ot-whisper::kernels::mel::FrameBatch  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:111
ot-whisper::kernels::mel::MEL_THREADS  I  const  engine/crates/ot-whisper/src/kernels/mel.rs:26
ot-whisper::kernels::mel::MelFilters  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:152
ot-whisper::kernels::mel::MelKernels  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:200
ot-whisper::kernels::mel::MelKernels::power_mel_log  I  fn  engine/crates/ot-whisper/src/kernels/mel.rs:316
ot-whisper::kernels::mel::MelShape  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:142
ot-whisper::kernels::mel::MelTables  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:82
ot-whisper::kernels::mel::PlacedWindow  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:69
ot-whisper::kernels::mel::PowerInput  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:120
ot-whisper::kernels::mel::RANGE_THREADS  I  const  engine/crates/ot-whisper/src/kernels/mel.rs:28
ot-whisper::kernels::mel::RangeInput  I  struct  engine/crates/ot-whisper/src/kernels/mel.rs:131
ot-whisper::kernels::q8::DEQUANT  I  const  engine/crates/ot-whisper/src/kernels/q8.rs:17
ot-whisper::kernels::q8::Dequant  I  struct  engine/crates/ot-whisper/src/kernels/q8.rs:22
ot-whisper::kernels::q8::Q8Glue  I  struct  engine/crates/ot-whisper/src/kernels/q8.rs:33
ot-whisper::kernels::q8::Q8Glue::dequantize  I  fn  engine/crates/ot-whisper/src/kernels/q8.rs:121
ot-whisper::kernels::q8::Q8Glue::quantize_rows  I  fn  engine/crates/ot-whisper/src/kernels/q8.rs:71
ot-whisper::kernels::search::ALIGN_ENTRIES  I  const  engine/crates/ot-whisper/src/kernels/search.rs:33
ot-whisper::kernels::search::SEARCH_ENTRIES  I  const  engine/crates/ot-whisper/src/kernels/search.rs:30
ot-whisper::kernels::search::SearchBuffers  I  struct  engine/crates/ot-whisper/src/kernels/search.rs:129
ot-whisper::kernels::search::SearchGeometry  I  struct  engine/crates/ot-whisper/src/kernels/search.rs:46
ot-whisper::kernels::search::SearchLane  I  struct  engine/crates/ot-whisper/src/kernels/search.rs:100
ot-whisper::kernels::search::SearchRules  I  struct  engine/crates/ot-whisper/src/kernels/search.rs:109
ot-whisper::kernels::search::align::AlignBatch  I  struct  engine/crates/ot-whisper/src/kernels/search/align.rs:46
ot-whisper::kernels::search::align::AlignGeometry  I  struct  engine/crates/ot-whisper/src/kernels/search/align.rs:32
ot-whisper::kernels::search::align::AlignKernels  I  struct  engine/crates/ot-whisper/src/kernels/search/align.rs:105
ot-whisper::kernels::search::align::PlacedItem  I  struct  engine/crates/ot-whisper/src/kernels/search/align.rs:59
ot-whisper::kernels::search::step::ForcedGeometry  I  struct  engine/crates/ot-whisper/src/kernels/search/step.rs:475
ot-whisper::kernels::search::step::ForcedRows  I  struct  engine/crates/ot-whisper/src/kernels/search/step.rs:460
ot-whisper::kernels::search::step::SearchKernels  I  struct  engine/crates/ot-whisper/src/kernels/search/step.rs:35
ot-whisper::kernels::search::step::SearchKernels::beam_apply  I  fn  engine/crates/ot-whisper/src/kernels/search/step.rs:308
ot-whisper::lane::admit::GroupCtl  I  struct  engine/crates/ot-whisper/src/lane/admit.rs:96
ot-whisper::lane::admit::GroupCtl::beam_params  I  fn  engine/crates/ot-whisper/src/lane/admit.rs:207
ot-whisper::lane::admit::GroupCtl::from_plan  I  fn  engine/crates/ot-whisper/src/lane/admit.rs:131
ot-whisper::lane::admit::GroupCtl::row_rule  I  fn  engine/crates/ot-whisper/src/lane/admit.rs:221
ot-whisper::lane::admit::check_fit  I  fn  engine/crates/ot-whisper/src/lane/admit.rs:250
ot-whisper::lane::align::PassGeometry  I  struct  engine/crates/ot-whisper/src/lane/align.rs:94
ot-whisper::lane::align::PassPlan  I  struct  engine/crates/ot-whisper/src/lane/align.rs:122
ot-whisper::lane::align::live_chunks  I  fn  engine/crates/ot-whisper/src/lane/align.rs:174
ot-whisper::lane::align::plan_passes  I  fn  engine/crates/ot-whisper/src/lane/align.rs:143
ot-whisper::lane::check::group_result  I  fn  engine/crates/ot-whisper/src/lane/check.rs:30
ot-whisper::lane::check::soonest_finish  I  fn  engine/crates/ot-whisper/src/lane/check.rs:14
ot-whisper::lane::check::step_bound  I  fn  engine/crates/ot-whisper/src/lane/check.rs:21
ot-whisper::lane::device::AlignWindow  I  struct  engine/crates/ot-whisper/src/lane/device.rs:46
ot-whisper::lane::device::GroupReadback  I  struct  engine/crates/ot-whisper/src/lane/device.rs:119
ot-whisper::lane::device::GroupStart  I  struct  engine/crates/ot-whisper/src/lane/device.rs:27
ot-whisper::lane::device::GroupWrite  I  enum  engine/crates/ot-whisper/src/lane/device.rs:59
ot-whisper::lane::device::LaneMirror  I  struct  engine/crates/ot-whisper/src/lane/device.rs:96
ot-whisper::lane::host::HostLane::arrays  I  fn  engine/crates/ot-whisper/src/lane/host/mod.rs:192
ot-whisper::lane::host::LaneArrays  I  struct  engine/crates/ot-whisper/src/lane/host/mod.rs:34
ot-whisper::lane::host::search::group_step  I  fn  engine/crates/ot-whisper/src/lane/host/search.rs:27
ot-whisper::lane::host::stepper::RowOut  I  struct  engine/crates/ot-whisper/src/lane/host/stepper.rs:111
ot-whisper::lane::state::ALIGN  I  const  engine/crates/ot-whisper/src/lane/state.rs:21
ot-whisper::lane::state::Elem  I  enum  engine/crates/ot-whisper/src/lane/state.rs:99
ot-whisper::lane::state::LaneLayout  I  struct  engine/crates/ot-whisper/src/lane/state.rs:271
ot-whisper::lane::state::LaneShape::finished_slots  I  fn  engine/crates/ot-whisper/src/lane/state.rs:198
ot-whisper::lane::state::LaneShape::span_of  I  fn  engine/crates/ot-whisper/src/lane/state.rs:239
ot-whisper::layout::DEC_LN_B  I  const  engine/crates/ot-whisper/src/layout.rs:87
ot-whisper::layout::DEC_LN_W  I  const  engine/crates/ot-whisper/src/layout.rs:85
ot-whisper::layout::DEC_POS  I  const  engine/crates/ot-whisper/src/layout.rs:83
ot-whisper::layout::ENC_POS  I  const  engine/crates/ot-whisper/src/layout.rs:75
ot-whisper::layout::XATTN_LN_B  I  const  engine/crates/ot-whisper/src/layout.rs:39
ot-whisper::layout::XATTN_LN_W  I  const  engine/crates/ot-whisper/src/layout.rs:37
ot-whisper::layout::XOUT_B  I  const  engine/crates/ot-whisper/src/layout.rs:51
ot-whisper::layout::XOUT_W  I  const  engine/crates/ot-whisper/src/layout.rs:49
ot-whisper::layout::XQ_B  I  const  engine/crates/ot-whisper/src/layout.rs:43
ot-whisper::layout::XQ_W  I  const  engine/crates/ot-whisper/src/layout.rs:41
ot-whisper::layout::int8_products  I  fn  engine/crates/ot-whisper/src/layout.rs:167
ot-whisper::manifest::Dims::decoder_head_dim  I  fn  engine/crates/ot-whisper/src/manifest.rs:98
ot-whisper::manifest::Dims::encoder_head_dim  N  fn  engine/crates/ot-whisper/src/manifest.rs:92
ot-whisper::mel::WindowFrames  I  struct  engine/crates/ot-whisper/src/mel.rs:90
ot-whisper::mel::bank::SparseMel  I  struct  engine/crates/ot-whisper/src/mel/bank.rs:82
ot-whisper::mel::bank::bin_power  I  fn  engine/crates/ot-whisper/src/mel/bank.rs:169
ot-whisper::mel::bank::dft_basis  I  fn  engine/crates/ot-whisper/src/mel/bank.rs:151
ot-whisper::mel::bank::mel_filters  I  fn  engine/crates/ot-whisper/src/mel/bank.rs:39
ot-whisper::mel::bank::twiddles  I  fn  engine/crates/ot-whisper/src/mel/bank.rs:22
ot-whisper::mel::check_mel_bins  I  fn  engine/crates/ot-whisper/src/mel.rs:157
ot-whisper::mel::device::DeviceMel::with_plans  I  fn  engine/crates/ot-whisper/src/mel/device.rs:97
ot-whisper::mel::device::MelScratch  I  struct  engine/crates/ot-whisper/src/mel/device.rs:70
ot-whisper::mel::tap_index  I  fn  engine/crates/ot-whisper/src/mel.rs:131
ot-whisper::parity::hypothesis::HYPOTHESIS_SCHEMA  I  const  engine/crates/ot-whisper/src/parity/hypothesis.rs:11
ot-whisper::parity::report::SCORE_SCHEMA  I  const  engine/crates/ot-whisper/src/parity/report.rs:10
ot-whisper::parity::tokens::TokenAgreement  I  struct  engine/crates/ot-whisper/src/parity/tokens.rs:7
ot-whisper::pipeline::preferred_take  I  fn  engine/crates/ot-whisper/src/pipeline/mod.rs:36
ot-whisper::quant::dequantize  I  fn  engine/crates/ot-whisper/src/quant.rs:62
ot-whisper::quant::quantize_row  I  fn  engine/crates/ot-whisper/src/quant.rs:23
ot-whisper::quant::quantize_rows  I  fn  engine/crates/ot-whisper/src/quant.rs:48
ot-whisper::reference::align::MEDIAN_WIDTH  I  const  engine/crates/ot-whisper/src/reference/align.rs:39
ot-whisper::reference::align::MEDIAN_WIDTHS  I  const  engine/crates/ot-whisper/src/reference/align.rs:42
ot-whisper::reference::enc::add_pos  I  fn  engine/crates/ot-whisper/src/reference/enc.rs:39
ot-whisper::reference::enc::im2col1  I  fn  engine/crates/ot-whisper/src/reference/enc.rs:24
ot-whisper::reference::enc::im2col2  I  fn  engine/crates/ot-whisper/src/reference/enc.rs:32
ot-whisper::reference::enc::xkv_pack  I  fn  engine/crates/ot-whisper/src/reference/enc.rs:76
ot-whisper::reference::mel::Power  I  struct  engine/crates/ot-whisper/src/reference/mel.rs:21
ot-whisper::reference::mel::log_energies  I  fn  engine/crates/ot-whisper/src/reference/mel.rs:63
ot-whisper::reference::model::Block  I  struct  engine/crates/ot-whisper/src/reference/model/mod.rs:48
ot-whisper::reference::model::decoder::CrossKv  I  struct  engine/crates/ot-whisper/src/reference/model/decoder.rs:15
ot-whisper::reference::model::decoder::DecoderCache  I  struct  engine/crates/ot-whisper/src/reference/model/decoder.rs:35
ot-whisper::reference::model::decoder::HostDecoder  I  struct  engine/crates/ot-whisper/src/reference/model/decoder.rs:239
ot-whisper::reference::model::decoder::HostDecoder::take_error  I  fn  engine/crates/ot-whisper/src/reference/model/decoder.rs:264
ot-whisper::reference::model::decoder::StepOutput  I  struct  engine/crates/ot-whisper/src/reference/model/decoder.rs:79
ot-whisper::reference::ops::LAYER_NORM_EPS  I  const  engine/crates/ot-whisper/src/reference/ops.rs:11
ot-whisper::reference::ops::im2col_conv1  I  fn  engine/crates/ot-whisper/src/reference/ops.rs:91
ot-whisper::reference::ops::im2col_conv2  I  fn  engine/crates/ot-whisper/src/reference/ops.rs:109
ot-whisper::reference::replay::replay_hist  I  fn  engine/crates/ot-whisper/src/reference/replay.rs:60
ot-whisper::reference::replay::row_step  I  fn  engine/crates/ot-whisper/src/reference/replay.rs:39
ot-whisper::reference::search::beam::BeamCounters  I  struct  engine/crates/ot-whisper/src/reference/search/beam.rs:93
ot-whisper::reference::search::beam::BeamStep  I  struct  engine/crates/ot-whisper/src/reference/search/beam.rs:105
ot-whisper::reference::search::beam::beam_step  I  fn  engine/crates/ot-whisper/src/reference/search/beam.rs:117
ot-whisper::reference::search::decode::PromptLayout  I  struct  engine/crates/ot-whisper/src/reference/search/decode.rs:86
ot-whisper::reference::search::greedy::RowRule  I  struct  engine/crates/ot-whisper/src/reference/search/greedy.rs:88
ot-whisper::search::hallucination::last_end  I  fn  engine/crates/ot-whisper/src/search/hallucination.rs:132
ot-whisper::search::options::MAX_TARGET_POSITIONS  I  const  engine/crates/ot-whisper/src/search/options.rs:24
ot-whisper::search::quality::Quality::needs_fallback  I  fn  engine/crates/ot-whisper/src/search/quality.rs:45
ot-whisper::search::quality::Quality::skip_as_silence  I  fn  engine/crates/ot-whisper/src/search/quality.rs:70
ot-whisper::search::segments::INPUT_STRIDE  I  const  engine/crates/ot-whisper/src/search/segments.rs:11
ot-whisper::search::segments::TIME_PRECISION  I  const  engine/crates/ot-whisper/src/search/segments.rs:9
ot-whisper::step::StepError  I  enum  engine/crates/ot-whisper/src/step.rs:26
ot-whisper::tune::TuneKey::BUILD  I  const  engine/crates/ot-whisper/src/tune.rs:61
ot-whisper::vocab::SpecialTokens::is_timestamp  I  fn  engine/crates/ot-whisper/src/vocab.rs:76
ot-whisper::vocab::VocabError  I  enum  engine/crates/ot-whisper/src/vocab.rs:11
ot-whisper::xkv::ELEMENT_BYTES  I  const  engine/crates/ot-whisper/src/xkv.rs:12
ot-whisper::xkv::XkvLayout::slot_bytes  I  fn  engine/crates/ot-whisper/src/xkv.rs:60
```
