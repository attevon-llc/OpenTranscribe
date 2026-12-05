# v0.8.0: every model in Rust (coverage plan for toxicity, PII, gender, reranker, embeddings and the rest)

- **Date:** 2026-12-05 (revision 1).
- **Status:** planning pass only. No code was changed. Each lane in §8 is written to be handed to a
  fresh agent that reads this file and the files it names.
- **Owner request (2026-12-05):** "the full Rust backend: transcription, diarization, audio
  processing, the toxic models, the gender models and the other models fully built in Rust end to
  end, using the Rust blueprints of the authors of the speakrs package" (avencera).
- **Parent documents (cited, not repeated):**
  [MP] `docs/design/v080_optimization_plan.md` · [DR] `docs/design/v080_owner_decisions.md` ·
  [W1] `v080_opt_wave1_plan.md` · [W2] `v080_opt_wave2_plan.md` · [W3] `v080_opt_wave3_plan.md` ·
  [WN] `v080_opt_wn_native_whisper_plan.md` · [CR] `v080_cleanroom_engine_design.md` ·
  [R] `v080_research_native_stt_stack.md` · [SE] `v080_search_embeddings_plan.md` ·
  [RED] `backend/app/services/redaction/CLAUDE.md` · [EMB] `backend/app/services/embeddings/CLAUDE.md`.
- **Evidence tags:** **[M]** measured by this pass on this host · **[S]** read in source at the
  path given · **[P]** published by the project (URL) · **[E]** estimate · **[U]** could not verify.

---

## 0. Summary

1. **What is already planned in Rust** (no change here): ASR (Parakeet via scriptrs, Whisper via
   the ct2rs bridge then native `ot-whisper`), diarization and speaker embeddings (speakrs), VAD
   (Silero on `ort`), decode (sandboxed FFmpeg child), post-processing incl. Punkt sentence
   splitting (`ot-engine-assemble`), media redaction rendering (`Media.Redact`), live ASR and
   online diarization, the voiceprint top-k kernel ([MP §1], [W1], [W2], [WN], [W3 §11]).
2. **What is not, today, and what this plan adds:**
   - **Gender:** in the contract (`jobs.gender`, `JobResult.speaker_gender`,
     `engine/proto/ot_engine/v1/engine.proto:476,546`) but **not built**: `engine/crates/ot-engine-diar/src/`
     has no `gender.rs`, and `/healthz` hard-codes `models_gender: false`
     (`engine/crates/ot-engine-server/src/diar/health.rs:62,91`) [S]. Lane **LR-F** builds it.
   - **Toxicity and GLiNER:** planned for `ort` in a new `ot-engine-text` crate by [W3 §5]
     (L3-H2). Kept, with one blocking fact found here: **`gline-rs` 1.1.0 pins `ort =2.0.0-rc.9`**
     (and its `orp` 1.0.0 too), while the workspace pins `ort =2.0.0-rc.15`
     (`engine/Cargo.toml`); `ort-sys` is a `links` crate, so they cannot coexist [S: crates.io API].
     Lane **LR-B** resolves it.
   - **Presidio + spaCy (the default PII path) and profanity:** [W3 §6] keeps Presidio and spaCy in
     Python. This plan moves Presidio's pattern recognizers to Rust (a port, Python as the oracle,
     the L2-D method) and replaces spaCy's NER, which has **no Rust runtime**, with the GLiNER-PII
     model already shipped as the opt-in path. That last step is a behaviour change and needs owner
     decision **O-1**. Profanity is a regex word list, not a model; it stays a read-time Python
     regex (O-9).
   - **Chat reranker:** [W3 §8] moves it to Python `fastembed` (still ONNX Runtime, in Python).
     This plan serves it from the engine's `Text` service instead (**LR-C**, **LR-H**, O-4).
   - **Search embeddings:** TEI is Rust and already integrated (`remote` provider). The **default**
     provider (`opensearch`) runs **PyTorch inside OpenSearch**: ML Commons loads TorchScript
     models through DJL, and the running dev OpenSearch holds `ml_cache/pytorch/2.5.1-cpu-precxx11-linux-x86_64`
     (**419 MB of libtorch**) [M]. "No torch anywhere" therefore needs TEI as the default (O-3).
3. **One runtime for every small model:** ONNX Runtime through the `ort` crate, CPU execution
   provider, inside `ot-engine`. No new VRAM on the 12 GB card. The engine already ships this
   runtime for Silero (`engine/README.md`, "The VAD and ONNX Runtime").
4. **Honest scope note (O-7).** `ort` is a Rust wrapper over the C++ ONNX Runtime, the same status
   the CT2 bridge has for Whisper. avencera's own blueprint goes further: weights exported to
   safetensors and run on their own kernels with no ONNX Runtime at all (speakrs native CPU and
   CUDA backends; sam3rs runs SAM 3 "with no PyTorch or ONNX Runtime" [P]). This plan recommends
   `ort` for v0.8.0 and a **native encoder track** (BERT / DeBERTa / XLM-R / wav2vec2 on cudakit,
   reusing `ot-whisper`'s attention kernels) for v0.9.0.
5. **Python becomes model-free.** After Wave 3 plus this plan, the backend image loads no ML model
   at all. `torch`, `transformers`, `gliner`, `sentence-transformers`, `presidio-analyzer`,
   `spacy` (+ `thinc`, `blis`, `en_core_web_sm`), `phonenumbers`, `tldextract` and `onnxruntime`
   leave every image. Measured today: the backend image is **9.2 GB** and its site-packages
   **8.0 GB**, of which `nvidia` 4.3 GB, `torch` 1.6 GB, `onnxruntime(-gpu)` 348 MB, `spacy` +
   `blis` + `thinc` 184 MB, `phonenumbers` 46 MB [M]. Estimated result: about 1.5–2 GB [E].
6. **Parity first, as L2-D did.** Every port is proved against goldens produced by the Python code
   it replaces, then measured on licensed real data: **Earnings-21** (CC BY-SA 4.0; 2,212 PERSON,
   2,871 ORG, 1,287 GPE, 323 LOC gold tags [M]), **Nemotron-PII** (CC BY 4.0), **civil_comments**
   (CC0), **AMI** with `participants.xml` sex labels (CC BY 4.0, 189 participants [M]).
7. **14 lanes** (LR-A … LR-N, §8; LR-M and LR-N are a spike and a v0.9.0 proposal) plus 5 coordinator legs (XR-0 … XR-4). Most of them extend or
   replace a Wave 3 lane rather than add a parallel path; §1.2 maps each one.
8. **13 owner decisions** (§9). The four that change behaviour or scope are O-1 (replace spaCy NER),
   O-3 (TEI as the default search embedder), O-4 (reranker in the engine) and O-7 (native kernels
   in v0.9.0, not v0.8.0).

---

## 1. Sources and what each settles

### 1.1 Repository sources read

| Source | What it settles |
|---|---|
| [MP §1, §2, §3.3, §7, §11] | Hot-path split; residency on 12 GB; D9 (gender ORT-CPU in the engine), D21 ruling (torch leaves every image; GLiNER and toxicity to ONNX; "prefer `ort` inside `ot-engine` behind CPU features") |
| [DR] §1 D9, §4 D22–D24, X-1 | Gender default; ONNX export hosting (D22); "redaction depends on the engine" (D24, fail closed); eval-only exception (X-1) |
| [W1 §2.1] crate map, layering, server features; [W1 §7.4] "Gender (D9), last commit, feature `gender` … may move to a follow-up lane; G1 does not require it, G3 does" | Gender was deferred, not dropped |
| [W2 §8 (L2-D)], `engine/crates/ot-engine-assemble/src/punkt/` | Punkt already ported to Rust with NLTK as the oracle: the method this plan copies |
| [W3 §0–§10, §15.4] | L3-H1 (exports + goldens), L3-H2 (`ot-engine-text`), L3-H3 (rewire), L3-F, L3-G, L3-I1, L3-I2, L3-J (no-torch gate); the `d21.*` parity bars |
| [WN §0] | Native Whisper track; its attention/LayerNorm kernels are what a v0.9.0 encoder track reuses |
| [R §11.1–§11.3] | avencera's kernel blueprint and "what porting a gap model takes" |
| `engine/Cargo.toml`, `engine/upstream/pins.toml`, `engine/upstream/UPSTREAM_PRS.md` | `ort =2.0.0-rc.15` with `load-dynamic` + `api-17`; patch-ledger rules (local clone, held PRs) |
| `engine/crates/ot-engine-server/tests/layering.rs:14-56` | The crate map a new crate must be added to |
| `engine/models/manifest.toml` | Pinned model sets (`[sets.<name>]`, repository, revision, per-file sha256, `ot-engine models pull/verify/lock`) |
| `backend/app/services/redaction/detectors/{pii_presidio,toxicity,wordlist,llm}.py`, `pii_pool.py`, `core/redaction_defaults.py` | The PII path is Presidio regex recognizers + spaCy `en_core_web_sm` NER, GLiNER opt-in (`pii_presidio.py:68-135`); analyze() per 2,000-char chunk (`_MAX_CHARS`); mapping and filtering stay in `_spans_from_raw`; toxicity via `transformers.pipeline(top_k=None, truncation, max_length=512)` |
| `backend/app/services/speaker_attribute_service.py` | Gender = `prithivMLmods/Common-Voice-Gender-Detection` (wav2vec2-base, ~380 MB, Apache-2.0), centre crop to **20 s** (`DEFAULT_MAX_CLIP_SECONDS`) |
| `/mnt/nvm/repos/diar-native/crates/diar-core/src/gender.rs` | The Rust port to copy: ORT session, `ID2LABEL = ["female","male"]`, ≤ 5 windows voted per speaker, ≥ 16,000 samples, **5 s** clip cap (differs from Python's 20 s: §3.7) |
| `backend/app/services/metadata_speaker_extractor.py:466` | Name → gender from `global-gender-predictor` (WGND 2.0 lookup table, 19 MB), not a learned model |
| `backend/app/services/embeddings/` + [EMB] | Providers are `opensearch` (default) and `remote` (TEI 1.10.1); `local` is refused at startup; parity bar cosine ≥ 0.9999 at window 128 |
| `backend/app/services/chat/reranker.py`, `core/chat_defaults.py:26,61` | `cross-encoder/ms-marco-MiniLM-L-6-v2` (default when rerank is on), `BAAI/bge-reranker-v2-m3` opt-in |
| `backend/requirements*.txt` | Every ML package and pin (§5) |

### 1.2 How this plan relates to Wave 3 (no second path for the same job)

| Wave 3 lane | Disposition here |
|---|---|
| L3-H1 exports + goldens | **Extended** by LR-A (adds the full Presidio analyzer oracle, the gender oracle at Python's exact window policy, rerank pairs, real-data inputs). If L3-H1 has not started, LR-A *is* L3-H1 |
| L3-H2 `ot-engine-text` | **Split** into LR-C (crate, `Classify`, `Rerank`, provisioning) and LR-D (GLiNER), after LR-B fixes the `ort` pin |
| L3-H3 redaction rewire | **Extended** by LR-G: Presidio and spaCy leave Python too (if O-1 is accepted) |
| L3-G reranker on Python `fastembed` | **Replaced** by LR-H (engine `Text.Rerank`) if O-4 is accepted; otherwise L3-G stands |
| L3-F search `local` adapter | Already moot: `local` is refused at startup ([EMB]); L3-F shrinks to deleting dead loaders. TEI default is LR-J (O-3) |
| L3-I1 gender via `Embed` | Python half unchanged; its engine half is LR-F (the model was never built) |
| L3-I2 numpy ports | Unchanged |
| L3-J image gate | **Extended** by LR-K (more forbidden packages, size measurement) |

### 1.3 The avencera blueprint (what we copy, with sources)

avencera's public Rust repositories (via `gh api users/avencera/repos`, 2026-12-05 [S]):
speakrs 0.8.1, scriptrs 0.5.1, cudakit, hf-fetch, dialogrs (scriptrs + speakrs composed),
sam3rs (SAM 3 native), blob-beam (resumable S3/HTTPS downloads). All Apache-2.0.

| # | Pattern | Where it is in their code | How this plan applies it |
|---|---|---|---|
| B1 | **Pinned model repository**: one HF repo, one revision constant, an explicit file list | speakrs `src/models.rs:88-91` (`MODEL_REPOSITORY`, `MODEL_REVISION`), `required_model_files(mode)` | New `[sets.text]`, `[sets.gender]`, `[sets.rerank]` in `engine/models/manifest.toml`, files with size + sha256, locked by `ot-engine models lock` |
| B2 | **Download code off in the serving build** (`online` feature = hf-fetch) | speakrs `Cargo.toml [features] online`; hf-fetch README (pin "Use a commit hash") | The engine never downloads: `ot-engine models pull` is the only fetcher (D2 rule, already in L1-F) |
| B3 | **Python export scripts beside the crate**, run once, producing weights plus reference dumps | speakrs `scripts/export_models.py` (header: "Download and export ONNX models + PLDA params"), `scripts/convert_fp16.py`; sam3rs `scripts/reference.py dump`, `scripts/tokenizer_cases.py` | `tools/model-export/` (L3-H1/LR-A), torch only in a throwaway venv |
| B4 | **Golden fixtures + per-stage parity tests**, then an end-to-end metric on fixed corpora; merge rule "no metric regression" | speakrs `fixtures/*.npy`, `benchmarks/{ami-ihm,icsi,earnings-21,…}.txt`; sam3rs `docs/parity.md` (fixtures from `reference.py dump`; FP32 gates; "rel L2 within 1e-4 in fp32") | `backend/tests/fixtures/d21/*.golden.json` + `engine/crates/ot-engine-text/tests/golden_*.rs`; real-data legs XR-1/XR-2 |
| B5 | **Tokenizer parity as its own test** | sam3rs `scripts/tokenizer_cases.py` | `tests/tokenizer_parity.rs` (ids, masks, **code-point** offsets) |
| B6 | **One owner thread per model, bounded queue, batch classes** | speakrs `src/pipeline/queued.rs`; scriptrs `src/scheduler.rs` | The `Text` service's runner: one rayon pool, bounded queue, `RESOURCE_EXHAUSTED` with retry hint (L1-C admission) |
| B7 | **Execution mode as a Cargo feature**; CPU path first-class, not a fallback | speakrs `cpu`, `cuda-rtx30`, `cuda`; scriptrs `cuda` | `text-cpu` (every image incl. lite), `gender` |
| B8 | **Native weights + own kernels** (no ONNX Runtime) for the heavy models | speakrs `src/inference/{cpu,cuda}/*` from `*.safetensors`; scriptrs `src/native/silero.rs` (Silero in pure Rust); sam3rs `src/cuda/text.rs` (CLIP text encoder + BPE natively) | v0.9.0 encoder track (O-7, §8 LR-M); not in v0.8.0 |

---

## 2. Inventory: every model and ML stage in the app

"Python dep" is what the model pulls into a Python image today. GPU/CPU is where it runs today.

| # | Model / stage (revision) | What it does | Runs today | Python dep | GPU / CPU | User-facing feature |
|---|---|---|---|---|---|---|
| 1 | **Whisper** large-v3-turbo / large-v3 / small / base / distil-large-v3 (CT2 int8_float16) and CrisperWhisper (variant) | ASR, 100+ languages, translation, language ID (`detect_language`), punctuation and casing are model output | Celery GPU worker, faster-whisper 1.2.1 | `faster-whisper`, `ctranslate2`, `av` (and `torch` for probes) | GPU (CPU int8 in lite) | Transcription, translation |
| 2 | **Parakeet TDT 0.6B v3** (NVIDIA, CC-BY-4.0) | ASR, 25 EU languages, punctuation + casing | not in v0.7.0; engine (Wave 2) | — | GPU | Transcription ("Auto (speed)") |
| 3 | Parakeet TDT-CTC 110M (conditional, S9) | Light ASR | engine (L2-J, conditional) | — | GPU | Lightweight tier |
| 4 | **NVIDIA Nemotron streaming** (NVIDIA Open Model License) | Live ASR | engine (Wave 4), operator download | — | GPU | Live transcription |
| 5 | **Silero VAD v6** (`silero_vad_v6.onnx` from faster-whisper 1.2.1) | Voice activity | faster-whisper in Python; engine `ot-engine-vad` on `ort` | `faster-whisper`, `onnxruntime` | CPU | Every transcription |
| 6 | **pyannote segmentation-3.0** (community-1 via `avencera/speakrs-models@67f963b6…`) | Speaker activity per frame | diar-native sidecar (ORT) or PyAnnote fallback | `pyannote.audio`, `torch`, `torchaudio` | GPU | Diarization |
| 7 | **WeSpeaker ResNet34-LM** (256-d) + PLDA/VBx | Speaker embeddings, clustering | same | same | GPU | Diarization, voiceprints, speaker ID, live ID |
| 8 | pyannote/embedding (v3, 512-d) and speechbrain probes | Legacy voiceprints | Python | `pyannote.audio`, `torch` | GPU | Legacy index (deleted by Wave E, LE-E) |
| 9 | **Gender: wav2vec2-base** `prithivMLmods/Common-Voice-Gender-Detection@ebbf4129…` (Apache-2.0) | Voice gender per speaker | Python CPU task (`speaker_attribute_service.py`) or diar-native ORT | `transformers`, `torch` | CPU (GPU when free) | Speaker gender, gated by `privacy.gender_inference_enabled` |
| 10 | Name → gender, `global-gender-predictor==0.0.5` (WGND 2.0 table) | Cross-checks metadata names against voice gender | Python | itself (19 MB data) | CPU, lookup | Speaker hints from metadata |
| 11 | **Toxicity EN** `unitary/toxic-bert@4d6c22e7…` (Apache-2.0, BERT-base, multi-label) | Segment toxicity scores | `celery-redaction` | `transformers`, `torch` | GPU when free, else CPU | Content redaction (toxicity) |
| 12 | **Toxicity multilingual** `unitary/multilingual-toxic-xlm-roberta@4ad6f5c1…` (Apache-2.0) | Same for es fr it pt tr ru | same | same | same | same |
| 13 | **PII patterns**: Presidio 2.2.366 recognizers (email, phone via `phonenumbers`, SSN incl. our custom pattern, credit card + Luhn, IBAN + mod-97, IP, US bank number) + context enhancer | PII spans | `celery-redaction` and the API process (`warmup.py`, summaries, snippets) | `presidio-analyzer`, `phonenumbers`, `tldextract`, `regex` | CPU | Content redaction (PII), redact-before-LLM |
| 14 | **PII NER (default)**: spaCy `en_core_web_sm` 3.8.0 (Presidio's NLP engine) | PERSON / ORG / GPE / LOC / NORP | same | `spacy`, `thinc`, `blis`, `en_core_web_sm`, `preshed` | CPU | same; also tokenisation and lemmas for Presidio's context words |
| 15 | **PII NER (opt-in)**: GLiNER `knowledgator/gliner-pii-base-v1.0@61726e0a…` (Apache-2.0, DeBERTa-v3-small backbone, span mode) | Names, orgs, addresses, locations | same, when `redaction.pii_use_gliner` | `gliner`, `torch`, `transformers` | GPU when free, else CPU | same |
| 16 | Profanity + custom words (`data/profanity_en.txt`, regex) | Word-list spans | API process, **read time** | none | CPU | Content redaction (profanity, custom) |
| 17 | LLM redaction detector | PII/toxic spans from the user's LLM | **external** provider | `openai` etc. | external | Content redaction (opt-in) |
| 18 | **Punkt** (`nltk_data/tokenizers/punkt_tab`) | Sentence splitting | Python: transcript post-processing (`segment_dedup.py:412`), search chunking (`services/search/sentence_splitter.py`), text preprocessing | `nltk` | CPU | Transcript segments, search chunks |
| 19 | Snowball stemmer + stopword lists (NLTK) | Highlighting, keyphrases, TextRank digest | Python (`search/highlighting.py:15`, `ingest_artifacts/{keyphrases,textrank}.py`) | `nltk` | CPU | Search highlights, ingest artifacts |
| 20 | **Search text embeddings**: 7 catalog models, default `all-MiniLM-L6-v2` (`core/embedding_models.py:110-215`, `model_format: TORCH_SCRIPT`) | Chunk and query vectors | **OpenSearch ML Commons** (DJL + libtorch 2.5.1 CPU, 419 MB in `ml_cache/pytorch` [M]) or TEI 1.10.1 (`remote`) | none in our image (`tokenizers` for truncation) | CPU | Semantic / hybrid search, chat retrieval |
| 21 | **Chat reranker** `cross-encoder/ms-marco-MiniLM-L-6-v2` [U: revision not fetched, HF API rate-limited] and `BAAI/bge-reranker-v2-m3@953dc6f6…` (Apache-2.0) | Cross-encoder rerank | API process | `sentence-transformers`, `torch` | CPU | Chat RAG rerank (off by default) |
| 22 | Cross-file speaker clustering (`services/clustering/similarity.py`) | Similarity GEMM + scipy agglomerative linkage | Python | `torch` (GEMM, GPU above N), `scipy` | GPU/CPU | Speaker clusters across the library |
| 23 | Voiceprint matching / similarity (`similarity_service.py`) | Cosine | Python + OpenSearch kNN | `torch` | CPU | Speaker ID suggestions |
| 24 | Live voiceprint index (`cosine_topk` kernel) | GEMM top-k | engine (L4-G) | — | GPU | Live speaker ID |
| 25 | Audio front ends: Whisper/Parakeet log-mel, Kaldi fbank | Features | faster-whisper / scriptrs CPU / speakrs GPU | `av`, `numpy` | CPU/GPU | Every job |
| 26 | Decode / resample / waveform peaks / thumbnails / renditions | Media processing (not ML) | FFmpeg CLI in Python tasks; `scipy.signal.resample_poly` in `waveform_generator.py:278` | `ffmpeg-python`, `av`, `scipy` | CPU | Every upload |
| 27 | Diarization metrics (`meeteval`, `pyannote.metrics`) | Evaluation only | tests/benchmarks | `meeteval` | CPU | none (dev) |
| 28 | Eval judge embeddings (`requirements-eval*.txt`, sentence-transformers) | Offline RAG eval | dev venv | `sentence-transformers` | CPU | none (dev, X-1) |
| 29 | **LLM** (summaries, chat, speaker-ID suggestions, topic extraction, LLM redaction) | Generation | **external** (vLLM / Ollama / OpenAI-compatible / cloud) | `openai`, provider SDKs | external | AI features. Out of scope: stays external |
| 30 | Cloud / BYO ASR providers | ASR | **external** | provider SDKs | external | Cloud transcription; engine diarizes via `asr.family = external` |

---

## 3. Rust path for each model

### 3.1 Summary table

"Pin" = repository@revision (full sha recorded by X3 in the manifest). EP = execution provider.
Crate placement follows [W1 §2.1]; new crates are added to the map there and to
`engine/crates/ot-engine-server/tests/layering.rs` in the same commit.

| # | Model | Rust approach | Artefact and pin | EP | Engine crate | Contract | Status / lane |
|---|---|---|---|---|---|---|---|
| 1 | Whisper | ct2rs bridge → native `ot-whisper` (cudakit, mimizuku kernels) | CT2 files today; safetensors exported on the operator's machine (DN-7) | CUDA; CPU lite stays CT2 int8 (D19) | `ot-engine-asr`, `ot-whisper` | `Jobs` (exists) | Planned: W2 L2-B, WN |
| 2–4 | Parakeet, TDT-CTC, Nemotron streaming | scriptrs (`TranscriptionScheduler`, `StreamingModel`) | `avencera/scriptrs-models` per scriptrs pin | CUDA | `ot-engine-asr` | `Jobs`, `/v1/live` | Planned: W2 L2-A/L2-J, W4 |
| 5 | Silero VAD | `ort` CPU (scriptrs' native `src/native/silero.rs` is the B8 alternative, Q-W2-1) | faster-whisper 1.2.1 `silero_vad_v6.onnx`, sha256 checked | CPU | `ot-engine-vad` | internal | Built (L2-0) |
| 6–7 | Segmentation, WeSpeaker, PLDA/VBx | speakrs 0.8.1 native | `avencera/speakrs-models@67f963b6a1d94fcd4678948237b3cc8bd69bf1d8` (`engine/models/manifest.toml [sets.diar]`) | CUDA (`cuda-rtx30` / `cuda`), CPU native | `ot-engine-diar` | `Jobs`, `Embed` | Built (L1-E) |
| 9 | **Gender** | `ort` CPU session over an fp32 ONNX export of the wav2vec2 classifier; port of diar-native `gender.rs`; window policy = Python's | Export of `prithivMLmods/Common-Voice-Gender-Detection@ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee` to the project mirror (D22), new `[sets.gender]` | CPU | `ot-engine-diar` (`gender.rs`, feature `gender`) | `JobRequest.diarization.request_gender` (exists), `EmbedRequest.request_gender` + `EmbedReply.items[].gender` (L3-I1), feature `embed.gender` | **LR-F** |
| 10 | Name → gender table | Stays Python (a dictionary lookup, no model runtime, no torch) | `global-gender-predictor==0.0.5` | — | — | — | O-10 |
| 11–12 | **Toxicity** EN + multilingual | `tokenizers` + `ort` session + activation from the export manifest | fp32 ONNX exports of `unitary/toxic-bert@4d6c22e74ba2fdd26bc4f7238f50766b045a0d94` and `unitary/multilingual-toxic-xlm-roberta@4ad6f5c104d9ce813a1a2f33cac0c5b579ef6ee5`; `tokenizer.json` generated at export (neither repo ships one [S: HF API]) | CPU | `ot-engine-text` (`classify.rs`) | `Text.Classify` | **LR-C** (= L3-H2 classify half) |
| 13 | **PII patterns** (Presidio recognizers) | Pure Rust port of exactly the recognizers whose entities we keep: `regex`, Luhn, IBAN mod-97 + country formats, `std::net` IP validation, email with a public-suffix check, `phonenumber` crate for phones, Presidio's context enhancer and duplicate removal. Python Presidio is the oracle | No weights. Data: Presidio's patterns and context words copied with attribution (MIT); `phonenumber` metadata (Apache-2.0) | CPU | `ot-engine-text` (`pii/`) | `Text.DetectPii` | **LR-E** |
| 14 | **PII NER (default)** spaCy `en_core_web_sm` | **No Rust runtime exists** for spaCy pipelines (thinc CNN + transition parser). Replace with #15 as the NER backend (O-1). Alternatives in §6.1 | — | — | — | — | **LR-D + O-1** |
| 15 | **GLiNER-PII** | `gline-rs` span-mode pipeline over the fp32 ONNX, after LR-B aligns its `ort`; fallback: port its span-mode pre/post-processing into `ot-engine-text` with gline-rs as the cited reference | `knowledgator/gliner-pii-base-v1.0@61726e0ad791dcab3e29339bbec3ad42ded65641`: the repo ships `onnx/model.onnx`, `model_fp16.onnx`, `model_quint8.onnx` and `tokenizer.json` [S: HF API; whether `model.onnx` is fp32 is **U**, X3 checks]. Use the upstream export if it passes parity, else ours (D22) | CPU | `ot-engine-text` (`ner.rs`) | `Text.Ner`, and inside `Text.DetectPii` | **LR-B, LR-D** |
| 16 | Profanity / custom words | Stays a Python read-time regex (it must apply instantly on custom-word edits). A Rust twin only if live captions are masked in the engine (O-9) | — | — | — | — | O-9 |
| 18 | Punkt (transcripts) | Ported (`ot-engine-assemble/src/punkt`) | NLTK `punkt_tab` English params from the model volume | CPU | `ot-engine-assemble` | internal | Built (L2-D) |
| 18–19 | Punkt (search), Snowball, stopwords | Stay Python `nltk` in v0.8.0 (pure Python + data, no ML runtime). A cross-language parity test keeps Python and Rust Punkt identical (LR-L) | — | — | — | — | O-8 |
| 20 | Search embeddings | **TEI** (HF text-embeddings-inference, Rust, CPU image uses ORT, GPU image candle) as the default provider (O-3). The engine does not add its own embedder | Model per `search.embedding_model`; TEI image pinned by digest (`docker-compose.embeddings.yml`) | CPU (GPU opt-in, never GPU 0) | none (sidecar) | OpenAI-compatible `/v1/embeddings` (exists) | **LR-J** (O-3) |
| 21 | Chat reranker | Cross-encoder = sequence classification on a (query, passage) pair with the raw logit: the same `classify.rs` session code in pair mode | fp32 ONNX of `cross-encoder/ms-marco-MiniLM-L-6-v2` (an upstream `onnx/` export is believed to exist [U]) and of `BAAI/bge-reranker-v2-m3@953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e`, new `[sets.rerank]` | CPU | `ot-engine-text` (`rerank.rs`) | `Text.Rerank` | **LR-C, LR-H** (O-4) |
| 22–23 | Similarity, clustering | numpy (L3-I2). speakrs' AHC (`src/clustering/ahc.rs`) and our `cosine_topk` kernel are the escalation if numpy is too slow at 20k speakers | — | CPU | — | — | L3-I2 unchanged |
| 25 | Front ends | scriptrs CPU log-mel, speakrs GPU fbank, our `ot-dsp` kernels (D16) | — | CPU/GPU | `ot-engine-gpu` | internal | Planned (L2-M, LN-B) |
| 26 | Decode etc. | FFmpeg in the sandboxed decoder child (C; Symphonia lacks Opus, HE-AAC, AC-3 [CR §3.6]); waveform peaks from the engine (L2-F). Thumbnails and playback renditions stay FFmpeg CLI from Python (not ML) | pinned `backend/docker/ffmpeg.sh` | CPU | `ot-engine-audio`, `ot-demux` | `Jobs` | Planned / built |
| 27–28 | Metrics, eval judge | Dev only, not in images (X-1) | — | — | — | — | out of scope |
| 29–30 | LLM, cloud ASR | **External**; unchanged | — | — | — | — | out of scope |

### 3.2 Engine layout after this plan

```text
engine/crates/
  ot-engine-text/          NEW (LR-C): text models on ort CPU. Depends on ot-engine-core,
    src/lib.rs                       ot-engine-config. Features: `text-cpu` (default off at the
    src/session.rs                   crate, forwarded by ot-engine-server's cpu/cuda-rtx30/cuda),
    src/models.rs                    `gliner` (needs LR-B)
    src/classify.rs        toxicity, any sequence classifier (activation from manifest)
    src/rerank.rs          cross-encoder pairs (raw logit)
    src/ner.rs             GLiNER span mode (LR-D)
    src/pii/mod.rs         Presidio-compatible pipeline: recognizers + NER backend (LR-E)
    src/pii/{patterns,validators,context,phone,email,dedup}.rs
    src/offsets.rs         byte <-> Unicode code point offsets (Python str indices)
    tests/{golden_classify,golden_rerank,golden_ner,golden_pii,tokenizer_parity,offsets}.rs
  ot-engine-diar/src/gender.rs   NEW (LR-F), feature `gender`
```

Layering (add to `allowed_internal()` in `tests/layering.rs`, and to [W1 §2.1]'s map in the same
commit, per the comment at the top of `engine/Cargo.toml`):
`("ot-engine-text", Some(&["ot-engine-core", "ot-engine-config"][..]))`. It must not depend on
`ot-engine-proto`, tonic, axum, cudarc or cudakit (the existing checks cover proto; add
`ot-engine-text` to the CUDA-banned set because it is CPU only by design).

`ot-engine-server` features:

```toml
text-cpu = ["dep:ot-engine-text", "ot-engine-text/text-cpu"]
gliner = ["text-cpu", "ot-engine-text/gliner"]
cpu = ["ot-engine-diar/cpu", "vad-ort", "text-cpu", "gliner"]        # lite image gains PII
cuda-rtx30 = [ ...existing..., "text-cpu", "gliner", "gender"]
cuda = [ ...existing..., "text-cpu", "gliner", "gender"]
```

D9 said "gender off for lite". With `ort` CPU already in the lite engine for Silero, enabling it
there costs one 380 MB model file and no new library; O-5 asks whether to turn it on.

### 3.3 Contract changes (`engine/proto/ot_engine/v1/engine.proto`)

All additive; Python stubs regenerated with `scripts/gen-engine-proto.sh` (the drift hook checks
`engine/proto/` against `backend/app/engine_client/_gen/`). New feature names go into
`FEATURES` in `engine/crates/ot-engine-proto/src/lib.rs` (pattern `^[a-z]+(\.[a-z_]+)+$`, [W1 V22]).

```proto
service Text {
  rpc Classify(ClassifyRequest) returns (ClassifyReply);   // toxicity (feature text.classify)
  rpc Rerank(RerankRequest) returns (RerankReply);         // cross-encoder (text.rerank)
  rpc Ner(NerRequest) returns (NerReply);                  // GLiNER spans (text.ner)
  rpc DetectPii(PiiRequest) returns (PiiReply);            // Presidio-compatible (text.pii)
}
message TextPriority { /* reuse the existing priority enum: interactive | bulk */ }
message ClassifyRequest { string model_id = 1; repeated string texts = 2; Priority priority = 3; }
message ClassifyReply   { string model_revision = 1; repeated LabelScores items = 2; }
message LabelScores     { map<string, double> scores = 1; }
message RerankRequest   { string model_id = 1; string query = 2; repeated string passages = 3; Priority priority = 4; }
message RerankReply     { string model_revision = 1; repeated double logits = 2; }
message NerRequest      { string model_id = 1; repeated string texts = 2; repeated string labels = 3;
                          double threshold = 4; bool flat_ner = 5; bool multi_label = 6; Priority priority = 7; }
message NerReply        { string model_revision = 1; repeated TextSpans items = 2; }
message PiiRequest      { repeated string texts = 1; string language = 2; bool use_ner = 3;
                          string ner_model_id = 4; Priority priority = 5; }
message PiiReply        { string pii_revision = 1; repeated TextSpans items = 2; }
message TextSpans       { repeated Span spans = 1; }
// start/end are Unicode code point offsets (Python str indices), never UTF-8 bytes.
message Span            { uint32 start = 1; uint32 end = 2; string entity = 3; double score = 4; string recognizer = 5; }
```

Bounds: ≤ 64 texts per call, each ≤ 2,000 code points (Presidio's `_MAX_CHARS` chunking stays in
Python, so the engine never chunks differently from today); a violation is `INVALID_ARGUMENT`. A
missing model is `FAILED_PRECONDITION` with the model id (Python maps it to
`DetectorUnavailableError`). `PiiReply` returns **Presidio entity names** (`PERSON`,
`EMAIL_ADDRESS`, …); the mapping to our labels and the confidence floor stay in Python's
`_spans_from_raw` (`pii_presidio.py`), so policy stays in one place.

Gender: no new RPC. `JobRequest.diarization.request_gender` and `JobResult.speaker_gender` exist;
`EmbedRequest.request_gender` / `EmbedReply.items[].gender` and feature `embed.gender` are L3-I1's
([W3 §9.2]); `jobs.gender` is already in `FEATURES`.

### 3.4 Per-model detail: real-data parity tests

Python stays the golden oracle until each bar is green, exactly as L2-D did; no Python path is
deleted before its oracle fixtures are committed ([W3 §0 item 2]). Thresholds go into
`docs/benchmark-corpus/parity_thresholds.json` under `d21.*` with a `"why"` per key (L0-C owns
the schema; LR-A adds keys).

| Model | Fixture parity (lane, CPU) | Real-data leg (coordinator) | Dataset and licence | Metric and threshold |
|---|---|---|---|---|
| Toxicity EN | L3-H1 goldens: per-label \|Δ\| ≤ 1e-4, identical `toxic` flag at 0.5/0.7/0.9 | XR-1 | `google/civil_comments` test split, seeded sample of 5,000 (**CC0-1.0** per HF card metadata [S]; tier A). Optional: Jigsaw Toxic Comment test set (Kaggle; annotations CC0, comment text CC BY-SA 3.0 [U: verify the archive's terms]) | Per-label \|Δ\| ≤ 1e-4 vs oracle on every item; flag agreement 100% at 0.5. Report ROC-AUC vs labels for both (information only) |
| Toxicity multilingual | Same bars, five non-English fixtures | XR-1 | `textdetox/multilingual_toxicity_dataset` (licence **openrail++** [S], use-restricted → treat as **tier B**: local only, never publish numbers). Covers ru, es, it, fr of our seven; pt and tr only through the in-house synthetic set unless the owner accepts Jigsaw Multilingual's Kaggle terms (O-12) | Same as EN per language |
| GLiNER-PII | Identical span set (start, end, label) after the entity mapping; score \|Δ\| ≤ 1e-3; identical masked text via `apply_redactions` | XR-1 | Earnings-21 transcripts (**CC BY-SA 4.0**, `/mnt/nas/opentranscribe-benchmarks/earnings/speech-datasets-c05ab6fd…/earnings21/`, `LICENSE.md`, tier A in `MANIFEST.tsv`), AMI test-split reference text (CC BY 4.0) | Same span set on 100% of segments. Plus accuracy (below) |
| PII patterns (Presidio port) | `golden_pii.rs`: identical `(entity, start, end)` and score \|Δ\| ≤ 1e-6 on the 300-sentence synthetic set and `tests/fixtures/redaction/segments.json` | XR-1 | `nvidia/Nemotron-PII` (**CC BY 4.0** per HF card [S]; verify the LICENSE inside the artefact per the benchmark README rule [U]); Earnings-21; AMI | Identical span set vs Python Presidio (without spaCy) on every segment. Recall vs Nemotron-PII gold for EMAIL, PHONE, SSN, CREDIT_CARD, IBAN, IP reported for both; must be equal |
| PII NER (spaCy → GLiNER, O-1) | — (no parity possible) | XR-1 | Earnings-21 `wer_tags/*.wer_tag.json` gold: PERSON 2,212, ORG 2,871, GPE 1,287, LOC 323 [M] | Token-level recall of {PERSON, ORG, GPE+LOC}: **Rust GLiNER ≥ spaCy `en_core_web_sm` (oracle) on each class**; precision reported. Per-segment p95 latency ≤ 4× the spaCy path and scan wall time for a 1 h transcript ≤ 2× today's pooled Presidio (XR-0 baseline) on the same CPU budget |
| Reranker | logits \|Δ\| ≤ 1e-4, identical order per pool | XR-1 | Pools built from QMSum / ELITR retrieval sets already under `/mnt/nas/opentranscribe-benchmarks/` (check each `MANIFEST.tsv` tier; tier B = local only) | Identical order on 100% of pools; nDCG@10 equal to the oracle's to 4 decimals |
| Gender | Identical label on every fixture clip; \|Δp\| ≤ 1e-3 | XR-2 | AMI test split audio + `corpusResources/participants.xml` (`sex=` on 189 participants [M]); RTTM speaker ids are the participant global ids (`EN2001a.rttm` uses `MEO069`) [M]. CC BY 4.0, tier A | Label agreement with the Python oracle ≥ 99% of speakers (ties near 0.5 are the only allowed flips, each listed); accuracy vs `participants.xml` ≥ oracle accuracy − 1.0 pt |
| Search embeddings (TEI) | [EMB] parity probe: cosine ≥ 0.9999 at window 128, `--dtype float32` | already in SE gates | `backend/app/services/embeddings/parity_probe.json` (in-house) | as [EMB] |
| Punkt Python vs Rust | split points identical (LR-L) | — | AMI + Earnings-21 reference text | identical sentence boundaries on 100% of documents |

Python **code-point** offsets vs Rust **byte** offsets is the one systematic trap: every span test
includes non-ASCII text (accents, CJK, emoji) so an offset bug cannot pass on ASCII fixtures.

---

## 4. Datasets and fetching

- Earnings-21 and AMI are already on the NAS with licences recorded (`MANIFEST.tsv` tier column;
  memory note "labelled-benchmark-datasets").
- New: civil_comments, textdetox, Nemotron-PII. Fetch them with the existing fetcher pattern
  (`scripts/fetch-rag-eval-data.sh`: refuses to download without `--accept-licenses`, tier B needs
  `--accept-noncommercial`, writes a per-group `MANIFEST.tsv`) as a new group `model-parity/`
  under `/mnt/nas/opentranscribe-benchmarks/`. Extend that script (one more group and its
  manifest), do not write a second fetcher. Nothing from these sets is committed; committed
  fixtures are in-house text or references by id and offset (like L3-H1's `gender_clips.json`).
- Earnings-21 is CC BY-SA 4.0: metrics may be published (tier A); share-alike applies to the
  text, which we never redistribute.

---

## 5. What leaves the Python images, and the effect

Measured in `opentranscribe-backend:otfresh-v080w2` (a v0.8.0 dev build) with
`du -sm ~/.local/lib/python3.13/site-packages/*` [M]: image **9.2 GB**, site-packages **8,040 MB**,
plus `/opt/diar-native` 362 MB. The lite image `davidamacey/opentranscribe-backend-lite:v0.7.0` is
2.4 GB [M].

| Package (pinned in `backend/requirements.txt`) | Size [M] | Leaves with | Why it can go |
|---|---|---|---|
| `nvidia-*` CUDA wheels | 4,297 MB | Wave 3 (L3-D2, L3-J) | no torch, no CT2 in Python |
| `torch` 2.11.0 (+ `sympy` 74, `networkx` 19), `torchaudio`, `torchcodec` | 1,628 + 93 MB | Wave 3 + **LR-F/LR-H** (the last two torch users, gender and reranker, also need this plan's engine side) | D21 |
| `onnxruntime-gpu` 1.32.0 / `onnxruntime` | 348 MB | **LR-K** | after L3-E (diar-native provisioning) and with no Python `fastembed` (O-4), nothing in `backend/app` imports it (`rg` found only `transcription/native_provision.py` and a comment in `core/queues.py` [S]) |
| `ctranslate2`, `faster-whisper`, `whisperx` | 146 + 18 MB | Wave 3 (L3-D2) | engine ASR |
| `transformers` 5.10.4, `sentencepiece` | 104 MB | **LR-G, LR-F** (toxicity and gender were its last importers) | — |
| `gliner` 0.2.30 | small | LR-G | engine `Text.Ner` |
| `presidio-analyzer` 2.2.366, `tldextract`, `phonenumbers` 9.0.43 | 46 MB + small | **LR-G** (O-1) | engine `Text.DetectPii` |
| `spacy` 3.8.18, `thinc`, `blis`, `preshed`, `cymem`, `murmurhash`, `en_core_web_sm` 3.8.0 | 184 MB + ~13 MB [E] | **LR-G** (O-1) | GLiNER replaces the NER |
| `sentence-transformers` 5.7.0 | small | Wave 3 (L3-F/G) + LR-H | engine rerank; TEI |
| `pyannote.*` | — | Wave 3 (L3-D1) | engine diarization |
| `/opt/diar-native` | 362 MB | Wave 3 (L3-E) | engine |
| stays: `tokenizers` (Rust core; `embeddings/truncation.py`), `nltk` (O-8), `numpy`, `scipy` (clustering linkage, waveform fallback), `global-gender-predictor` (O-10) | — | — | not model runtimes |

**Effect [E], replaced by LR-K's measurement in S3b:** site-packages from ~8.0 GB to ~1.0 GB; backend
image from 9.2 GB to roughly 1.5–2 GB, and the GPU/CPU split of backend images disappears (D23).
This plan's own increment over Wave 3 is about 0.7 GB (`onnxruntime-gpu`, spaCy stack,
`transformers`, `phonenumbers`, Presidio).

**Cold start and RAM:**

| Path | Today | After | Source |
|---|---|---|---|
| Presidio analyzer build (API process and worker) | 7–10 s, ~500 MB peak | engine capability probe, ms | `pii_presidio.py:58-63` comment [S] |
| PII pool | forkserver pool, each worker imports the app and loads spaCy; "~2 s per scan" for 1,077 segments at 12 workers | one engine pool; no per-process spaCy | `pii_pool.py` docstring [S] |
| toxic-bert load | 12.05 s cold | ORT session create, ~1 s [E] | [RED], [W3 §6.5] |
| Gender | ~380 MB wav2vec2 + torch per CPU worker | ~380 MB fp32 in the engine, lazy, evictable | `speaker_attribute_service.py` docstring |
| Chat reranker | 350–500 MB API RSS with torch | engine session (~90 MB fp32 MiniLM [E]) | [W3 §8.5] |

Engine host RAM if every text model is loaded at once (fp32 [E]): toxic-bert ~440 MB, XLM-R toxic
~1.1 GB, GLiNER-PII ~0.7 GB, wav2vec2 ~380 MB, MiniLM reranker ~90 MB, bge-reranker-v2-m3 ~2.3 GB.
All are lazy and evicted after `[text] idle_evict_s`; the engine container's memory limit is raised
by LR-C to cover the default set (toxicity EN + GLiNER + gender + MiniLM ≈ 1.6 GB), and bge-m3 loads
only when `chat.rag.multilingual_rerank_enabled` is on.

---

## 6. Gaps and risks

### 6.1 Models with no direct Rust path

| Model | Gap | Options | Recommendation |
|---|---|---|---|
| spaCy `en_core_web_sm` NER | No Rust runtime for spaCy/thinc pipelines; no ONNX export path in spaCy 3.8 [U: no maintained converter found] | (a) GLiNER-PII as the sole NER (already shipped, higher recall: `redaction_defaults.py:89-93` records spaCy missing "Dax Okonkwo", "Rivera", "Sterling" entirely); (b) a BERT-NER ONNX such as `dslim/bert-base-NER` (MIT card; trained on CoNLL-2003, whose text licence is restrictive [U]); (c) a hand port of thinc's CNN + transition parser (weeks, no reuse) ; (d) keep spaCy in Python | **(a)** with the recall and latency gates of §3.4 (O-1). (d) is the fallback if the latency gate fails |
| Presidio context enhancer | It reads spaCy **lemmas** of the tokens around a match to boost scores of context words ("card", "ssn", "phone") | A small English lemma lookup (spaCy's lookup tables, `spacy-lookups-data`, MIT [U: verify]) or case-folded exact + plural rules | Port the lookup; the parity test on the synthetic set (which plants context words in inflected forms) decides |
| `phonenumbers` (Python) vs `phonenumber` (Rust) | Metadata versions differ: Python 9.0.43, Rust crate 0.3.10+**9.0.33** [S: crates.io] | Accept differences that come only from metadata, listed; or regenerate the Rust crate's metadata at 9.0.43 | Parity test lists every phone mismatch with its number type; if any is a recall loss, bump the Rust metadata (upstream PR or local patch) |
| Email TLD validation (`tldextract`) | Different public-suffix snapshot in Rust | `psl` / `publicsuffix` crates [U: pick in lane by docs] | Pin the PSL snapshot to the one `tldextract` 5.4.0 bundles |
| Native GPU text/audio encoders | Not in v0.8.0 | v0.9.0 track (O-7) | — |
| CPU/lite Whisper | CT2 int8 is C++ (D19 exception) | native CPU Whisper (v0.9.0 decision) | unchanged |

### 6.2 Licences

| Item | Licence | Note |
|---|---|---|
| toxic-bert, multilingual-toxic-xlm-roberta, gliner-pii-base-v1.0, Common-Voice-Gender-Detection, bge-reranker-v2-m3, all-MiniLM-L6-v2 | Apache-2.0 (HF card metadata [S]) | Our ONNX re-exports are derivatives; NOTICE + model card link in the mirror repo (D22) |
| `microsoft/deberta-v3-small` (GLiNER backbone) | MIT [S] | — |
| ms-marco-MiniLM-L-6-v2 | Apache-2.0 [U: not re-fetched; HF API returned non-JSON] | Verify in LR-A |
| gline-rs, orp | Apache-2.0 [S] | A local patch is Apache-2.0 (D18) |
| `ort` | MIT OR Apache-2.0 [S]; ONNX Runtime MIT | `cargo deny` already allows |
| `tokenizers` crate | Apache-2.0 | — |
| `phonenumber` crate | Apache-2.0 [S] | — |
| Presidio patterns and context words (copied data) | MIT (Presidio) | attribution in `engine/THIRD_PARTY_LICENSES.md` via `cargo about` / a manual entry |
| WGND 2.0 (name table) | [U] | stays Python; unchanged |
| Datasets | §3.4 | tier B sets are never published |

No model in this plan is non-commercial, so the hosted profile (D4) can offer all of them.

### 6.3 Accuracy risks

1. **O-1 is a behaviour change.** GLiNER labels differ from spaCy's (e.g. ORG noise on acronyms
   goes away, missed surnames are found). Cached spans must be re-detected: bump
   `REDACTION_MODEL_VERSION` **once**, in L3-C's flip commit ([W3 §0 item 6]). LR-G must merge
   before L3-C, or the coordinator records a second bump.
2. **Gender window policy.** Python crops the centre **20 s** per clip; diar-native crops **5 s**
   and votes ≤ 5 windows. Parity requires Python's policy; changing it later is a measured
   decision on AMI (O-6).
3. **Feature extraction for wav2vec2.** `Wav2Vec2FeatureExtractor` normalises each clip to zero
   mean / unit variance (`do_normalize`) [U: read `preprocessor_config.json` at the pinned revision];
   the Rust side must do exactly that before the session.
4. **Activation per classifier.** sigmoid for toxic-bert (multi-label), and whatever
   `config.json` says for XLM-R ([W3 §0], `TextClassificationPipeline.function_to_apply`). The
   export manifest records it; the engine reads it, never assumes it.
5. **Tokenizer files.** toxic-bert and XLM-R repos have no `tokenizer.json`; LR-A generates them with
   the fast tokenizer at export (`AutoTokenizer.from_pretrained(..., use_fast=True).save_pretrained`)
   and `tokenizer_parity.rs` proves ids, masks and offsets equal Python's.
6. **Quantisation.** fp32 only; int8/fp16 adopted only if they pass the same bars (GLiNER issue
   #270, [W3 §0 item 3]).
7. **Python pickle weights.** `multilingual-toxic-xlm-roberta` ships only `pytorch_model.bin` [S];
   export runs `torch.load(weights_only=True)` in the throwaway tool venv, never in an image.

### 6.4 Memory and VRAM on the 12 GB 3080 Ti

Everything this plan adds runs on the **CPU execution provider**: **0 bytes of new VRAM**. The
card budget stays as [MP §3.3]: context 0.5 + speakrs ≤ 1.5 + default ASR 3.5 + other ASR 3.2 ≈
8.7 GB, live NVIDIA ≈ 1.7 GB evictable. It also **frees** the redaction worker's CUDA context and
its toxic-bert/XLM-R copies (1,346 MiB measured in [R §8]) and its `REDACTION_GPU_DEVICE_ID`
reservation (L3-H3).

If O-7 later moves the encoders to the GPU (v0.9.0), fp16 weights are about toxic-bert 220 MB,
XLM-R 560 MB, GLiNER 330 MB (+~200 MB activations at batch 64 × 256 tokens [E]), wav2vec2 190 MB
(+~100 MB for a 5 s clip; a whole minute-long turn cost 6.3 GB in diar-native, which is why the clip
cap exists), MiniLM reranker 45 MB: ≈ 1.6 GB if all resident. With live on, that leaves under
1 GB of headroom, so they would be **lazy, evictable and in the `backfill`/`bulk` class**, never
resident beside live. S7's load-order measurement would need re-running with them.

### 6.5 Operational risks

- **D24:** redaction (and, with O-4, chat rerank) depends on the engine. An engine outage keeps the
  three detector outcomes of [RED]: unavailable at build → reported skip; error mid-call → failure,
  fail closed. Rerank unavailable → no rerank (today's degrade), never an error to the user.
- **API-process latency.** Summaries and search snippets run live PII detection in the API process
  today (`summary_redaction.py`, `search/snippet_redaction`). They become `Text.DetectPii` calls at
  `interactive` priority; LR-G measures p95 per leaf against XR-0.
- **CPU contention.** The engine's text pool shares cores with decode and clustering. `[text]
  threads` (default 4) and ORT `intra_op_num_threads` equal to it, spinning off (ORT threading page),
  bound it; `bulk` scans yield to `interactive`.
- **Engine image must ship `libonnxruntime.so`.** `engine/docker/Dockerfile` has no ONNX Runtime
  line today [S: `rg onnxruntime engine/docker/Dockerfile` empty], while `engine/README.md` says an
  image that serves ASR must ship it and set `ORT_DYLIB_PATH`. Whichever lane lands first (L2-0's
  image commit or LR-C) adds it once, pinned (version ≥ 1.17, `api-17`; pick the release `ort`
  rc.15 documents as its target, 1.31 per [W3 sources]).

---

## 7. Dependencies on the existing waves

| Needs | From | Why |
|---|---|---|
| `ot-engine-core` admission, pools, metrics label sets | W1 L1-C (merged) | `Text` runner |
| `ot-engine-config` `[text]` section | W1 L1-K (merged) | config schema |
| proto + stubs + drift hook | W1 L1-B (merged) | contract |
| `ot-engine models pull/verify/lock`, manifest sets | W1 L1-F (merged) | provisioning |
| `ot-engine-diar` runner and stage | W1 L1-E (merged) | gender rides diarization |
| Python engine client (`backend/app/engine_client/`), thin task | W2 L2-F | Python rewires |
| Baseline numbers on the torch path | **M0 / XR-0** (before any deletion) | latency and RSS gates |
| Goldens from torch | L3-H1 / LR-A + X3 | every parity test |
| Image gate | L3-J | LR-K extends it |

Order: LR-A, LR-B now (Wave 2 time is fine) → LR-C, LR-D, LR-E, LR-F at or before G2 → LR-G,
LR-H, L3-I1 after L2-F → S3a + XR-1..XR-3 → Wave 3 deletions → LR-K in S3b. LR-J is independent
(search), LR-L any time, LR-M is v0.9.0.

---

## 8. Lanes

### 8.0 Rules for every LR lane

Everything in [W3 §0] applies, restated where it matters:

- **Worktree:** from the main checkout,
  `git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/<lane> -b v080/<lane>-<slug> release/v0.8.0`.
  Never run `pre-commit install` from a worktree. Remove the worktree when the coordinator merges.
- **Rust target dir:** `export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane>`;
  `cargo clean` at lane end (disk rule in `engine/Cargo.toml`).
- **Python:** `/mnt/nvm/repos/transcribe-app/backend/venv/bin/{pytest,ruff,mypy}`.
- **Light checks only:** unit and contract tests, lint/format/type on touched files,
  `scripts/safe-precommit.sh run --files <paths>`, `scripts/engine-cargo-hook.sh fmt|clippy|test|doc|deny`
  for engine crates. **No stack, no compose, no GPU, no integration or e2e, no `--all-files`.**
  Tests needing real exports read `$OT_TEST_MODELS_DIR` and are skipped in the lane with a reason
  naming X3; the sweep sets it and a missing directory fails there.
- **Docs before code:** each commit body ends with a `Docs:` trailer naming the pages read.
- **One commit per concern, one scope** (`feat(engine): …`), hooks on, never `--no-verify`.
- **Red first:** every new test is watched failing (the brief names the mutation).
- **Never** touch GPU 0; lanes touch no GPU at all.

### LR-A: oracles, exports and real-data inputs (extends L3-H1)

- **Model / effort:** sonnet / high. **Depends on:** nothing. **Starts:** now.
- **Read first:** [W3 §4] entirely (this lane adds to it); Presidio `AnalyzerEngine.analyze`,
  `EntityRecognizer.remove_duplicates`, `LemmaContextAwareEnhancer` and the predefined recognizers
  for our entities, at `presidio-analyzer==2.2.366` (read the installed source in the tool venv);
  `transformers` `Wav2Vec2FeatureExtractor` and the model's `preprocessor_config.json` at
  `ebbf41293c8dbea45c5bb0de6e3ef77bf89cc2ee`; speakrs `scripts/export_models.py` and sam3rs
  `scripts/reference.py`, `scripts/tokenizer_cases.py` (the B3–B5 pattern).
- **Files (in addition to [W3 §4.3]):**
  - `tools/model-export/export_models.py`: subcommands `rerank-en`, `rerank-multi`, `gender`
    (fp32; input `input_values` float32 `[batch, samples]`, dynamic axes), and for `toxicity-*`
    write `tokenizer.json` from the fast tokenizer. Manifest per model as [W3 §4.3].
  - `tools/model-export/make_goldens.py`: add
    - `pii-presidio-full`: the **production** `_build_analyzer(use_gliner=False)` path (spaCy) and
      `_build_analyzer(use_gliner=True)`, raw `(entity, start, end, score, recognizer)` per chunk,
      before `_spans_from_raw`; and a `patterns-only` variant with the `SpacyRecognizer` removed
      from the registry (the oracle for LR-E);
    - `gender`: `SpeakerAttributeService` at its real policy (20 s centre crop; the voting of
      `tasks/speaker_attribute_task.py`), per clip probabilities and per speaker label;
    - `rerank`: `(query, passages) → logits` for both models.
  - `tools/model-export/real_data_inputs.py`: builds **uncommitted** inputs under
    `/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/` from the NAS: Earnings-21 segments
    (speaker turns from `transcripts/nlp_references/*.nlp`, tokens joined, gold entity spans
    projected from `wer_tags/*.wer_tag.json` to code-point offsets), AMI test-split text and the
    speaker→sex map (`participants.xml` × RTTM speaker ids), civil_comments / textdetox / Nemotron-PII
    seeded samples once fetched (§4).
  - `backend/tests/fixtures/d21/`: `pii_presidio_full.golden.json`, `pii_patterns.golden.json`,
    `gender.golden.json`, `rerank.golden.json` inputs (generated outputs land in X3). The
    synthetic PII set plants context words in inflected forms ("cards", "numbers", "SSNs") and
    non-ASCII text around every entity.
  - `scripts/fetch-rag-eval-data.sh`: new group `model-parity` (civil_comments CC0 tier A,
    Nemotron-PII CC BY 4.0 tier A after reading its LICENSE, textdetox openrail++ tier B), with
    its own `MANIFEST.tsv`.
  - `docs/benchmark-corpus/parity_thresholds.json`: keys `d21.pii_patterns`,
    `d21.pii_ner_recall_earnings21`, `d21.pii_ner_latency`, `d21.gender_ami`, `d21.toxicity_real`,
    `d21.rerank_real` with the §3.4 bars and a `"why"` each.
- **Tests (red first):** `tools/model-export/tests/test_export_tiny.py` gains a tiny
  `Wav2Vec2ForSequenceClassification` from config (export → ORT equals torch within atol; red:
  skip normalisation). `backend/tests/unit/test_d21_golden_fixtures.py` gains: every planted
  entity present in the input; every gender clip has a speaker label; Earnings-21 projection
  round-trips a known span (red: off-by-one offset).
- **Commands:**
  ```bash
  cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/LR-A
  python3.12 -m venv .claude/tmp/model-export-venv
  .claude/tmp/model-export-venv/bin/pip install -r tools/model-export/requirements.txt
  .claude/tmp/model-export-venv/bin/pytest -v tools/model-export/tests/
  /mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_d21_golden_fixtures.py
  bash -n scripts/fetch-rag-eval-data.sh && scripts/fetch-rag-eval-data.sh --licenses
  scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
  ```
- **Commits:**
  1. `feat(tools): export the gender and reranker models to ONNX`
  2. `feat(tools): record the full Presidio and gender oracles`
  3. `feat(tools): build the real-data parity inputs from Earnings-21 and AMI`
  4. `feat(scripts): fetch the model-parity datasets with their licence tiers`
  5. `chore(parity): add the real-data D21 thresholds`
- **Coordinator after merge:** X3 (§8.13) runs the real exports and goldens.

### LR-B: align `gline-rs` with the workspace `ort`

- **Model / effort:** sonnet / medium. **Depends on:** nothing. **Starts:** now.
- **Facts [S]:** `gline-rs` 1.1.0 depends on `ort =2.0.0-rc.9`, `ort-sys =2.0.0-rc.9`,
  `ndarray ^0.16`, `tokenizers ^0.21`, `orp ^1.0.0`; `orp` 1.0.0 pins the same `ort` rc.9.
  The workspace pins `ort =2.0.0-rc.15` (`engine/Cargo.toml`). `ort-sys` declares `links`, so
  Cargo refuses two versions.
- **Read first:** gline-rs README and source (span pipeline, `composable` stages); `ort` rc.10 →
  rc.15 migration notes (https://ort.pyke.io/ and the GitHub releases); `engine/upstream/UPSTREAM_PRS.md`
  (clone, branch, patch, sha256 rules); `engine/upstream/pins.toml` format; `engine/README.md`
  "Patched upstream crates".
- **Work:**
  1. `git clone https://github.com/fbilhaut/gline-rs /mnt/nvm/repos/gline-rs` and
     `…/orp` the same way (check `00-REPO-MAP.md` in `/mnt/nvm/repos` and add both). Branch
     `ot/v080-ort-rc15` at the 1.1.0 tag in each.
  2. Bump `ort`/`ort-sys` to `=2.0.0-rc.15` with `load-dynamic` compatible features (no
     `download-binaries`), `ndarray` to the version `ort` rc.15 uses, `tokenizers` to the
     workspace's choice (0.23.x stable, not the 1.0 rc). Fix the API breaks. Run each crate's own
     tests with `CARGO_TARGET_DIR` set.
  3. Write `engine/upstream/patches/{orp,gline-rs}/0001-ort-rc15.patch`, add both to `pins.toml`
     and the ledger as **U-G1/U-G2** with the held-PR rule applied the same way as for avencera
     (no PR until our end-to-end passes), and a proposal text in `docs/design/v080_upstream_proposals.md`.
  4. **Decision gate inside the lane:** if the patch to either crate exceeds ~400 changed lines,
     stop and report; LR-D then ports the span-mode pipeline instead (O-2).
- **Tests:** the crates' own suites on the branch; in the engine worktree,
  `cargo tree -i ort` shows one version with the patch applied through
  `engine/.cargo/patches.local.toml` (git-ignored).
- **Commits (engine repo):** `build(engine): ledger the gline-rs and orp ort-rc.15 patches`.
- **Report:** patch size, API breaks met, upstream issue/PR state (none opened).

### LR-C: `ot-engine-text` crate, `Classify`, `Rerank`, provisioning (L3-H2 classify half)

- **Model / effort:** sonnet / high. **Depends on:** L1-B, L1-C, L1-F, L1-K merged; LR-A goldens
  for the full tests. **Starts:** now (fixtures skip with a reason until X3).
- **Read first:** [W3 §5.2] list; `ort` 2.0.0-rc.15 docs (Session builder, `with_intra_threads`,
  `load-dynamic`, `init_from`); `tokenizers` docs (`Tokenizer::from_file`, `encode_batch`,
  truncation, pair encoding); ORT threading page; `engine/crates/ot-engine-vad/src/silero.rs`
  (the existing `ort` user: copy its library loading and error mapping); speakrs
  `src/pipeline/queued.rs` (runner pattern, B6); `engine/models/manifest.toml` and
  `ot-engine-server/tests/models_cli.rs`.
- **Changes:**
  1. Crate `engine/crates/ot-engine-text/` per §3.2; add to `engine/Cargo.toml` members and
     `[workspace.dependencies]` (`tokenizers = "=0.23.<x>"` with `default-features = false` and the
     `onig`-free feature set; read its features page), the crate map in [W1 §2.1] (one row, a
     comment pointing here) and `tests/layering.rs` (`allowed_internal` + CUDA-banned set).
  2. `session.rs`: one ORT environment per process (shared with Silero), CPU EP, graph
     optimisation level from config, `intra_op_num_threads = [text] threads`, spinning off.
  3. `models.rs`: loads from `<models root>/<set dir>/<revision>/` after `ot-engine models verify`;
     sha256 refusal; lazy load; evict after `[text] idle_evict_s`; reports load time and RSS delta
     through `ot_engine_model_*{model=…}` (add the label values to L1-C's fixed enum).
  4. `classify.rs`: batch ≤ 64, truncation 512, activation from the export manifest
     (`sigmoid`|`softmax`), returns every label score.
  5. `rerank.rs`: pair encoding (`[CLS] q [SEP] p [SEP]` or the model's template from
     `tokenizer.json`), raw logits, batch ≤ 64 pairs.
  6. `offsets.rs`: byte ↔ code point conversion used by every span producer (LR-D, LR-E).
  7. Server: `grpc/text.rs` with `Classify` and `Rerank`; features `text.classify`, `text.rerank`
     in `FEATURES` and `Admin.Capacity`; admission with `priority` → class queue; over budget →
     `RESOURCE_EXHAUSTED` + `retry_after_ms`.
  8. Config: `[text]` in `engine/config/defaults.toml` (`threads`, `idle_evict_s`, `max_batch`,
     `models.*`), `deny_unknown_fields`; profiles updated.
  9. Manifest: `[sets.text]` (toxic-bert, toxic-xlmr, gliner-pii) and `[sets.rerank]` (MiniLM,
     bge-m3), sizes/hashes empty until X3 (the documented "not locked yet" state).
  10. Engine image: ship the pinned `libonnxruntime.so` and `ORT_DYLIB_PATH` if L2-0 has not.
  11. Compose: raise the engine container memory limit by the §5 default-set figure.
- **Proto:** `service Text` with `Classify` and `Rerank` (§3.3); `scripts/gen-engine-proto.sh`;
  update `backend/tests/unit/test_engine_contract_mapping.py` field tables.
- **Tests (red first, CPU):** `tests/golden_classify.rs` (red: softmax instead of the manifest's
  sigmoid), `tests/golden_rerank.rs` (red: swap passages), `tests/tokenizer_parity.rs` (red:
  disable truncation), `tests/offsets.rs` (property test over random Unicode; red: return byte
  offsets), unit tests for >64 texts (`INVALID_ARGUMENT`), missing model (`FAILED_PRECONDITION`),
  sha mismatch, pool bound; layering test still green; `models_cli.rs` covers the new sets.
- **Commands:**
  ```bash
  cd /mnt/nvm/repos/transcribe-app/.claude/worktrees/LR-C/engine
  export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/LR-C
  ../scripts/engine-cargo-hook.sh fmt && ../scripts/engine-cargo-hook.sh clippy
  cargo test -p ot-engine-text -p ot-engine-server --locked --features ot-engine-server/text-cpu
  ../scripts/engine-cargo-hook.sh deny
  cd .. && scripts/gen-engine-proto.sh --check
  /mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_engine_contract_mapping.py
  scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
  ```
- **Commits:**
  1. `build(engine): add the ot-engine-text crate to the map and layering`
  2. `feat(engine): load pinned text models on ONNX Runtime`
  3. `feat(engine): classify text on ONNX Runtime`
  4. `feat(engine): rerank passage pairs on ONNX Runtime`
  5. `feat(engine): serve Classify and Rerank over the Text service`
  6. `chore(engine): add the text and rerank model sets to the manifest`
- **Pending wave:** throughput (segments/s) and RSS per model vs XR-0 (XR-3).

### LR-D: GLiNER span NER (L3-H2 NER half)

- **Model / effort:** sonnet / high. **Depends on:** LR-B (or O-2's port branch), LR-C.
- **Read first:** gline-rs span mode (`SpanMode`, `Parameters`: threshold, `flat_ner`,
  `multi_label`, `max_width`, `max_length`); `knowledgator/gliner-pii-base-v1.0` `gliner_config.json`
  (`span_mode = markerV0`, `max_width = 12`, `max_len = 2048` per [W3 sources]); Presidio's
  `GLiNERRecognizer` (its chunking and label mapping); GLiNER issues #314/#319.
- **Changes:** `ner.rs` (gline-rs pipeline over the fp32 export, labels and thresholds per
  request, code-point offsets); `Text.Ner`; feature `text.ner`; Cargo feature `gliner`.
  If O-2 resolved to a port: `ner/{prompt,words,spans,decode}.rs` ported from gline-rs with a
  header citing the file and commit each function came from.
- **Tests:** `tests/golden_ner.rs` (red: flip `flat_ner`), unicode offset cases, a label set
  that differs from the default proves labels are passed through.
- **Commits:** `build(engine): pin gline-rs on the workspace ort version`;
  `feat(engine): add GLiNER span NER on ONNX Runtime`; `feat(engine): serve Ner over the Text service`.

### LR-E: Presidio-compatible PII in Rust (`Text.DetectPii`)

- **Model / effort:** **opus / high** (privacy-critical; a silent recall loss leaks PII).
  **Depends on:** LR-C; LR-D for `use_ner`; LR-A `pii_patterns` goldens.
- **Read first:** Presidio 2.2.366 source of `AnalyzerEngine.analyze`, `RecognizerRegistry`
  (which predefined recognizers load for `en`), `PatternRecognizer` (`validate_result`,
  `invalidate_result`, score), and the recognizers for `EMAIL_ADDRESS`, `PHONE_NUMBER`,
  `US_SSN`, `CREDIT_CARD`, `IBAN_CODE`, `IP_ADDRESS`, `US_BANK_NUMBER`;
  `LemmaContextAwareEnhancer` (window size, `context_similarity_factor`,
  `min_score_with_context_similarity`); `EntityRecognizer.remove_duplicates`;
  `pii_presidio.py:68-135` (our custom SSN recognizer and its scores); docs.rs `regex` (Unicode
  classes, `\b` semantics differ from Python `re`: verify each pattern), `phonenumber`
  (`PhoneNumberMatcher` equivalent: if the crate has no matcher, port Presidio's leniency use
  case), a public-suffix crate (pick by docs, cite).
- **Scope rule:** port **only** recognizers whose entity survives `_ENTITY_MAP`
  (`pii_presidio.py:36-51`); the rest of Presidio's registry produces spans we drop. The lane
  proves it by listing every recognizer the registry loads and which `_ENTITY_MAP` key, if any, it
  feeds.
- **Changes:** `ot-engine-text/src/pii/` per §3.2: `patterns.rs` (patterns and base scores as
  data, with Presidio attribution), `validators.rs` (Luhn, IBAN country table + mod-97, IP via
  `std::net`, SSN invalid-range rules exactly as Presidio's `invalidate_result`), `context.rs`
  (lemma lookup + enhancer), `phone.rs`, `email.rs`, `dedup.rs`, `mod.rs` (the analyzer: run
  recognizers, optional NER backend mapping GLiNER labels as `pii_presidio.py:113-123` does,
  enhancer, duplicate removal, output Presidio entity names). `Text.DetectPii`, feature `text.pii`.
  `pii_revision` = a constant bumped on any behaviour change (it joins `REDACTION_MODEL_VERSION`
  in Python's fingerprint).
- **Tests (red first):** `tests/golden_pii.rs` against the `patterns-only` oracle: identical
  `(entity, start, end)`, score |Δ| ≤ 1e-6 (red: drop the context enhancer → bank-number scores
  fall below 0.4); per-recognizer unit tests with Presidio's own test vectors (cite the file);
  a proptest that no span crosses a code-point boundary; fuzz target
  `engine/fuzz/fuzz_targets/pii_detect.rs` (pathological regex input stays under a time bound).
- **Commits:**
  1. `feat(engine): add Presidio-compatible PII pattern recognizers`
  2. `feat(engine): add PII validators for cards, IBAN, SSN and IP`
  3. `feat(engine): score PII context words like Presidio`
  4. `feat(engine): detect phone numbers and email addresses`
  5. `feat(engine): serve DetectPii over the Text service`
  6. `test(engine): fuzz the PII detector`
- **Pending wave:** XR-1 rows "PII patterns" and "PII NER".

### LR-F: gender in the engine (Wave 1 commit 8, deferred; L3-I1 engine half)

- **Model / effort:** sonnet / high. **Depends on:** L1-E merged; LR-A gender goldens.
- **Read first:** `/mnt/nvm/repos/diar-native/crates/diar-core/src/gender.rs` (whole file) and
  `ort_compat.rs`; `backend/app/services/speaker_attribute_service.py` and
  `backend/app/tasks/speaker_attribute_task.py` (crop, windows, vote); the model's
  `preprocessor_config.json`; [W1 §7.4] gender paragraph; [W3 §9]; `ot-engine-diar/src/{types.rs:97-152,stage.rs,runner.rs}`.
- **Changes:**
  1. `ot-engine-diar/src/gender.rs` (feature `gender`): `ort` CPU session; window policy =
     **Python's** (centre crop `max_clip_seconds` = 20 s default, ≥ 16,000 samples, ≤ 5 windows per
     speaker chosen as the Python task does, mean-probability vote; normalisation as the feature
     extractor); clip length from `[gender] max_clip_seconds`. CPU EP only; never the CUDA EP.
  2. Runner: after clustering, when `request_gender` and the model is present, classify from the
     job's PCM (no re-decode); fill `Diarization.gender`; `/healthz` `models_gender` reads the real
     state (replace the hard-coded `false` in `diar/health.rs:62,91`; compat route stops ignoring
     `gender`, `http/compat.rs:69-75,305`).
  3. `Embed` with `request_gender` per L3-I1's proto (if L3-I1 has not landed its proto commit,
     this lane lands it and L3-I1 drops it).
  4. Manifest `[sets.gender]` (mirror repo per D22, revision, sha256); `ot-engine-server` feature
     `gender` forwarded; `Admin.Capacity` advertises `jobs.gender`/`embed.gender` only when loaded.
- **Privacy:** the engine classifies only when the request says so; Python keeps the gates
  (`privacy.gender_inference_enabled`, user and org policy). A test proves `request_gender=false`
  never runs the session (red: ignore the flag).
- **Tests:** `ot-engine-diar/tests/gender_golden.rs` (identical labels, |Δp| ≤ 1e-3; red: skip
  normalisation); `runner_fake.rs` case for absent model → no genders, 200; compat contract test
  for `gender: true`.
- **Commits:** `feat(engine): classify speaker gender on CPU`; `feat(engine): return speaker gender from Embed`;
  `chore(engine): add the gender model set to the manifest`.
- **Pending wave:** XR-2.

### LR-G: redaction detectors on the engine, Presidio and spaCy out of Python (extends L3-H3)

- **Model / effort:** opus / high. **Depends on:** LR-C, LR-D, LR-E, L2-F; O-1 accepted (if not,
  execute only [W3 §6] unchanged). Must merge **before L3-C** (one `REDACTION_MODEL_VERSION` bump).
- **Read first:** [W3 §6] entirely; [RED] in full (three outcomes, coverage, warm-up locks);
  `pii_pool.py`, `warmup.py`, `summary_redaction.py`, `search/snippet_redaction.py`,
  `tests/redaction/`.
- **Changes (in addition to [W3 §6.3] items 2–6):**
  1. `detectors/pii_presidio.py` → `detectors/pii_engine.py`: `detect_pii` sends the same 2,000-char
     chunks to `Text.DetectPii` (batched ≤ 64), feeds the returned raw tuples to the **unchanged**
     `_spans_from_raw`. Engine unreachable / feature absent → `DetectorUnavailableError`; error
     mid-call → propagates. The `pii_use_gliner` toggle is retired only if O-1 makes GLiNER the
     NER (the setting then has nothing to choose; delete it through `env-audit` and the settings
     UI in all 12 locales, or keep it to select patterns-only, which the lane decides from O-1).
  2. `pii_pool.py` deleted (the engine pool replaces it; dead-code audit in the commit body).
  3. `warmup.py`: capability probe only; no Presidio build in the API process.
  4. `requirements.txt`, `requirements-lite.txt`, `requirements-ci.txt`: remove
     `presidio-analyzer`, `spacy`, `thinc`, `blis`, `preshed`, `cymem`, `murmurhash`,
     `en_core_web_sm`, `phonenumbers`, `tldextract`, `gliner` (nodeps), and `transformers` if
     `rg -n '^\s*(import|from) transformers' backend/app` is empty after LR-I; update
     `backend/deptry.toml`. The `preshed` cap comment goes with it.
  5. `core/redaction_defaults.py`: comments about `en_core_web_sm` behaviour rewritten as history
     with the Earnings-21 numbers from XR-1; `REDACTION_PII_LANGUAGES` unchanged (English-only
     patterns) unless XR-1 shows GLiNER multilingual recall (then a separate decision).
  6. Docs: [RED] key files and gotchas; `docs-site/docs/features/content-redaction.md` (engine
     detectors, GLiNER for names, what changed for users); `backend/CLAUDE.md` en_core_web_sm note.
- **Tests:** [W3 §6.4] plus `tests/redaction/test_pii_engine_parity.py` (fake client replays the
  LR-A goldens through `detect_and_store`; red: drop `_ENTITY_MAP`), API-process summary/snippet
  paths call the engine at `interactive` priority (fake client asserts it).
- **Commits:** [W3 §6.5] plus `feat(redaction): detect PII through the engine`,
  `refactor(redaction): delete the Presidio process pool`, `build(backend): remove Presidio and spaCy`.

### LR-H: chat reranker through the engine (replaces L3-G if O-4 is accepted)

- **Model / effort:** sonnet / medium. **Depends on:** LR-C, L2-F.
- **Read first:** `services/chat/{reranker,reranker_threads,reranker_warmup}.py`,
  `services/chat/CLAUDE.md`, `core/chat_defaults.py`, issues #1269/#1270 as cited there.
- **Changes:** `reranker.py` calls `Text.Rerank` (model id by setting; ≤ `rerank_max_pairs`,
  split in batches of 64); engine unavailable → the existing "no rerank" degrade, counted;
  `reranker_threads.py` deleted (ORT threads live in the engine), `CHAT_RERANKER_TORCH_THREADS`
  removed via `env-audit` and `.env.example`; warm-up becomes a capability probe;
  `app/scripts/{benchmark_reranker_threads,probe_torch_thread_scope}.py` deleted.
- **Tests:** `tests/unit/test_reranker_parity.py` (fake client replays goldens; identical order),
  outage degrade test (red: raise instead of degrade), the offline-guard test re-keyed with its
  allowlist line moved in the same commit.
- **Commits:** `feat(chat): rerank through the engine Text service`; `chore(scripts): delete the torch reranker probes`.

### LR-I: gender Python rewire (= L3-I1 Python half, unchanged)

Execute [W3 §9] items 2–3 and its tests against LR-F's engine side. Model / effort: sonnet / medium.

### LR-J: TEI as the default search embedder (conditional on O-3)

- **Model / effort:** sonnet / medium. **Depends on:** O-3; SE lanes merged.
- **Read first:** [EMB] (parity rules, egress); `docker-compose.embeddings*.yml`; TEI docs
  (https://huggingface.co/docs/text-embeddings-inference/cli_arguments, `supported_models`);
  `opentr.sh` overlay derivation; `scripts/model_download/`.
- **Changes:** `./opentr.sh start` loads the TEI CPU overlay by default for **new** installs
  (`--without-embeddings` opts out); `SEARCH_EMBEDDING_PROVIDER` default `remote` with the compose
  URL; existing installs switch only after `parity.run_startup_check` accepts (the existing
  mechanism); model pre-fetch into the shared HF cache so TEI starts offline
  (`EMBEDDINGS_HF_OFFLINE=1` once provisioned); docs: operations page and the provider table.
  OpenSearch ML Commons stays reachable as the fallback until v0.9.0.
- **Tests:** `test_opentr_fresh_aux_isolation.py` extended for the new default overlay; settings
  default test; the env-audit check for `.env.example`.
- **Commits:** `feat(search): default new installs to the TEI embedder`; `docs(search): document TEI as the default embedder`.
- **Pending wave:** S3a search gates (hybrid p95 ≤ +15 ms, SE-D4).

### LR-K: no-model-runtime image gate (extends L3-J)

- **Model / effort:** sonnet / high. **Depends on:** every port lane and Wave 3 deletions.
- **Changes:** L3-J's forbidden list gains `onnxruntime`, `onnxruntime-gpu`, `transformers`,
  `presidio-analyzer`, `spacy`, `thinc`, `en_core_web_sm`, `phonenumbers`, `tldextract`, `gliner`,
  `sentence-transformers` for every backend image (`Dockerfile.prod`, `.lite`, `.blackwell` if it
  survives D23); an AST test that `backend/app` imports none of them; `requirements-nodeps.txt`
  deleted when empty. Image size recorded in `docs/benchmark-results/v080/w3/images.md`.
- **Commits:** `test(build): forbid model runtimes in backend images`; `build(backend): drop the remaining model runtimes`.

### LR-L: Punkt cross-language parity (supports O-8)

- **Model / effort:** sonnet / low. **Depends on:** L2-D merged.
- **Changes:** `backend/tests/unit/test_punkt_python_rust_agree.py` reads committed sentence
  boundaries produced by `ot-engine-assemble`'s Punkt on an in-house corpus (generated by a small
  `cargo run -p ot-engine-assemble --example punkt_dump`) and asserts NLTK gives the same split
  points. Red: change one abbreviation in the dump.
- **Commit:** `test(search): hold Python and Rust sentence splitting identical`.

### LR-M (optional, v0.8.x): gender from speaker embeddings, a measurement spike

- **Model / effort:** sonnet / medium. **Depends on:** XR-2 results; Wave E vectors.
- **Question:** does a logistic head on the 256-d WeSpeaker centroids (already computed on the
  GPU for every speaker) match wav2vec2's accuracy on AMI? If yes, the 380 MB model and its CPU
  pass go away. Train on AMI train split sex labels only (CC BY 4.0), test on AMI test; report
  accuracy with a 95% CI. No production code; a report and, if positive, an owner decision.

### LR-N (v0.9.0 proposal, not briefed here): native encoders on cudakit

A track `ot-encoder` mirroring `ot-whisper`: BERT, DeBERTa-v3, XLM-R and wav2vec2 forward passes
from safetensors on cudakit (`MatmulPlan` attention, LayerNorm/GELU kernels shared with
`ot-whisper`; sam3rs' native CLIP text encoder and BPE tokenizer as the closest blueprint), the
same goldens as gates, CPU path kept on `ort`. Decide after GN (O-7).

### 8.13 Coordinator legs

| Leg | When | What | Where |
|---|---|---|---|
| **XR-0** | **before any Python model path is deleted**, ideally inside M0 | Baseline on the torch path: redaction scan wall time and RSS for the 300-segment set and one 1 h transcript (pool on and off), Presidio build time in the API process, toxic-bert cold load, gender task seconds per speaker, rerank p50/p95 for a 40-candidate pool, API RSS after first rerank | CPU only; the v0.7.0 / M0 stack; results in `docs/benchmark-results/v080/d21/baseline.md` |
| **X3** (extended) | after LR-A merges | [W3 §4.7] plus the LR-A subcommands; lock `[sets.text]`, `[sets.rerank]`, `[sets.gender]` hashes with `./opentr.sh engine models lock --set <name>` and commit (`chore(engine): lock the text, rerank and gender model hashes`) | CPU |
| **XR-1** | S3a | Text real-data parity and accuracy, §3.4 rows (toxicity, PII patterns, PII NER on Earnings-21, reranker), with `OT_TEST_MODELS_DIR` set | CPU; engine container |
| **XR-2** | S3a | Gender on the AMI test split: oracle vs engine labels; accuracy vs `participants.xml` | CPU; engine container |
| **XR-3** | S3a | Throughput and RSS vs XR-0: segments/s per detector, scan wall time, API p95 for summary/snippet masking, engine RSS with the default set, cold start per model | CPU |
| **XR-4** | S3b | Image sizes, cold start of backend containers, `docker history` of the backend image | — |

Results go to `docs/benchmark-results/v080/d21/` (one file per leg, dated). Tier B data: numbers
in `.claude/work/` only.

### 8.14 Merge order

LR-A → (X3) → LR-B → LR-C → LR-D → LR-E → LR-F → (S3a code batch) LR-G → LR-H → LR-I → L3-C →
S3a + XR-1..XR-3 → Wave 3 deletions → LR-K → S3b + XR-4. LR-J and LR-L merge whenever green.
One `backend/app/` batch at a time, outside measurement windows (root `CLAUDE.md`).

---

## 9. Owner decisions

| ID | Question | Recommendation | Consequence |
|---|---|---|---|
| **O-1** | Replace spaCy `en_core_web_sm` NER with GLiNER-PII in Rust, so Presidio and spaCy leave Python? | **Yes**, gated by XR-1: recall per class ≥ spaCy on Earnings-21 and the latency bars of §3.4. If the latency gate fails, keep spaCy in Python for NER only (patterns still move) | Different (better-recall) name/org/location masking; cached spans re-detected in the single version bump; −0.2 GB image; lite gains PII |
| **O-2** | `gline-rs` pins `ort` rc.9: carry a local patch (like avencera's crates) or port its span-mode pipeline? | **Local patch first** (LR-B), held-PR rule as for avencera; port only if the patch exceeds ~400 lines | A third patched upstream to rebase |
| **O-3** | Make TEI (Rust) the default search embedder, so no libtorch runs in OpenSearch? | **Yes for new installs in v0.8.0**; existing installs switch after the parity check accepts; ML Commons kept as fallback until v0.9.0. This overrides SE-D5 | +1 container (~0.5–1 GB RAM [E]); OpenSearch no longer needs ML Commons models or their 419 MB libtorch |
| **O-4** | Serve the chat reranker from the engine (Rust) instead of Python `fastembed` (L3-G)? | **Engine** | Chat rerank depends on the engine (degrades to no rerank); Python loses `onnxruntime` entirely |
| **O-5** | Enable gender in the CPU/lite engine build (D9 said off)? | **Yes**: the runtime is already there for Silero; the model is lazy | 380 MB model download for lite users who enable gender |
| **O-6** | Gender clip policy: Python's 20 s or diar-native's 5 s? | **20 s** for parity; any change only with AMI evidence (LR-M/XR-2) | Slower CPU pass than 5 s; no accuracy change |
| **O-7** | "Fully Rust": accept ONNX Runtime (C++) through `ort` for the small models in v0.8.0, with native cudakit encoders in v0.9.0? | **Yes.** Native encoders after GN, reusing `ot-whisper`'s kernels (LR-N) | v0.8.0 keeps one C++ runtime (ORT) beside CT2-on-CPU (D19) |
| **O-8** | NLTK (Punkt for search chunks, Snowball, stopwords) stays Python in v0.8.0? | **Yes**, held equal to the Rust Punkt by LR-L | `nltk` stays (pure Python, no ML runtime) |
| **O-9** | Profanity and custom words stay a read-time Python regex? | **Yes.** Revisit DV-9: with Rust detectors in the engine, live captions could be masked in the engine instead of withheld (v0.8.x) | No change; a follow-up issue for live masking |
| **O-10** | The name→gender lookup (`global-gender-predictor`) stays Python? | **Yes** (a table lookup, no model runtime); verify the WGND 2.0 data licence [U] | — |
| **O-11** | Host our ONNX exports (gender, toxicity tokenizers, rerankers, GLiNER if the upstream file fails parity) in the project HF org (D22)? | **Yes**, one repo per model, revision + sha256 pinned, NOTICE and card links | Needs the org (D22 is already a pending owner action) |
| **O-12** | Dataset terms: use civil_comments (CC0) and Nemotron-PII (CC BY 4.0) as tier A; textdetox (openrail++) tier B; accept Jigsaw Multilingual's Kaggle terms for pt/tr? | **Yes / yes / no** (pt and tr parity through the in-house synthetic set only) | pt/tr toxicity measured on fixtures, not real data |
| **O-13** | Gender from WeSpeaker embeddings (LR-M) if it matches wav2vec2? | **Run the spike in v0.8.x**, decide on its numbers | Possible removal of the 380 MB model |

---

### Owner answers, 2026-12-05 (final; supersedes an earlier same-day note)

- **Nothing is deferred to v0.9.0 (answers O-7).** v0.8.0 delivers the full Rust pipeline end to end:
  all ML, all audio and media processing, and the backend's ML and GPU tasks, on the GPU at full use.
  That **includes the native encoder track (LR-N)**: every GPU model (Whisper, diarization and
  embeddings, gender, toxicity, GLiNER, the reranker, search embeddings) runs on our Rust GPU kernels in
  v0.8.0, reusing `ot-whisper`'s kernels and cudakit. `ort` is allowed only as a stepping stone inside the
  milestone, or for CPU-only small models where measurement shows no GPU gain; it is not the v0.8.0 end state
  for any GPU model.
- **spaCy (answers O-1):** spaCy is **not** replaced by GLiNER. The same `en_core_web_sm` NER runs in
  Rust in v0.8.0 with **exact entity parity** against Python spaCy on Earnings-21 (same spans, same
  labels). There is no Python fallback in the end state; parity failures are bugs to fix inside the
  milestone.
- **GLiNER, gender and the other models:** Rust in v0.8.0 (LR-B, LR-F and the rest). O-2 (local
  `gline-rs` patch) and O-6 (20 s gender crop) follow the recommendations.
- **Validation:** baseline-3 (three whole files, `v080_open_issues_and_m0_schedule.md` §4) through
  v0.7.0 and through the Rust path, re-run after every improvement. No multi-hour soak runs.
- O-3, O-4, O-5 and O-8 to O-13: still open; the recommendations stand until the owner answers,
  read in the light of "full Rust in v0.8.0" (so O-8 NLTK and O-9 profanity move to Rust too unless
  the owner says otherwise).

## 10. Standards applied and how each is checked

| Standard | Applies to | Check |
|---|---|---|
| Docs before code; libraries before hand-rolling | all | `Docs:` trailer; hand-written code justified in the commit body (LR-E port: no Rust Presidio exists; LR-D port only via O-2) |
| Rust gates | LR-B..LR-F | `scripts/engine-cargo-hook.sh fmt|clippy|test|doc|deny`; workspace lints (`unwrap_used`, `expect_used`, `panic` denied) |
| Layering | LR-C | `ot-engine-server/tests/layering.rs` |
| Contract generated from code | LR-C..LR-F | `scripts/gen-engine-proto.sh --check` (drift hook); `test_engine_contract_mapping.py` |
| Python gates | LR-A, LR-G..LR-L | ruff, mypy (hook-mirrored pins), bandit; `deptry`; `scripts/safe-precommit.sh run --files` |
| Tests that can fail | all | red-first named per lane; `python3 scripts/audit-tests.py backend/tests` |
| Bounds and timeouts | `Text` service | batch ≤ 64, text ≤ 2,000 code points, admission, gRPC deadlines from Python |
| Privacy fail-closed | LR-F, LR-G | three-outcome tests; gender gate test |
| i18n | LR-G (if a setting is retired), LR-J docs/UI | `npm run check:i18n` |
| Env/config | LR-G, LR-H, LR-J | `env-audit` skill; `.env.example` |
| Licences | all new crates and models | `cargo deny`, `engine/about.toml`, NOTICE, model cards |
| Cleanup | all | worktree removed, `cargo clean`, tool venvs in `.claude/tmp/` deleted |

---

## 11. Not verified in this pass

- Whether `knowledgator/gliner-pii-base-v1.0`'s `onnx/model.onnx` is fp32 and loads in gline-rs
  span mode (architecture variant) — X3 / LR-D.
- `cross-encoder/ms-marco-MiniLM-L-6-v2` revision, licence and upstream ONNX (HF API returned a
  non-JSON response twice) — LR-A.
- Nemotron-PII licence inside the artefact (card metadata says CC BY 4.0) and its entity set — LR-A.
- spaCy lookup-table licence for the lemma port — LR-E.
- WGND 2.0 licence — O-10.
- Size of `en_core_web_sm` in the image (below the top-32 list, so < 16 MB) — XR-4.
- All [E] numbers in §5 and §6.4 — XR-3, XR-4.
- `fastembed` (Rust) 7.8.0 pins `ort =2.0.0-rc.15` [S]; it is the fallback for LR-C's rerank and
  for any embedding the engine might serve later, not used by this plan.
