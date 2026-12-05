# v0.8.0 milestone issue triage (2026-12-04)

> **[Cross-plan note 2026-12-04, optimization plan rev 2]** Superseded where the owner has ruled since this triage was written (see
> `v080_optimization_plan.md` §10–§11): #69 and #860 are **in scope** (Wave 4); #659 is **obsolete** (v3/v4
> removed, no rollback); #1315 is **moot** in v0.8.0; #1196 phase 2 is **in scope** as an engine stage (L3-A);
> #881 is **decided** (D3, D15); the roadmap's "rollback demonstrated" criterion is struck (D13). Open question 8
> below (torch consumers outside diarization) is decision D21 in the optimization plan. The rest of this file is
> unchanged.

Read-only triage of the 28 issues on milestone v0.8.0 (27 open, #845 closed). Sources: each issue body
and comment thread (`gh issue view <n> --comments`), `git log --grep`, the roadmap v0.8.0 section. The
owner's framing for this pass is "optimization processing": a fast, Rust-native, GPU-maximising
ASR + diarization hot path building on the diar-native / speakrs sidecar.

Roadmap v0.8.0 theme as written ("Native inference, and small GPUs"): remove PyTorch from the inference
path; exit criteria are a 4 GB card completing a full run, no reachable PyAnnote path in any deployment
shape, WER + word-timing parity for any replacement engine, no language regression, rollback of the
speaker-index migration demonstrated, measured eviction/concurrency defaults, image size and cold start
measured, live transcription in a real meeting, and the hardware-verification matrix closed or restated.
The roadmap and the "optimization processing" framing agree on the core (native ASR + diarization,
measurement, small GPUs); the roadmap additionally carries live ASR, the rollback exit criterion and the
hardware matrix.

## 1. Summary table

Size: S under 1 day, M 1-3 days, L about a week, XL multi-week. Hot path = touches the ASR / diarization /
audio-handoff processing path. Fit: KEEP, MOVE (out of v0.8.0), SPLIT.

| # | Title (short) | Theme | Size | Hot path | Deps | Blockers | Fit |
|---|---|---|---|---|---|---|---|
| 880 | score_asr_parity.py word-timing scorer | Measurement | S | indirect (gates it) | none | none | KEEP, wave 0 |
| 1180 | measure why diarization is 4-5x ASR under concurrency | Measurement | M | yes | #1171 helpful, #572 | needs idle GPU 2 + isolated stack; owner scope (see Q) | KEEP, wave 0 |
| 369 | calibrate eviction/concurrency from measurement | GPU mem/concurrency | M | yes | #1180/#511 data, #665 (closed) | GPU time; 12 GB card is GPU 1 | KEEP |
| 511 | low-VRAM tier (4 GB), hybrid mode first | GPU mem/concurrency | L | yes | #369, `unload_model()` no-op fix | no 4 GB card on host (simulate by cap) | KEEP |
| 1073 | host-RAM-aware concurrency; stop whole-file decode (step 2 open) | GPU mem/concurrency | L | yes | #776 / #572 may make moot | none (step 1 shipped, #1112) | KEEP (step 2 only) |
| 1171 | per-stage timing part 2 (persist, waterfall, RTF, bench CLI) | Measurement | M-L | yes (instruments it) | #1170 done | none | KEEP (core part), split dashboard |
| 880 -> 776 | see 776 | | | | | | |
| 776 | native Rust transcription sidecar (asr-native) | Native ASR engine | XL | yes | #880, #882 boundary decision, #366 P1-P2, #881 | owner decisions J1/J3/J5; crate boundary | KEEP, the centrepiece |
| 366 | NVIDIA NeMo (Parakeet/Canary) first-class local engine | Native ASR engine | XL | yes | #880, #776 (Phase 5 in-process NeMo retired if P0 passes) | decision on in-process NeMo vs ONNX sidecar | KEEP, SPLIT (P1-P2 are plumbing, can start now) |
| 572 | remove PyTorch/PyAnnote diarization once native has parity | Diarization / PyTorch removal | XL | yes | most sub-issues closed (see 3); diar-native#15 open; #511, #1315 | diar-native#15 D1/D2 (other repo) | KEEP |
| 1315 | embedding_consistency_repair downloads pyannote model at runtime | Diarization / PyTorch removal | S | no (background repair) | #572 | none | KEEP, quick fix now, retire with #572 |
| 1231 | Rust voiceprint extractor for lite | Diarization / PyTorch removal | L | partly (lite embedding step) | #572, diar-native `/embed_window` (shipped) | cosine-agreement corpus | KEEP |
| 659 | real rollback for v3->v4 speaker-index alias swap (+ fingerprint from #845) | Diarization / PyTorch removal | L | no | #572 sunset decision | owner: v3 sunset policy | KEEP (exit criterion) but not hot path |
| 845 | embedding-model fingerprint on speaker docs | search | n/a | no | duplicate of #659 section 5 | closed | already closed; remove from milestone |
| 881 | choose ONE streaming ASR runtime and an owner (#69) | Live ASR | S (decision) | no | #776 P0 | owner decision, licence check | KEEP as decision, wave 0 |
| 69 | live transcription + real-time speaker ID | Live ASR | XL | new streaming path | #881, #776, #366, #860 | no engine chosen; plan ships labels with no words | MOVE to v0.9.0 or re-title (see Q) |
| 860 | browser-side speaker segmentation + embedding (WASM/WebGPU) | Live ASR | XL | no (client) | #881, #69 | ORT-web WebGPU has no LSTM | MOVE with #69 |
| 883 | OpenAI-compatible BYO ASR provider | Native ASR engine (provider seam) | M | no (remote provider) | SSRF guard, #820 closed | none | KEEP optional / MOVE; independent |
| 1232 | pluggable embedding provider (outside OpenSearch) | Search / embeddings | L | no | overlaps #978 | engine choice (TEI vs Triton) | MOVE or MERGE into #978 |
| 978 | app-side embeddings, then multi-model serving | Search / embeddings | XL | no | #1232 overlap, #437/#659 lessons | none | MOVE (v0.10+), merge #1232 |
| 1076 | epic: web-search-grade results on OpenSearch | Search | XL | no | eval harness | none | MOVE |
| 274 | validate Blackwell base + torchaudio on real hardware | Testing / infra | S | no | hardware | no Blackwell card on host | KEEP only if hardware appears; fix stale dependabot ignore now |
| 713 | hardware matrix (arm64/Blackwell blocked, multi-GPU runnable) | Testing / infra | M | no | GPU 2 idle; Graviton host | arm64 + Blackwell rows genuinely blocked | KEEP (roadmap exit criterion), run runnable rows in wave 0 |
| 778 | pytest collection dominates backend suite | Testing / infra | M | no | #1099 related | none | KEEP optional, MOVE if no capacity |
| 779 | pay down 25 BACKLOG allowlist findings | Testing / infra | M | no | do after engine rewrite touches those tests | owner ruling on 5 unmarked exemptions | KEEP late (after rewrites) |
| 468 | CLA + branch protection | Security / governance | S | no | none | owner decision on CLA text; AGPL s13 scope | MOVE (misfiled) |
| 1213 | policy: chat prose/scopes after file deletion | Security / governance | S (policy) | no | #98 (v0.9.0) | owner policy decision | MOVE to v0.9.0 (misfiled) |
| 1196 | redaction does not apply to audio/video | Security / governance | M-L | no | none | owner scope decision | MOVE (misfiled) |
| 1393 | scoped, revocable service tokens (M2M) | Security / governance | L | no | none | none | MOVE (misfiled, feature) |

(Row "880 -> 776" is a pointer, not an issue; 28 issues are listed once each.)

## 2. Per-issue notes

**#880 scorer.** Goal: one ~200-line GPU-free scorer over AMI NXT words, emitting WER, word-timing p50 delta,
% within 200 ms and WSER as deterministic JSON. Done: nothing (closest is `scripts/diar-native-der-parity.py`,
copy its shape and its crop-the-reference trap note). Acceptance: runs on CPU, shifted-list test watched
failing, determinism test, #776's thresholds expressible. Prerequisite for #776 P0, #366 Phase 7 and #48.
S. Keep, first.

**#1180 diarization is 4-5x ASR under concurrency.** Data: diarization p50 120-210 s vs ASR 40-45 s on L4/A10G
fleet. Done: nothing since Oct 5; Nov 4 comment re-scoped it to a measurement (backend that served each run
via `diarization_runs_total{backend,reason}`, overlap with ASR, sidecar sub-stage timings at concurrency
1/2/4/N). The comment targeted v0.7.0 but it sits on v0.8.0. Acceptance: write-up and a decision on where
the fix belongs. Prerequisite for knowing whether #572's fallback rate or sidecar batching is the real cost.
Needs an isolated stack and GPU 2. M. Keep, wave 0. Hot path.

**#369 eviction/concurrency calibration.** Goal: replace `16_000` eviction threshold and `7000/4000`
concurrency constants with measured values. Done: formula pinned by tests (`0cca61797`, `9b382df28`); #665
co-residency bug fixed; a 2026-09-09 plan comment exists. Open: measurement on large-v3-turbo, 3080 Ti
batch-size 8. Roadmap exit criterion. M. Keep. Shares measurement runs with #511 and #1180; one GPU session.

**#511 4 GB tier.** Done: premise corrected 2026-09-12 (hybrid mode already is a low-VRAM tier; #665 fixed).
Open: measure hybrid at a 4 GB cap, redaction off GPU (config), small diar-native model set, real
load/unload sequencing. Blocker: `NativeSpeakerDiarizer.unload_model()` is a no-op, and no 4 GB card exists
(only cap simulation). Roadmap exit criterion #1. L. Keep. Hot path.

**#1073 host-RAM concurrency.** Step 1 (host-aware cap) shipped (#1112, plus #1181 admission). Open: step 2,
stop whole-file float32 decodes (`load_audio`, `load_full_audio_np`), bound RSS per task by window not file
length. Load tests show 16 GB hosts OOM at 4 concurrent tasks on 60+ min files. Note #661 (collapse audio
handoff, closed in v0.5.0) already removed some copies; re-measure before designing. Natural fit for the
native sidecar (mmap WAV). L. Keep step 2, hot path.

**#1171 stage timing part 2.** #1170 shipped the TIMING log line and the Prometheus metrics. Remaining: persisted
stage record table (Alembic), waterfall view, CPU-seconds and device labels, realtime factor, benchmark CLI,
Grafana dashboard, instrument rediarize. Nothing depends on it, but it is the best home for the benchmark
CLI the milestone needs. Recommend splitting: persisted records + benchmark CLI + RTF in v0.8.0; waterfall UI
and Grafana can slip. M-L. Keep (trimmed).

**#776 native transcription sidecar.** Scoping ticket plus a full plan in comments (second server binary in
the diar-native workspace, second compose service `asr-native`, ONNX Parakeet TDT v3 via `ort`, phases P0
measure, P1 #366 plumbing, P2 backend axis, P3 asr-native). Added blocking acceptance criterion (audit
2026-09-12): decide and record the `asr-core` / `diar-core` shared-crate boundary and where the five
post-processing stages sit BEFORE building (the port itself stays on #882, v1.0.0). Acceptance (investigation):
baseline, prototype end to end, WER + word-timing vs current engine, language-coverage answer, go/no-go.
Open judgment calls J1 (topology), J3 (own ONNX export vs third party), J5 (ort vs sherpa-onnx vs
NeMo-Speech.cpp), J7, J14. No code landed. Biggest risk: word-timing fidelity and language coverage
(Whisper claims 100+ languages; Parakeet v3 covers 25 European). XL. Keep, centrepiece.

**#366 NeMo / Parakeet.** Plan gist exists; defects it fixes along the way (per-file model override silently
dropped, three disagreeing model lists, privilege-gate mismatch, 270 lines of dead backend abstraction).
Phases 1-4 (catalog single source of truth, per-file override, picker UI in 12 locales) are plumbing that
#776 P1 reuses; Phase 5 (in-process NeMo) is slated for retirement if #776 P0 passes, which would put
PyTorch/NeMo back on the table, so this decision matters for the "no PyTorch" goal. Phase 7 needs #880. XL.
Keep, split: P1-P2 start any time, engine phases follow #776 P0.

**#572 PyAnnote removal.** The body is superseded by the 2026-09-01 roadmap comment: of the sub-issues
#654-#663, #669-#672, all are CLOSED (v0.5.0). Remaining prerequisites: diar-native#15 (OPEN; D1 speaker-count
constraints, D2 backpressure, path containment, OOM/arena, transport), the fallback removal itself (the
`engine.diarizer_require_sidecar` switch is built and default-off), #1315, and decisions on min/max speaker
range surfaces (Oct 10-11 comments; cloud providers and pyannote.ai still use it). Part II comment: deleting
PyAnnote alone buys under 100 MB and about 2 s per process; the real image win is plain onnxruntime (-326 MB),
`torch==+cpu` (about -3 GB, trap: Whisper device detection reads `torch.cuda.is_available()`, split it to
NVML/ctranslate2 first), and moving model provisioning off the backend image (the only way `pyannote.audio`
leaves both requirement files). Other torch users: sentence-transformers, toxicity classifier, GLiNER.
Roadmap criterion: no PyAnnote path reachable in gpu-scale, gpu-split, lite. XL. Keep. Hot path.

**#1315 embedding_consistency_repair runtime download.** Bug: with native default and an offline cache the repair
task tries a Hub download and logs ERROR. Fix now: skip with INFO when the model is absent; retire with
#572. No user impact. S. Keep (quick win, not hot path).

**#1231 Rust voiceprint extractor for lite.** Replace the CPU embedding task behind one narrow interface
(audio path + turns in, per-speaker 256-d vectors out). Diar-native `/embed_window` already measured 0.9999997
cosine vs PyAnnote on 134 AMI windows (#571), so the mechanism exists; the lite image still carries
`pyannote.audio` for this. Acceptance: real-corpus cosine agreement with stated threshold, lite image free of
torch family, contract test on both implementations, then delete the Python path. L. Keep; couples to #572
S3 (provisioning).

**#659 speaker-index rollback.** Docs that falsely promised rollback are fixed (`dec522bc0`); the capability is
absent (`swap_speaker_alias` only swaps forward). Plan comment: a bare swap is undone within 30 s, so rollback
needs state, a detector and a closing window. Absorbs #845 (fingerprint) as section 5. Roadmap exit
criterion ("can be rolled back, demonstrated"). Not hot path. L. Keep, but is correctness work, not
optimisation; still needed for #572 to be safely shippable. Owner decision on v3 sunset.

**#845 fingerprint.** CLOSED as duplicate of #659 section 5. No action except removing from the milestone view.

**#881 choose the streaming ASR runtime.** Decision issue. Finding: sherpa-onnx already ships streaming NeMo
FastConformer and Nemotron models (correcting a false premise in #776 section 8). As planned, v0.8.0 would
ship live speaker labels with no words. Options: sherpa-onnx ONNX, GGUF NeMo-Speech.cpp, Python stopgap
(chunked faster-whisper + LocalAgreement-2). Licence is a veto, check first. Audit recommendation A3: move
#69's transcription half to v0.9.0. Milestone half deliberately undecided. S. Keep as decision, wave 0.

**#69 live transcription + real-time speaker ID.** Long history (OpenCompanion split, then reversed; several
plan gists; plan only, nothing implemented). Needs a streaming engine (#881), real-time embedding matching,
WebSocket orchestration, new streaming route that #776 explicitly puts out of v0.8.0. Roadmap exit criterion
"holds up under a real meeting" still lists it. It does not optimise the batch hot path; it adds a new one.
XL. Recommend MOVE to v0.9.0 (or re-title to labels-only if the owner insists on v0.8.0).

**#860 browser-side segmentation + embedding.** Phase 2 of #69. Gated on #881 (not directly on #69). ORT-web
WebGPU lacks LSTM, so the client embedding model is not free to choose. XL. MOVE with #69.

**#883 OpenAI-compatible BYO ASR provider.** Add `base_url` to the existing `OpenAIASRProvider` and an
`openai_compatible` factory entry; base_url required; SSRF guard with a test that watches it refuse a
private-range URL; #820 is closed. Explicitly independent of #776/#366. Not a local engine, not hot path,
but it is the cheapest GPU-less ASR path. M. Keep as optional filler or MOVE; low conflict either way.

**#1232 pluggable embedding provider; #978 app-side embeddings + multi-model serving.** Both decouple search
embeddings from OpenSearch ML Commons; #1232 is the narrow version (provider interface, parity check
cosine at least 0.9999, bulk index), #978 adds a serving layer and per-org models. Overlapping, neither is on the
media hot path (search indexing latency after transcript ready). Only tie to v0.8.0: torch consumers
(sentence-transformers) that survive #572 and the "native inference" idea. Recommend merge #1232 into #978
(or make #1232 phase 1) and MOVE to a search milestone. L / XL.

**#1076 epic web-search-grade results.** Relevance tuning, query syntax, suggest, facets, speed SLOs. No hot
path relation. XL. MOVE.

**#274 Blackwell validation.** Premise corrected: base is already `nvidia/pytorch:26.07-py3` and
`torchaudio==2.11.0`. Remaining: runtime validation on real Blackwell silicon (nobody has it on the host);
and a stale `.github/dependabot.yml` ignore for nvidia/pytorch that cites this issue. S. Keep only the
dependabot fix now; validation stays blocked on hardware (restate per roadmap criterion).

**#713 hardware matrix.** Premise corrected 2026-09-12: this host has three GPUs, GPU 2 is idle and usable, so
the multi-GPU rows are runnable; arm64 (Graviton) and Blackwell rows remain blocked. Five of nine rows already
settled with evidence per the plan comment. Roadmap exit criterion. M. Keep; run the runnable rows in the
wave-0 GPU session.

**#778 pytest collection.** 96 s of a 154 s run is collection repeated per xdist worker. Plan exists. Not
related to processing. M. Keep only if capacity; benefits every wave's test sweep, so a cheap early win for
the wave runner.

**#779 BACKLOG allowlist.** Count is stale (25 BACKLOG on the branch; 5 failure-masking lines unmarked). Many
findings sit in transcription/diarization/GPU tests that the engine rewrite will replace; fix after the
rewrites land, not before. Needs an owner ruling on the 5 unmarked exemptions. M. Keep, last wave.

**#468 CLA.** Packaging metadata done (#886), contributions notice added (`5c035a936`). Remaining: cla-assistant
install, `license/cla` required check, CONTRIBUTING text, invite pre-CLA contributors; AGPL s13 runtime
source-offer caveat. Governance, no code. S. MOVE (misfiled).

**#1213 chat prose after deletion.** Compliance policy question, ties to #98 (v0.9.0 compliance). No code
until the policy is written. S. MOVE to v0.9.0 (misfiled).

**#1196 redaction on audio/video.** Scope decision first (honest labelling, audio mute in a derived
rendition, video probably out of scope). Note comment from an outside account is unrelated static-analysis
spam-like pitch; ignore. M-L. MOVE (misfiled, security/compliance).

**#1393 scoped service tokens.** New feature, new auth surface (service accounts, `otst_` tokens, scopes via
FastAPI `SecurityScopes`, admin UI in 12 locales, route sweep, rate limits). Touches no processing code.
L. MOVE (misfiled).

## 3. Outside-milestone references and state

Closed (v0.5.0 unless noted): #654, #655, #656, #657, #658, #660, #661, #662, #663, #669, #670, #671, #672,
#571, #639, #676; #1204, #1134, #1228 (v0.6.0); #820 (v0.7.0). Open elsewhere: #882 (v1.0.0, crate port;
its boundary DECISION is a v0.8.0 acceptance criterion of #776), #48 Apple Silicon (v1.0.0), #283 desktop
(v1.0.0), #98 compliance gap set (v0.9.0), #560 MCP server (v0.13.0). Other repo: attevon-llc/diar-native#15
OPEN (hard blockers for #572 steps 5-6). The v0.5.0 closures mean most of #572's preconditions are met; the
remaining PyAnnote work is deletion plus the torch-image slimming steps S1-S3 plus diar-native#15.

## 4. Themes

| Theme | Issues |
|---|---|
| Native ASR engine | 776, 366, 883 |
| Diarization native parity and PyTorch removal | 572, 1315, 1231, 659 (845 closed) |
| GPU memory and concurrency | 369, 511, 1073 |
| Measurement and benchmarking | 880, 1180, 1171 (feeds 369, 511, 776) |
| Search and embeddings | 978, 1232, 1076 |
| Live and streaming ASR | 69, 881, 860 |
| Testing and infra | 713, 274, 778, 779 |
| Security and governance | 468, 1213, 1196, 1393 |

## 5. Dependency graph

```mermaid
graph TD
  I880[880 parity scorer] --> I776[776 asr-native sidecar]
  I880 --> I366[366 NeMo engine]
  D882[882 crate boundary decision, v1.0.0 port] -. decision needed first .-> I776
  I881[881 streaming runtime decision] --> I69[69 live ASR]
  I881 --> I860[860 browser embedding]
  I776 -. P0 shares runtime choice .-> I881
  I366 -->|P1-P2 plumbing| I776
  I1171[1171 stage timing part 2] --> I1180[1180 diarization cost measurement]
  I1180 --> I572[572 PyAnnote removal]
  I1180 --> I369[369 eviction/concurrency calibration]
  I369 --> I511[511 4 GB tier]
  DN15[diar-native#15 D1/D2] --> I572
  I1315[1315 repair task] --> I572
  I572 -->|S3 provisioning| I1231[1231 Rust lite voiceprint]
  I572 -->|v3 sunset| I659[659 rollback + fingerprint]
  I776 --> I1073[1073 step 2 streaming decode]
  I572 --> I1073
  I776 -->|removes last torch ASR consumer| I572
  I511 --> I713[713 hardware matrix]
  I274[274 Blackwell validation] --> I713
  I776 --> I779[779 BACKLOG paydown]
  I572 --> I779
  I1232[1232 embedding provider] --> I978[978 embedding serving]
```

## 6. Proposed waves

Wave 0 (measurement and decisions, no engine code): #880 scorer; #1171 persisted stage records + benchmark
CLI (trimmed); #1180 concurrency measurement; #881 streaming-runtime decision; #776 crate-boundary decision
record (against #882); #776 P0 measurement (ONNX Parakeet vs CT2 turbo, 3080 Ti baseline, cold start);
#369/#511 measurement runs and #713 runnable rows in the same GPU 2 / GPU 1 session; #1315 quick fix;
#274 dependabot ignore fix. Rationale: every later wave cites these numbers; #776 and #366 need the scorer.

Wave 1 (plumbing, safe in parallel): #366 Phases 1-4 and #776 P2 (backend axis, catalog single source of
truth, per-file override fix); #1073 step 2 design after wave-0 RSS numbers; #572 prerequisites on this
repo's side (min/max range decision, `diarizer_require_sidecar` flip plan); diar-native#15 D1/D2 in the
sibling repo; #778 if capacity.

Wave 2 (native engine and torch removal): #776 P3 `asr-native` behind the opt-in provider; #572 steps
(fallback removal, S1 plain onnxruntime, S2 torch+cpu with device-detection split first, S3 provisioning
off the backend image); #1231 Rust lite voiceprints; #1073 streaming decode in the native path; #511
sequenced/low-VRAM tier with `unload_model()` fixed; #369 defaults replaced from measurements.

Wave 3 (parity proof and exit criteria): #776 go/no-go with WER + timing + language coverage; #366 Phase
7 default decision; #659 rollback demonstrated; 4 GB run; image size and cold-start before/after; #713 and
#274 rows verified or restated; #779 paydown over the rewritten tests; #1171 waterfall/dashboard remainder.

Move out: #468, #1213, #1196, #1393 (governance/security/auth features); #1076, #978, #1232 (search); #69
and #860 (live), pending Q3. #883 optional filler.

## 7. Owner decisions needed

1. Native ASR scope: is the target one native engine behind the sidecar (Parakeet TDT v3 via `ort`, 25
   languages) with Whisper kept for the other 75+ languages, or must the native engine cover Whisper's
   language set (Whisper via ONNX/whisper.cpp, which #776 puts out of scope)? Is "no regression in
   language coverage" satisfied by keeping the CT2 Whisper path as the fallback for non-European languages?
2. Same stack or separate? Confirm J1 (second `asr-native` service mirroring diar-native) vs one process
   serving both routes, and J5 (`ort` + own TDT decoder vs sherpa-onnx vs NeMo-Speech.cpp). Confirm J3:
   publish our own fp16 ONNX export of Parakeet (CC-BY attribution) rather than consume a third party's.
3. Live ASR (#69, #860, #881): move to v0.9.0, keep in v0.8.0 as labels-only, or pick the streaming
   runtime now and build it? The roadmap exit criterion needs editing either way. Is the licence of the
   candidate streaming models (NVIDIA OML / OpenMDW) acceptable for an AGPL-3.0 project?
4. Crate boundary (#776 blocking criterion vs #882): do `asr-core` / `diar-core` exist as shared crates in
   the diar-native workspace now, and which side holds `words`, `segments`, `assign`, `smooth`, `match`?
5. In-process NeMo (#366 Phase 5): retire it on a #776 P0 pass, or keep it as a PyTorch-bearing contingency?
   Keeping it conflicts with the "no PyTorch" exit criterion.
6. PyAnnote removal (#572): may the in-process fallback be deleted once diar-native#15 D1/D2 land
   (i.e. native-only, a sidecar outage fails the job)? Does the min/max speaker range get phased out
   entirely, or kept for cloud providers and pyannote.ai?
7. v3 voiceprint sunset (#659/#572): what is the policy and window for v3 indices, and is the rollback
   feature a v0.8.0 release blocker (roadmap says yes) or deferrable?
8. Torch consumers outside diarization (sentence-transformers, toxicity classifier, GLiNER): leave them
   on torch and ship a `+cpu` torch image (about -35% image size), or port them to ONNX (about -0.6 GB
   more, a fourth workstream the plan does not recommend)?
9. 4 GB tier (#511): accept cap-simulation on GPU 1 as proof, or require a real 4 GB card? Which GPU
   budget may the wave-0 session use (GPU 2 idle for P0, GPU 1 with the live stack stopped for the final run)?
10. Misfiled items: confirm moving #468, #1213, #1196, #1393 (and #1076, #978, #1232) out of v0.8.0, and
    whether #883 stays as optional work. Merge #1232 into #978?
11. #1180: its scope was set to a v0.7.0 measurement but it stayed open; confirm the measurement is still
    wanted as a wave-0 item and which concurrency levels and hardware are the acceptance basis.
