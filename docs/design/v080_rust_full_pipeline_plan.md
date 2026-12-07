# v0.8.0: the full Rust pipeline, execution plan (every model on our own kernels)

- **Date:** 2026-12-05 (revision 1). Planning pass only: no code, no build, no GPU, no commit.
- **Status:** executable. Every lane in §7 and §11 can be handed to a fresh agent that reads this
  file and the files it names. §11 holds the briefs for the lanes to launch tonight.
- **Supersedes in part:** `docs/design/v080_rust_model_coverage_plan.md` ([COV]). [COV] stays the
  reference for the inventory (§2), the Python call sites (§1.1), the contract sketch (§3.3), the
  datasets and licences (§4, §6.2) and the Presidio port detail (LR-E). Everything this plan
  changes is listed in §9.
- **Parent and sibling documents (cited, not repeated):** [WN] `v080_opt_wn_native_whisper_plan.md`
  (kernel areas §2.4, parity metric and K-1 §3.2, legs §3.4, lane rules §5.0) · [M0]
  `v080_open_issues_and_m0_schedule.md` (host rules §1, baseline-3 §4) · [TR] `v080_tracker.md` ·
  [MP] `v080_optimization_plan.md` · [W1] `v080_opt_wave1_plan.md` (crate map §2.1) · [W2]
  `v080_opt_wave2_plan.md` · [W3] `v080_opt_wave3_plan.md` · [EMB]
  `backend/app/services/embeddings/CLAUDE.md` · [RED] `backend/app/services/redaction/CLAUDE.md`.
- **Evidence tags:** **[M]** measured or inspected by this pass on this host · **[S]** read in
  source at the path given · **[E]** estimate · **[U]** not verified, with who verifies it.

---

## 0. Summary

1. **End state.** Every GPU model of the app runs on our own Rust GPU code: cuda-oxide kernels
   built by `cudakit-build`, GEMMs as cuBLASLt `MatmulPlan`s through cudakit, weights read from
   safetensors, no ONNX Runtime, no PyTorch, no CTranslate2 on the GPU. The small sequential
   models (spaCy `en_core_web_sm`, Silero VAD) and the rule engines (Presidio's recognizers) run
   as **CPU Rust**, which owner rule 1 allows where a measurement shows no GPU gain (§3.1 says
   which measurement). The backend image loads no model at all.
2. **Already native or in flight:** Whisper (`ot-whisper`, all seven kernel areas built, K-1
   passed most rows [TR]); diarization and speaker embeddings (speakrs 0.8.1 native CUDA through
   `ot-engine-diar`, built in L1-E); Parakeet and Nemotron streaming (scriptrs, planned in W2/W4);
   the voiceprint top-k kernel (`ot-engine-kernels` area `topk`).
3. **New in this plan:** a shared kernel project **`nn`** (crate `ot-nn`) for the transformer
   encoder kernels that `ot-whisper` does not already have; a model runtime **`ot-encoder`**
   (BERT, RoBERTa/XLM-R, DistilBERT, MPNet, DeBERTa-v2, wav2vec2 families) on which gender,
   toxicity (EN and multilingual), GLiNER-PII, both rerankers and all seven search embedders
   run; a **CPU Rust spaCy** (`ot-spacy`, `ot-spacy-nn`) reproducing `en_core_web_sm` 3.8.0's
   full pipeline with exact parity; a **CPU Rust Presidio** (`ot-pii`); the engine **`Text`**
   service (`ot-engine-text`) and an OpenAI-compatible `/v1/embeddings` route; native Silero
   (scriptrs' pure-Rust Silero, which removes ONNX Runtime from the engine); cross-file speaker
   clustering and media renditions in the engine.
4. **Kernel reuse.** The encoders reuse `ot-whisper`'s `wenc_layernorm`, `wenc_add_layernorm`,
   `wgelu_erf`, `wenc_fill_bias` and `wattn_enc_flash_f16` unchanged (wav2vec2 calls the flash
   kernel as is: head width 64, scale 1/8, uniform length). New kernels are only what no existing
   area does: embedding gather + layer norm, length-masked flash attention (head width 64 and 32),
   attention with relative bias (MPNet buckets; DeBERTa c2p/p2c), 1-D im2col with any kernel and
   stride, per-channel group norm, pooling and small heads, a generic-width LSTM, GLiNER's span
   gather (§3.2).
5. **Validation is baseline-3 extended per model** (§5): the three whole audio files for every
   audio model, and for every text model a small fixed set of whole documents (Earnings-21 for
   spaCy and Presidio, as the owner named it). One command, `scripts/model_parity/run-model-parity.sh`,
   re-runs the Rust side against cached Python oracle outputs after every improvement.
6. **VRAM** (§6): every GPU model co-resides on the 12 GB RTX 3080 Ti at full pipeline load,
   about **10.5 GB [E]**, because weights are resident and the text encoders share one
   activation arena. A coordinator leg (V-1) measures it before the end of the milestone.
7. **27 lanes (plus the conditional RF-E6) in five waves** (F0..F4), at most 6 at a time,
   beside the WN stream (§7). The shared
   kernel work (RF-K0) and the CPU-only ports start tonight (§11).
8. **Python leaves:** about 7.6 GB of the 9.2 GB backend image goes; the backend image becomes
   roughly **1.3–1.6 GB [E]** and the GPU/CPU split of backend images disappears (§8).
9. **Seven new owner decisions (FD-1..FD-7) plus the old O-12 remain** (§10), each with a
   recommendation; none blocks the first wave.

---

## 1. Owner rules (final, 2026-12-05) and what each changes

| Rule | Consequence in this plan |
|---|---|
| 1. Nothing deferred to v0.9.0; every GPU model on our own Rust GPU kernels; `ort` only as a stepping stone or for CPU-only small models where measurement shows no GPU gain | LR-N ([COV] §8) is in v0.8.0 as RF-K0..K2 and RF-E1..E5. The `ort` text runtime of [COV] LR-B/C/D/F/H is dropped (FD-2: no `ort` stepping stones at all; the Python path is the stepping stone, and it is also the oracle). WN's bridge retirement (LN-E) is mandatory in v0.8.0: [WN] DN-5 / D20 cut line no longer applies |
| 2. spaCy kept, never replaced by GLiNER; `en_core_web_sm` NER in Rust with exact entity parity on Earnings-21; no Python fallback | [COV] O-1 is reversed. RF-S1..S3 port the **whole** pipeline Presidio uses (tokenizer, tok2vec, tagger, parser, attribute ruler, lemmatizer, NER), because Presidio reads lemmas and the attribute ruler reads parser labels (§4.1). GLiNER stays the opt-in name recogniser it is today |
| 3. Validation = baseline-3, per model a small fixed real-data parity set and one re-runnable command; no multi-hour soaks, no clip subsets | §5. [WN] pipeline legs on AMI test-16 and the ladder are replaced by baseline-3; [WN] §7 step 2's 24-hour soak is replaced by baseline-3 + all-model parity + the test wave. O200 stays only as the kernel/stage debugging set of the K-legs (minutes, not a gate) |
| 4. GPU 1 (3080 Ti, 12 GB, sm_86) only; GPU 0/2 belong to another project; co-residency within 12 GB with a budget table | §6. Every leg sets `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1` and follows [M0] §1 (`flock` on `~/host-coord/heavy.lock`). [WN]'s "GPU 2 when idle" and the root `CLAUDE.md` line about GPU 2 are overridden for this milestone |

---

## 2. What exists today (inputs this plan builds on)

| Piece | State | Source |
|---|---|---|
| `engine/kernels/ot-whisper-kernels` areas `wenc`, `wgelu`, `wattn`, `wdec`, `wsearch`, `walign`, `wmel`: `state = "built"` | built; K-1 on the 3080 Ti passed most rows, eight rows revised under the scaled-excess metric | `engine/kernels/manifest.toml` [S], [WN] §3.2, [TR] |
| `ot-whisper` runtime: export, loader (`st.rs` mmap safetensors, `weights.rs`), `parity/` (ulp, rel-L2, scaled excess, tolerance file), `reference/` (FP32 host references), lane, search | merged (LN-A, B1–B4, C1–C3) | `engine/crates/ot-whisper/src/` [S] |
| `ot-engine-kernels` area `topk` (`topk_chunks`, `topk_merge`) | built | `engine/kernels/manifest.toml` [S] |
| speakrs 0.8.1 native CUDA: kernels `sincnet`, `lstm`/`lstmproj` (BiLSTM, hidden fixed at 128), `segdense`, `wideconv`, `resnet`, `fbank`, `fbankdft`; feature `cuda-rtx30` = sm75+sm80 kernels with no cuDNN/cuBLAS ("driver-only"), `cuda` adds the cuDNN/cuBLAS fallback | used by `ot-engine-diar` (`load.rs` maps `ExecutionMode::{Cuda,CudaFast,Cpu}`) | `/mnt/nvm/repos/speakrs` @ `f359ab1` `Cargo.toml` features, `crates/speakrs-cuda-kernels/src/lstm.rs:60` (`HIDDEN = 128`) [S] |
| scriptrs: Parakeet/Nemotron on cudakit; **pure-Rust CPU Silero v5/v6** (`src/native/silero.rs`, `pub(crate)`), whose header records why it is CPU: "graph-captured cuBLAS product plus cell kernel took 3.2 µs a step, against 2.6 µs for the whole CPU step" on an RTX 5090 | Parakeet planned (L2-A); Silero not used yet | `/mnt/nvm/repos/scriptrs` @ `fdc42fd` (crate pin 0.5.1 = `859cea0`) [S] |
| cudakit 0.3.0: `KernelArea::variants` may embed any crate's PTX lookups; `Runtime<K>` owns one stream; `LibraryPolicy::DriverOnly` vs `Allowed`; `MatmulPlan` F16/BF16 with FP32 accumulation and persisted algorithms | in use | `/mnt/nvm/repos/cudakit` @ `ba44686`, `docs/guide.md` §2–§6 [S] |
| `ot-engine-vad` Silero on `ort =2.0.0-rc.15` (`load-dynamic`) | built (L2-0); open issue I6: no `libonnxruntime` shipped | `engine/crates/ot-engine-vad/src/silero.rs` [S], [M0] §2 I6 |
| `ot-engine-diar` feature `gender = []` placeholder; `/healthz` hard-codes `models_gender: false` | not built | `engine/crates/ot-engine-diar/Cargo.toml`, `ot-engine-server/src/diar/health.rs` [S] |
| Host venv `backend/venv` (Python 3.12) has torch 2.11.0, transformers 5.10.4, sentence-transformers 5.7.0, gliner 0.2.30, presidio-analyzer 2.2.366, spaCy 3.8.18, thinc 8.3.14, `en_core_web_sm` 3.8.0, with the `.pyx`/`.pxd` sources of spaCy, thinc and murmurhash | usable by lanes for **CPU** oracles, no install | `backend/venv/lib/python3.12/site-packages/` [M] |
| Hugging Face cache in the main checkout: gliner-pii-base-v1.0 (`pytorch_model.bin`, `onnx/`, `tokenizer.json`, `spm.model`), Common-Voice-Gender-Detection@`ebbf4129`, toxic-bert@`4d6c22e7`, ms-marco-MiniLM-L-6-v2 (`refs/main` = `233902d25c440f23af6f7d6e94d2946bac0bee0a`), all-MiniLM-L6-v2@`1110a243` | present | `/mnt/nvm/repos/transcribe-app/models/huggingface/hub/` [M] |
| `scripts/wn_oracle/run-baseline3.sh` | being written in lane `v080-ln-bench` (not on `release/v0.8.0` yet) | [M0] §4 [U: lane state] |
| `tools/model-export/` ([W3] L3-H1) | does not exist | [M] |

Facts read for this plan that matter later:

- `en_core_web_sm` 3.8.0 runs `tok2vec, tagger, parser, attribute_ruler, lemmatizer, ner`
  (`senter` disabled). The NER has **its own** tok2vec (`MultiHashEmbed` over NORM, PREFIX,
  SUFFIX, SHAPE, rows 5000/1000/2500/2500, width 96; `MaxoutWindowEncoder` depth 4, window 1,
  maxout pieces 3) and a `TransitionBasedParser.v2` (hidden 64, maxout pieces 2, `use_upper`),
  18 labels, 74 moves. The shared tok2vec feeds tagger (50 tags) and parser (106 moves) and adds
  SPACY and IS_SPACE attributes [M: `config.cfg`, `spacy.load` introspection].
- The attribute ruler matches on `TAG`, `LOWER`, **`DEP`** (13 patterns) and `IS_SPACE`, and sets
  `POS`, `MORPH`, **`LEMMA`** (70 patterns), `DEP`, `TAG`; the lemmatizer is in `rule` mode with
  tables `lemma_rules`, `lemma_exc`, `lemma_index`; the vocab carries `lexeme_norm`; the
  tokenizer has 1,347 special-case rules and a `url_match` [M].
- Presidio's `SpacyNlpEngine` loads the full model (`spacy.load(model_name)`), reads
  `token.lemma_`, `token.idx`, `doc.ents`, `vocab[w].is_stop`, `is_punct`
  (`presidio_analyzer/nlp_engine/spacy_nlp_engine.py:75,181,189,201-213,228`) [S].
- gliner-pii-base-v1.0: DeBERTa-v2 (`deberta-v3-small`: 6 layers, 768, 12 heads, 256 position
  buckets, `pos_att_type = [p2c, c2p]`, `share_att_key`, `layer_norm_eps = 1e-7`, vocab 128,003),
  `has_rnn = true` (BiLSTM), `span_mode = markerV0`, `max_width = 12`, `subtoken_pooling = first`,
  `words_splitter_type = whitespace` [M: cached `gliner_config.json`].
- Gender model: `Wav2Vec2ForSequenceClassification`, 12 layers, 768, 12 heads (width 64),
  `feat_extract_norm = group`, `do_stable_layer_norm = false` (post-LN), conv kernels
  `[10,3,3,3,3,2,2]`, strides `[5,2,2,2,2,2,2]`, no conv bias, positional conv 128 wide in 16
  groups, `classifier_proj_size = 256`, labels `female, male`; feature extractor
  `do_normalize = true`, 16 kHz [M: cached config]. This settles [COV] §6.3 item 3.
- toxic-bert: `BertForSequenceClassification`, 12 layers, 768, `multi_label_classification`,
  six labels [M: cached config].

---

## 3. Per model and stage

### 3.1 Summary table

"Reused" kernels are `ot-whisper`'s, named by entry point ([WN] §2.4). "New" kernels are the
`nn` project's (§3.2). GEMMs are cudakit `MatmulPlan`s (F16 operands, FP32 accumulation) and are
not listed. Thresholds are provisional [E]: the first leg records the measured agreement × 2 as
[WN] §3.2 does, and a limit is never loosened without a written reason in the tolerance file.

| # | Model / stage | End-state runtime | Stepping stone until parity | Kernels reused | Kernels new | Parity oracle | Fixed parity set (§5.2) | Metric and threshold | VRAM resident [E] | Lanes |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Whisper (turbo, large-v3, distil-large-v3.5, small/base/tiny, CrisperWhisper) | native `ot-whisper` | CT2 bridge (ct2rs) on GPU until GN; LN-E retires it in v0.8.0. CPU/lite: CT2 int8 (D19, FD-3) | all 29 [WN] entries | none | faster-whisper 1.2.1 / CT2 4.8.4; `transformers` 5.10.4 FP16 ([WN] §3.1) | baseline-3 (pipeline); O200 (kernel/stage debugging only) | [WN] §3.2 kernel rows; baseline-3 per file: WER ≤ v0.7.0 + 0.3 pp, share of word starts within 100 ms ≥ v0.7.0 − 1 pp, wall time ≤ v0.7.0 | turbo 1.62 + lane 1.1 (G 8, W 5) | WN: LN-C4, C5, D, H, K, E |
| 2 | Parakeet TDT 0.6B v3, TDT-CTC 110M | scriptrs CUDA (cudakit) | — | scriptrs kernels | none | NeMo reference per [W2] L2-A | baseline-3 | as [W2] L2-A (accuracy, not token parity: a different model) | 1.2 + 1.0 | W2 L2-A, L2-J |
| 3 | Nemotron streaming (live) | scriptrs `StreamingModel` | — | scriptrs kernels | none | per [W4] | live replay of baseline-3 file 2 | per [W4] | 1.7 (evictable class `live`) | W4 |
| 4 | Silero VAD v6 | **CPU Rust** (scriptrs' native Silero) | current `ort` CPU session (L2-0) | — | none | the `ort` session on `silero_vad_v6.onnx` (same weights) and faster-whisper's Python VAD | baseline-3 audio | per-window probability \|Δ\| ≤ 1e-4; identical speech regions on all three files | 0 | RF-V |
| 5 | pyannote segmentation-3.0 (community-1) + WeSpeaker ResNet34 + PLDA/VBx | speakrs 0.8.1 native CUDA, `cuda-rtx30` (driver-only) | — (built) | speakrs kernels | none | v0.7.0 pyannote path | baseline-3 | DER through the app per [MP] §8.2 rows; I12 (DER 0.28 vs 0.15) triaged in M0 | ≤ 1.5 | done (L1-E); M0 |
| 6 | **Gender** wav2vec2-base (`prithivMLmods/Common-Voice-Gender-Detection@ebbf4129`) | native `ot-encoder` family `wav2vec2` | Python `speaker_attribute_service.py` (live until RF-R3) | `wenc_layernorm`, `wenc_add_layernorm`, `wgelu_erf`, `wenc_fill_bias`, `wattn_enc_flash_f16` | `nconv_im2col1d`, `nconv_groupnorm_time`, `nconv_grouped` (positional conv, 16 groups), `npool_mean`, `nhead_softmax` | `transformers` FP32 CPU with `Wav2Vec2FeatureExtractor(do_normalize)`, the 20 s centre crop and the task's vote (`speaker_attribute_service.py:29,134`, `tasks/speaker_attribute_task.py`) | baseline-3 speakers (Karpathy 1, ES2004a 4, IS1009a 4) at the Python task's windows | per-clip \|Δp\| ≤ 2e-3; identical label per speaker | 0.19 + arena | RF-E5, RF-G, RF-R3 |
| 7 | **Toxicity EN** `unitary/toxic-bert@4d6c22e7` | native `ot-encoder` family `bert` | Python `detectors/toxicity.py` (live until RF-R1) | layer norms, GELU, fill-bias | `nembed_ln`, `nattn_flash_lens_h64`, `npool_cls_tanh`, `nhead_sigmoid` | `transformers.pipeline(top_k=None, truncation=True, max_length=512)` FP32 CPU ([COV] §1.1) | civil_comments 1,000 (CC0) + baseline-3 and E21-5 transcripts | per-label \|Δ\| ≤ 2e-3; identical flags at 0.5/0.7/0.9 except listed ties within 2e-3 of a threshold | 0.22 + arena | RF-E2, RF-R1 |
| 8 | **Toxicity multilingual** `unitary/multilingual-toxic-xlm-roberta@4ad6f5c1` | `ot-encoder` `bert` (RoBERTa variant: position offset `padding_idx + 1`, one token type) | as 7 | as 7 | as 7 | as 7 | textdetox 200 per language (tier B, local only) + in-house pt/tr fixtures (O-12) | as 7 | 0.56 + arena | RF-E2, RF-R1 |
| 9 | **Presidio recognizers** (EMAIL, PHONE, US_SSN incl. our custom pattern, CREDIT_CARD, IBAN, IP, US_BANK_NUMBER; context enhancer; dedup) | **CPU Rust** `ot-pii` | Python Presidio (live until RF-R1) | — | — | Presidio 2.2.366 with our `_build_analyzer` (`pii_presidio.py:68-135`), raw results before `_spans_from_raw` | PII synthetic 300 + E21 full + baseline-3 transcripts + Nemotron-PII 500 | identical `(entity, start, end, recognizer)` on every chunk; score \|Δ\| ≤ 1e-9 | 0 | RF-P1, RF-P2 |
| 10 | **spaCy `en_core_web_sm` 3.8.0** (whole pipeline) | **CPU Rust** `ot-spacy` + `ot-spacy-nn` | Python spaCy inside Presidio (live until RF-R1) | — | — | spaCy 3.8.18 / thinc 8.3.14 | **Earnings-21, all 44 transcripts** + baseline-3 transcripts + tokenizer adversarial set | **exact**: identical tokens (text, code-point idx, whitespace), tags, heads, deps, POS, morph, lemmas and entities `(start, end, label)` on 100% of documents | 0 | RF-S1, S2, S3 |
| 11 | **GLiNER-PII** `knowledgator/gliner-pii-base-v1.0@61726e0a` (opt-in) | native `ot-encoder` family `deberta-v2` + GLiNER head | Python `GLiNERRecognizer` (live until RF-R1) | layer norms, GELU, fill-bias, `wenc_softmax_rows` (LN-K) | `nembed_ln`, `nattn_deberta_rel`, `nlstm_recurrence`, `nspan_first_subtoken`, `nspan_markerv0`, `nhead_sigmoid` | gliner 0.2.30 through Presidio's recognizer with our config (`flat_ner=False`, `multi_label=True`, the label mapping) | E21-5 + PII synthetic 300 | identical span set after the threshold, except listed spans whose oracle score is within 2e-3 of it; score \|Δ\| ≤ 2e-3 | 0.28 + LSTM 0.01 + arena | RF-K1, K2, E3, E4, R1 |
| 12 | Chat reranker `cross-encoder/ms-marco-MiniLM-L-6-v2@233902d2` (BERT, 384 wide, 12 heads of **32**) | `ot-encoder` `bert` | Python `CrossEncoder` (live until RF-R2) | as 7 | `nattn_flash_lens_h32` | sentence-transformers 5.7.0 `CrossEncoder.predict` FP32 | 50 in-house query pools over baseline-3 + E21-5 chunks | logits \|Δ\| ≤ 2e-2; identical order except adjacent pairs whose oracle gap < 2e-2 | 0.05 + arena | RF-E2, RF-R2 |
| 13 | `BAAI/bge-reranker-v2-m3@953dc6f6` (XLM-R large: 24 layers, 1024, heads of 64) | `ot-encoder` `bert` (RoBERTa variant) | as 12 | as 7 | as 7 | as 12 | as 12 | as 12 | 1.14 + arena (opt-in; class `bulk`) | RF-E2, RF-R2 |
| 14 | **Search embeddings**: MiniLM-L6 / L12 / multi-qa-MiniLM-L6 / multilingual MiniLM-L12 (heads of 32), all-distilroberta-v1, distiluse-base-multilingual-cased-v1 (+ Dense 768→512 tanh), all-mpnet-base-v2 (relative bias, 32 buckets) (`core/embedding_models.py:111-210`) | `ot-encoder` families `bert` and `mpnet`, served as OpenAI-compatible `/v1/embeddings` by the engine | OpenSearch ML Commons (libtorch 2.5.1 inside OpenSearch, today's default) and TEI (`remote`): both retired (FD-7) | as 7 | `nattn_flash_lens_h32`, `nattn_flash_relbias_h64` (MPNet), `npool_mean`, `npool_l2norm` | sentence-transformers 5.7.0 FP32 with each model's `modules.json` pooling | [EMB] parity probe + baseline-3 and E21-5 chunks at the 128-token window + 100 in-house queries | cosine ≥ 0.9999 per chunk ([EMB] bar; FP32 final layer or FP32 mode if FP16 misses it [U]); identical top-10 neighbours for the 100 queries | 0.05–0.22 + arena | RF-E2, RF-E3, RF-R4 |
| 15 | Voiceprint top-k (live) | `ot-engine-kernels` `topk` | — | — | — | numpy | — | as L4-G | 0.05 per 100k speakers | done |
| 16 | **Cross-file speaker clustering** (`services/clustering/similarity.py`: FP16 GPU GEMM above N, scipy `linkage(method="complete")`, `fcluster`) | engine: cudakit FP32 GEMM tiles + `kodama` complete linkage (the crate speakrs uses, `src/clustering/ahc.rs`) | Python (live until RF-R5) | — | none (`topk`-style tiling in the runner) | the Python function at FP32 on CPU | fixed vector set: every speaker embedding of baseline-3 plus AMI test speakers (generated once, stored outside git) | identical cluster labels; merge heights \|Δ\| ≤ 1e-6 | tiles ≤ 64 MB | RF-C, RF-R5 |
| 17 | Voiceprint similarity (`similarity_service.py`, torch cosine on two vectors) | numpy (not a model runtime) | — | — | — | — | unit tests | equal to 1e-7 | 0 | RF-R5 |
| 18 | Punkt for search chunks (`services/search/sentence_splitter.py`) | engine `Text.Sentences` on `ot-engine-assemble/src/punkt` (L2-D port) | NLTK | — | — | NLTK `punkt_tab` | baseline-3 + E21 transcripts | identical boundaries on 100% of documents | 0 | RF-N |
| 19 | Snowball stemmer, stopwords, profanity word list, name→gender table (WGND) | stemmer and stopwords: engine (`text.lexical`, NLTK-R, done); profanity list and name→gender table: stay as Python pure data (FD-5 outcome below) | — | — | — | — | — | — | 0 | FD-5 |
| 20 | Decode, waveform peaks, thumbnails, playback renditions, media redaction | engine: sandboxed FFmpeg child (`ot-engine-audio`, [CR] §3.6), waveform (L2-F), Media.Redact ([W3]), thumbnails and renditions (RF-M) | Python FFmpeg CLI tasks | — | — | the Python tasks' outputs | baseline-3 media | identical peaks (±1 in the stored quantisation), thumbnail dimensions and timestamps, rendition probe fields | 0 | RF-M, L2-F |
| 21 | LLM features, cloud ASR | external, unchanged | — | — | — | — | — | — | — | out of scope |

**The CPU-only rows and the measurement behind them (owner rule 1).** Silero: scriptrs' measurement
above, re-measured by RF-V on the 3080 Ti as µs per 32 ms window for the CPU path, recorded
beside the `ort` number. spaCy: widths 96 (tok2vec) and 64 (parser hidden), and a greedy
transition loop with one dependent step per action, so a GPU path is a launch per action; RF-S3
records µs per token and documents per second on E21 (target [E]: under 30 s for all 44
transcripts on 4 threads) beside spaCy's own number. Presidio: regular expressions and validators,
no model.

**spaCy throughput, measured by RF-S3 [M] (2026-12-05, CPU, `nice -n 19` on the shared host at
1-minute load 22–35, release build, `examples/spacy_pipeline.rs` and `tests/pipeline.rs`; outputs
identical to spaCy on every document):**

| Set | Runtime | Threads | Wall | µs per token | Documents per second |
|---|---|---|---|---|---|
| E21, the 44 whole transcripts (445,181 tokens) | spaCy 3.8.18 `nlp(text)` | 1 | 97.7 s | 219.4 | 0.45 |
| same | `ot-spacy` `Language::pipe` | 1 | 56.7 s | 127.4 | 0.78 |
| same | `ot-spacy` `Language::pipe` | 4 | 15.3 s | 34.5 | 2.9 |
| E21, 3,062 turns + 44 transcripts (887,344 tokens) | spaCy 3.8.18 `nlp(text)` | 1 | 138.7 s | 156.3 | 22.4 |
| same | `ot-spacy` `Language::pipe` | 4 | 28.1–28.9 s | 31.7–32.6 | 107–110 |

The < 30 s target for the 44 transcripts on 4 threads is met with room (15.3 s); one Rust thread
is 1.7× spaCy's single thread. `pipe` hands the longest documents out first, so one long
transcript does not finish alone at the end.

### 3.2 Kernel areas

**Reused from `ot-whisper` (no copy).** The `nn` runtime's area enum embeds the Whisper project's
built PTX for `wenc`, `wgelu`, `wattn` (and `wenc_softmax_rows` once LN-K merges) through the
`ot-whisper-ptx-*` crates' const lookups, which cudakit's `KernelArea::variants` allows
(cudakit guide §3: "`shipped_ptx` and `shipped_cubin` are your own `const fn(&str)` lookups over
your `<app>-ptx-<tier>` crates") (FD-1). Launchers for the reused entries are made generic over
the runtime in `ot-whisper/src/kernels/{enc,attn}.rs` by RF-K0 (one small commit); if a WN lane is
editing those files at that moment, RF-K0 writes thin launchers in `ot-nn` with a test that
compares each parameter list with the Whisper launcher's, and the coordinator folds them at merge.

| Entry (reused) | Used by | Note |
|---|---|---|
| `wenc_layernorm`, `wenc_add_layernorm` (FP32 statistics, `eps` parameter) | every encoder (BERT eps 1e-12, DeBERTa 1e-7, wav2vec2 1e-5) | post-LN residual form `LN(x + f(x))` is exactly `add_layernorm` |
| `wgelu_erf` | every encoder (`hidden_act = gelu`, exact erf) | all 65,536 FP16 inputs already checked ([WN] §3.2) |
| `wenc_fill_bias` | every linear with bias | `addmm` rounding |
| `wattn_enc_flash_f16` | wav2vec2 (heads of 64, scale 1/8, uniform length per batch; it masks keys beyond `frames`, `wattn/flash.rs:146`) | unchanged |
| `wenc_softmax_rows` (LN-K) | DeBERTa unfused path | after LN-K merges |

**New: kernel project `nn`** (`engine/kernels/ot-nn-kernels`, Apache-2.0, tier crates
`ot-nn-ptx-sm75` and `ot-nn-ptx-sm80`, cubins for sm_86; registered as `NN` in
`engine/xtask/src/kernels/projects.rs` beside `ENGINE` and `WHISPER`; areas in
`engine/kernels/manifest.toml`). Each kernel lands with an FP64/FP32 host reference, a parity
test and a caller ([WN] §5.0 rule 5; the `ot-nn-bench kernels` subcommand is the caller until the
model lane lands, and the F1 review deletes any kernel without a model caller).

| Area · tier | Entries | What | Blueprint (cite in the doc comment) | Lane |
|---|---|---|---|---|
| `nembed` · sm75 | `nembed_ln` | gather word (+ position with offset, + token type when present) rows, sum in FP32, layer norm, FP16 out; DeBERTa mode multiplies by the attention mask | `transformers/models/bert/modeling_bert.py` `BertEmbeddings`, `xlm_roberta` `create_position_ids_from_input_ids`, `deberta_v2` `DebertaV2Embeddings` | K0 |
| `nattn` · sm80 | `nattn_flash_lens_h64`, `nattn_flash_lens_h32` | `wattn_enc_flash_f16` with a per-item valid length (keys ≥ `len[g]` masked) and the scale as a parameter; head width 32 as its own instantiation | `wattn/flash.rs` (same algorithm), scriptrs `attention_rel_pos_f16` idioms | K0 |
| `nattn` · sm80 | `nattn_flash_relbias_h64` | the same with an additive bias computed in-kernel from a `[heads][32]` bucket table (T5-style bidirectional buckets, max distance 128) | `modeling_mpnet.py` `relative_position_bucket`, scriptrs `attention_rel_pos_f16` | K1 |
| `nattn` · sm75 | `nattn_deberta_rel` | DeBERTa-v2 disentangled terms: gathers `c2p` and `p2c` scores (computed as GEMMs against the shared relative embeddings) at log-bucketed relative positions (256 buckets) and adds them to the content score matrix, scaled by `1/sqrt(3d)`; then `wenc_softmax_rows` and a P·V GEMM | `modeling_deberta_v2.py` `DisentangledSelfAttention.disentangled_attention_bias`, `make_log_bucket_position`, `build_relative_position` | K1 |
| `nconv` · sm75 | `nconv_im2col1d`, `nconv_groupnorm_time`, `nconv_grouped` | 1-D im2col for any kernel/stride/padding (wav2vec2 conv0 k10 s5, conv1-6 k3/k2 s2); group norm with groups = channels (per-channel statistics over time); grouped positional conv (k 128, pad 64, 16 groups, last frame dropped, weight norm folded at load) | `modeling_wav2vec2.py` `Wav2Vec2GroupNormConvLayer`, `Wav2Vec2PositionalConvEmbedding`, `Wav2Vec2SamePadLayer`; `wenc_im2col1` (k3 only) as the code pattern | K0 |
| `npool` · sm75 | `npool_mean`, `npool_cls_tanh`, `npool_l2norm` | masked mean over tokens/frames; first token through the pooler's dense output and tanh; L2 normalise | sentence-transformers `models/Pooling.py`, `models/Normalize.py`; `BertPooler` | K0 |
| `nhead` · sm75 | `nhead_sigmoid`, `nhead_softmax` | per-row activation of ≤ 64 logits (FP32) | `TextClassificationPipeline` `function_to_apply` | K0 |
| `nlstm` · sm80 | `nlstm_recurrence` | one persistent launch per layer and direction, hidden width as a parameter (384 for GLiNER), input projection by a plan before it | speakrs `crates/speakrs-cuda-kernels/src/lstm.rs` (hidden fixed at 128, `HIDDEN` const): generalise, do not copy | K2 |
| `nspan` · sm75 | `nspan_first_subtoken`, `nspan_markerv0` | word representation = first sub-token (`subtoken_pooling = first`); span representation `[start ‖ end]` for widths 1..12 before the projection GEMMs | `gliner/modeling/span_rep.py` `SpanMarkerV0` (line 468), `gliner/modeling/base.py` | E4 |

### 3.3 Crates and layering

```text
engine/kernels/ot-nn-kernels/          NEW (RF-K0) cuda-oxide sources, Apache-2.0, one module per area
engine/crates/
  ot-nn-ptx-sm75/ ot-nn-ptx-sm80/      NEW generated tier crates (artifacts committed by the coordinator)
  ot-nn/                               NEW (RF-K0) NnKernels area enum (embeds nn + reused whisper areas),
                                       launchers (the only unsafe), host references of each kernel,
                                       kernel parity tests, bin `ot-nn-bench kernels`
  ot-encoder/                          NEW (RF-E1) model runtime; takes token ids / PCM, never text:
    src/{config,manifest,weights,layout}.rs   HF config.json + safetensors (reuses ot_whisper::st)
    src/families/{bert,mpnet,deberta,wav2vec2}.rs  device forward per family (graphs per batch class)
    src/heads/{classify,pool,span}.rs      sequence classification, cross-encoder logit, pooling, GLiNER
    src/reference/{bert,mpnet,deberta,wav2vec2,gliner}.rs  FP32 host references (also the CPU path, FD-3)
    src/arena.rs                           one transient activation arena shared by every family
    src/{math,cpu/}.rs                     NEW (RF-E6) the arithmetic seam and the CPU backend on ot-cpu
  ot-cpu/                              NEW (RF-E6) f32 GEMM (matrixmultiply via ndarray) + the [cpu] thread pool
  ot-encoder-bench/                    NEW bin: stages | run --model --set | sweep
  ot-spacy-nn/                         NEW (RF-S2) thinc model bytes, layers, tagger, transition systems
  ot-spacy/                            NEW (RF-S1, S3) package loader, vocab and lexeme attributes,
                                       tokenizer, attribute ruler, lemmatizer, `Language::pipe`
  ot-pii/                              NEW (RF-P1, P2) Presidio-compatible analyzer, CPU
  ot-engine-text/                      NEW (RF-T1, T2) the Text service glue: tokenizers, admission,
                                       backends (ot-encoder, ot-spacy, ot-pii), engine metrics
  ot-engine-vad/                       CHANGED (RF-V): native Silero, `ort` removed
  ot-engine-diar/src/gender.rs         NEW (RF-G) window policy + classifier trait; model from ot-encoder
```

Layering (`engine/crates/ot-engine-server/tests/layering.rs` `allowed_internal()` and [W1] §2.1's
map, in the same commit as each crate): `ot-nn` → (`ot-whisper` for the PTX crates and `parity`)
only; `ot-encoder` → `ot-nn`, `ot-whisper` (`st`, `parity`, `reference::scale`); `ot-spacy-nn`,
`ot-pii` → none; `ot-spacy` → `ot-spacy-nn`; `ot-engine-text` → `ot-engine-core`,
`ot-engine-config`, `ot-engine-gpu`, `ot-encoder`, `ot-spacy`, `ot-pii`. `ot-spacy*` and `ot-pii`
join the CUDA-banned set (no cudarc, no cudakit). `ot-engine-text` is **not** CUDA-banned ([COV]
§3.2 said it was; superseded).

### 3.4 Contract (`engine/proto/ot_engine/v1/engine.proto`)

[COV] §3.3's `service Text` (`Classify`, `Rerank`, `Ner`, `DetectPii`, the bounds ≤ 64 texts ×
≤ 2,000 code points, code-point offsets, `FAILED_PRECONDITION` for a missing model, Presidio
entity names returned raw) is kept, plus:

- `rpc EmbedText(EmbedTextRequest) returns (EmbedTextReply)` (feature `text.embed`) and an
  OpenAI-compatible `POST /v1/embeddings` on the engine's HTTP listener, so the backend's existing
  `remote` provider points at the engine with no Python code change (RF-R4 changes defaults and
  compose only).
- `rpc Sentences(SentencesRequest) returns (SentencesReply)` (feature `text.sentences`) for search
  chunking (RF-N).
- `rpc Cluster(ClusterRequest) returns (ClusterReply)` (feature `speakers.cluster`) on the existing
  `Embed` service, or its own service if RF-C and the proto owner prefer: vectors in, labels and
  merge heights out, bounded at 50,000 vectors per call [E].
- Gender: no new RPC ([COV] §3.3: `request_gender` / `speaker_gender` exist; `embed.gender` per L3-I1).

`scripts/gen-engine-proto.sh` regenerates the Python stubs; the drift hook checks them; new
feature names go into `FEATURES` in `ot-engine-proto/src/lib.rs` (pattern
`^[a-z]+(\.[a-z_]+)+$`).

---

## 4. spaCy `en_core_web_sm` in Rust

### 4.1 Why the whole pipeline, not only the NER

Presidio reads three things from spaCy (§2): entities, lemmas (context enhancer) and stop/punct
flags. Entities need the tokenizer and the NER (its own tok2vec + transition parser). Lemmas need
the rule lemmatizer, which needs POS and morphology, which the attribute ruler sets from TAG
(tagger) **and DEP** (parser): 13 attribute-ruler patterns match on `DEP` and 70 set `LEMMA`
directly [M]. The parser predicts pseudo-projective labels, so `nonproj.deprojectivize` is part of
the port. Exact parity of what Presidio sees therefore needs: tokenizer → shared tok2vec → tagger
→ parser (+ deprojectivize) → attribute ruler → lemmatizer → NER. The senter is disabled and is
not ported.

### 4.2 Approach

1. **Read the original package; no Python export in the end state.** The engine provisions the
   pinned wheel `en_core_web_sm-3.8.0-py3-none-any.whl` (GitHub release asset, sha256 in a new
   `[sets.spacy]` of `engine/models/manifest.toml`; the manifest gains a URL source beside the
   Hugging Face one, RF-S3) and reads its files in Rust: `config.cfg`, `meta.json`,
   `vocab/strings.json`, `vocab/lookups.bin` and the components' `cfg`/`model`/`moves` files are
   msgpack (`srsly`), with numpy arrays in msgpack-numpy's extension encoding. Readers: `rmpv` /
   `rmp-serde` (lane picks by docs and cites), `zip` for the wheel. If a file proves impractical
   to read natively, the fallback is a one-time conversion published to the project mirror
   (FD-4), never Python at run time.
2. **Hashing exactly as spaCy and thinc.** `StringStore` keys are `hash64(utf8, len, 1)`
   (MurmurHash64A, seed 1; `spacy/strings.pyx:68`); `HashEmbed` hashes each uint64 attribute
   with `NumpyOps.hash(ids, seed)` (`thinc/backends/numpy_ops.pyx:310`, MurmurHash3 x86_128 →
   four uint32, each modulo the table rows, rows summed). Port from `murmurhash/mrmr.pyx` and the
   bundled C sources; test vectors from the Python functions.
3. **Lexeme attributes.** ORTH, LOWER, NORM (tokenizer-exception NORM, else `lexeme_norm`
   lookup, else lower), PREFIX (first char), SUFFIX (last three), SHAPE (`word_shape`), IS_SPACE,
   SPACY (trailing whitespace), IS_PUNCT, IS_STOP, LIKE_NUM: `spacy/lang/lex_attrs.py`,
   `spacy/lang/en/lex_attrs.py`, `spacy/lang/en/stop_words.py`, `spacy/vocab.pyx`,
   `spacy/lexeme.pyx`, `spacy/attrs.pyx`. The stop-word list and getters are language **code**,
   not package data: ported as data tables with MIT attribution.
4. **Tokenizer.** Port `spacy/tokenizer.pyx` (`__call__`, `_split_affixes`, `_attach_tokens`,
   special cases, `url_match`, `faster_heuristics`), using `Tokenizer.explain` (pure Python in the
   same file) as the readable reference. Prefix, suffix and infix patterns come from the package's
   `tokenizer` file; they use look-behind/look-ahead, which the `regex` crate does not support, so
   they compile with `fancy-regex` (lane verifies Python `re` semantics per construct: Unicode
   classes, `\b`, case folding, the explicit character classes of `spacy/lang/char_classes.py`).
5. **thinc layers** (`ot-spacy-nn`, all `f32` as `NumpyOps`): `HashEmbed`, `MultiHashEmbed`
   (concatenate → `Maxout(nP=3)` → `LayerNorm`), `MaxoutWindowEncoder` (`expand_window(1)` →
   `Maxout(nP=3)` → `LayerNorm`, residual, depth 4; `with_array(pad=receptive_field)` pads each
   document with zeros, so documents never see each other), tagger `Softmax`, the parser model of
   `spacy/ml/tb_framework.py` and `spacy/ml/parser_model.pyx` (tok2vec → `list2array` → `Linear`
   to the hidden width → `PrecomputableAffine` over `nF` state tokens → maxout → upper `Linear`
   → scores), sources `thinc/layers/{hashembed,maxout,layernorm,expand_window,residual,with_array,softmax,linear}.py`,
   `thinc/backends/numpy_ops.pyx`, `thinc/backends/cpu_kernels.hh`, `spacy/ml/models/tok2vec.py`,
   `spacy/ml/models/parser.py`, `spacy/ml/_precomputable_affine.py`.
6. **Transition systems.** `spacy/pipeline/_parser_internals/{_state.pxd,_state.pyx,stateclass.pyx,transition_system.pyx,arc_eager.pyx,ner.pyx,nonproj.pyx}`
   and the greedy loop of `spacy/pipeline/transition_parser.pyx`: state, context-token features
   (`nF` = 3 for `ner`, 8 for the parser, no extra state tokens in this model), move validity, best
   valid action, `set_annotations`, deprojectivisation, entity and sentence annotations.
7. **Attribute ruler and lemmatizer.** The subset of `spacy/matcher/matcher.pyx` the 156+
   patterns use (`TAG`, `LOWER`, `DEP`, `IS_SPACE`, operators `IN` / `NOT_IN`, multi-token
   patterns), the ruler's attribute setting and its conflict order (`spacy/pipeline/attributeruler.py`);
   morphology strings (`spacy/morphology.pyx`); `spacy/lang/en/lemmatizer.py`
   (`rule_lemmatize`, `is_base_form`) over `lemma_rules`, `lemma_exc`, `lemma_index`.
8. **Presidio's NLP artifacts.** `ot-pii` receives tokens, code-point offsets, lemmas, stop and
   punct flags and entities from `ot-spacy` exactly as `SpacyNlpEngine.process_text` builds them
   (`spacy_nlp_engine.py:195-215`), including its entity mapping and `labels_to_ignore`.

### 4.3 How exact parity is proven

- **Stage by stage, then end to end.** The oracle dumper (RF-S1: tokens and attributes; RF-S2:
  tensors and action sequences) writes for every document: tokens with every attribute and hash;
  each tok2vec output; tagger scores; parser and NER action sequences with the valid-action mask
  and the score vector at each step; final tags, heads, deps, POS, morph, lemmas, entities. Small
  goldens are committed (≤ 5 MB per crate); the Earnings-21 dumps stay outside git with a sha256
  manifest ([WN] §3.1 pattern).
- **Transition systems are tested without the model:** replaying the oracle's action sequence
  through the Rust state machine must give identical annotations, so a numeric difference can
  never hide a state-machine bug, and vice versa.
- **Numerics:** layer outputs within rel-L2 1e-6 [E] of thinc's (both `f32`); the action chosen
  at every step is identical. The run records the **smallest decision margin** (best valid score
  minus the runner-up) over all of Earnings-21; any step whose margin is below 1e-4 [E] is
  re-scored in `f64` on both sides and listed. A flip is a bug to fix (owner rule 2): the first
  fix is the summation order (thinc's GEMM goes through `blis`; the lane reads
  `thinc/backends/numpy_ops.pyx` and blis' reference kernel order and matches it).
- **Gate:** 100% of the 44 Earnings-21 transcripts and the three baseline-3 transcripts identical
  in tokens, tags, heads, deps, POS, morph, lemmas and entities; plus the committed adversarial
  tokenizer set (≈ 10,000 strings: URLs, emails, numbers with units, contractions, emoji, CJK,
  combining marks, hyphenation, quotes) identical in token boundaries and NORM.

### 4.4 Risks

| Risk | Mitigation |
|---|---|
| Python `re` vs `fancy-regex` semantic gaps (Unicode classes, `\b`, backtracking limits) | per-pattern unit tests against Python-produced matches; the adversarial set; `fancy-regex`'s backtrack limit set high and a fuzz target with a time bound |
| Near-tie decisions flip because the GEMM summation order differs | margin report; `f64` re-score; match blis' order for the affected layer (§4.3) |
| msgpack-numpy decoding of thinc parameters (dtype, byte order, shape metadata) | round-trip test: every parameter's sha256 equals the oracle dump's |
| Hidden behaviour in Cython (`_state.pxd` inline helpers, `ner.pyx` validity rules for whitespace tokens, preset entities) | port from the `.pyx`/`.pxd` in the venv (present [M]) line by line with citations; the replay test |
| The attribute ruler's ordering when two patterns set the same attribute | port `AttributeRuler.__call__`'s match sorting; parity on lemmas catches any slip |
| Scope creep (other spaCy models, other languages) | only `en_core_web_sm` 3.8.0 and the components it enables; any other model fails with a typed error |
| No maintained Rust spaCy exists to reuse [U: RF-S1 searches crates.io and GitHub for 30 minutes and records the result] | the port; Apache-2.0 with a NOTICE crediting spaCy/thinc (MIT) (FD-6) |

---

## 5. Validation: baseline-3 extended per model

### 5.1 One command

```bash
# audio models (Whisper, Parakeet, diarization, VAD, gender) on the three whole files:
scripts/wn_oracle/run-baseline3.sh                       # lane v080-ln-bench (in flight)
# every model's parity set, Rust side against the cached Python oracle:
scripts/model_parity/run-model-parity.sh --all --gpu 1   # or --model <id>; --side oracle|rust|both
```

`run-model-parity.sh` (RF-A): runs each model's oracle once per oracle-input sha (cached outside
git under `/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/oracle/`, manifest committed at
`docs/benchmark-results/v080/parity/oracle.sha256`), runs the Rust side through `ot-encoder-bench
run`, `ot-spacy`'s example binary or the engine CLI (whichever the model has; "not built yet"
exits 3), compares with `scripts/model_parity/compare.py`, and gates with `scripts/parity_gate.py
--family model` on the `mp.*` keys of `docs/benchmark-corpus/parity_thresholds.json`. Reports go
to `docs/benchmark-results/v080/parity/<model>/<date>.{json,md}`. It refuses GPU 0 (the
`scripts/wn_oracle/leg-common.sh` guard), sets the PCI device order, and takes the shared lock
([M0] §1).

### 5.2 Fixed parity sets (whole documents or whole files, never hours of audio)

| Set | Content | Licence tier | Used by |
|---|---|---|---|
| **B3** | Karpathy full (66.5 min, `benchmark/diarization-boundary/karpathy/...`), AMI ES2004a (17.5 min), AMI IS1009a (14.0 min): audio and reference transcripts | tier A (Karpathy in-house acceptance fixture; AMI CC BY 4.0) | Whisper, Parakeet, diarization, VAD, gender (9 speakers), and as text for every text model |
| **E21** | Earnings-21, all 44 reference transcripts, segmented as `real_data_inputs` does ([COV] LR-A) | CC BY-SA 4.0, tier A | spaCy, Presidio (CPU, minutes) |
| **E21-5** | five fixed Earnings-21 transcripts (the list committed in the manifest) | as E21 | GPU text models (toxicity EN, GLiNER, rerank pools, embeddings) |
| **TOX-1k** | `google/civil_comments` test, seeded sample of 1,000 comments | CC0, tier A | toxicity EN |
| **TOX-ML** | `textdetox/multilingual_toxicity_dataset`, 200 per language (ru, es, it, fr) + in-house pt/tr fixtures | openrail++, tier B (local only) | toxicity multilingual |
| **PII-300** | in-house synthetic sentences with planted PII in inflected context forms and non-ASCII text around every entity (committed) | in-house | Presidio, GLiNER |
| **NEMO-500** | `nvidia/Nemotron-PII`, 500 fixed documents | CC BY 4.0 (verify the artefact's LICENSE [U: RF-A]) | Presidio |
| **RQ-50** | 50 in-house queries with 40-candidate pools over B3 + E21-5 chunks (committed queries) | in-house | rerankers |
| **EQ-100** | [EMB] `parity_probe.json` + B3/E21-5 chunks at the 128-token window + 100 in-house queries | in-house | embeddings |
| **CLU** | speaker vectors of B3 + AMI test speakers (generated once) | CC BY 4.0 derivatives, outside git | clustering |
| **TOK-ADV** | ≈ 10,000 adversarial tokenizer strings (committed) | in-house | spaCy tokenizer |

The manifest `docs/benchmark-corpus/model_parity_sets.json` lists each set's files by path and
sha256, its tier, and how it is built. Nothing from a tier-B set is committed or published.

### 5.3 Legs (coordinator only; GPU 1; short)

| Leg | When | What | Lock |
|---|---|---|---|
| **A-1** | after RF-A merges | every Python oracle on CPU over its set; Python timings per model (replaces [COV] XR-0); the manifest committed | shared |
| **S-1** | after RF-S1/S2 merge | the spaCy stage dumps over E21 + B3 (CPU) | shared |
| **E-n** (encoder kernel leg, ≤ 30 min) | after each kernel/encoder lane merges | `scripts/kernel-builder.sh build --project nn` (+ `whisper` if touched), commit artifacts (`build(kernels): regenerate the nn kernel artifacts`), `ot-nn-bench kernels --all`, `ot-encoder-bench stages --model <m> --oracle <dir>` | shared |
| **P-n** | after a model's device path merges | `run-model-parity.sh --model <m> --gpu 1` | shared |
| **B3-n** | after any Whisper, diarization, VAD or gender change | `run-baseline3.sh` (timing rows: exclusive lock + `yield-to-opentranscribe`) | shared / exclusive for timing |
| **V-1** | end of F3 | co-residency: every default model loaded in one engine on a `--fresh` stack; one B3 job plus TOX-1k, E21-5 GLiNER, RQ-50 and EQ-100 in parallel; NVML peak and the governor's ledger | exclusive |

Reds from a leg go back to **one** lane as code work, with the leg's JSON attached ([WN] §3.4).

---

## 6. VRAM budget on the RTX 3080 Ti (12,288 MiB; budget 11.5 GB usable [E])

Weights FP16, resident; activations of the text/audio encoders come from **one shared transient
arena** (`ot-encoder/src/arena.rs`), because the `Text` and gender executors run one encoder
forward at a time per stream and the governor leases the arena once (L2-C governor). Classes
follow [MP] §3.3: `live` > `interactive` > `bulk` > `backfill`.

| Item | Weights | Workspace / activations | Class | Resident at full load |
|---|---|---|---|---|
| CUDA context, cuBLASLt workspaces, graph pools (one engine process) | — | 0.50 | fixed | 0.50 |
| Whisper large-v3-turbo + decode lane (G 8, W 5) | 1.62 | 1.10 | interactive/bulk | 2.72 |
| Parakeet TDT 0.6B v3 | 1.20 | 1.00 | interactive/bulk | 2.20 |
| speakrs segmentation + WeSpeaker + fbank | — | ≤ 1.50 (incl. weights) | bulk | 1.50 |
| Nemotron streaming (live session open) | — | 1.70 | live | 1.70 |
| Gender wav2vec2-base | 0.19 | arena | bulk | 0.19 |
| Toxicity EN (toxic-bert) | 0.22 | arena | bulk | 0.22 |
| Toxicity multilingual (XLM-R base) | 0.56 | arena | bulk | 0.56 |
| GLiNER-PII (DeBERTa-v3-small + BiLSTM + heads) | 0.29 | arena | bulk | 0.29 |
| Reranker MiniLM-L6 | 0.05 | arena | interactive | 0.05 |
| Search embedder (default MiniLM-L6; MPNet 0.22) | 0.05 | arena | interactive | 0.05 |
| Shared encoder arena (largest single forward: GLiNER batch 16 × 512 unfused scores, or gender 4 × 20 s conv0) | — | 0.50 | — | 0.50 |
| Voiceprint top-k index (100k speakers) + clustering tiles | 0.05 | 0.06 | interactive | 0.11 |
| spaCy, Presidio, Silero | CPU | CPU | — | 0 |
| **Total, every default and opt-in model co-resident with live open** | | | | **10.59 [E]** |

- Headroom ≈ 0.9 GB [E] against 11.5 GB.
- **Swaps, not co-residency:** Whisper large-v3 instead of turbo (3.10 weights + 2.7 lane at
  G 4) displaces Parakeet; bge-reranker-v2-m3 (1.14, opt-in, `bulk`) evicts XLM-R toxicity while
  loaded. The governor enforces both (LN-C5 leases, RF-T2 leases).
- When live opens and the ledger is over budget, the governor shrinks the Whisper lane to G 4
  (−0.5 GB) before evicting any `bulk` encoder ([WN] §9 risk row).
- **Gate V-1:** NVML peak ≤ 11.0 GB with every row above loaded; VRAM back at the floor after
  50 load/evict cycles per model (as [WN] §3.2's VRAM row).

---

## 7. Waves and lanes

### 7.0 Rules for every RF lane (paste with every brief)

1. **Worktree:** `git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/<lane> -b v080/<lane> release/v0.8.0`.
   Never run `pre-commit install` in a worktree. The coordinator removes it when it merges.
2. **Rust:** `export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/<lane> CARGO_BUILD_JOBS=4`;
   `cargo clean` at lane end. Exact version pins in `engine/Cargo.toml` `[workspace.dependencies]`,
   with the docs page in a comment and the commit trailer. Gates: `scripts/engine-cargo-hook.sh fmt|clippy|test|doc|deny`
   (workspace lints deny `unwrap`, `expect`, `panic`; `unsafe` only in launchers and graph captures, each with `// SAFETY:`).
3. **Kernels:** the owner approved the kernel builder for lanes (2026-12-05): a kernel lane may run
   `scripts/kernel-builder.sh build --project <p> <areas>` (after `fetch` when a `Cargo.lock`
   changed) to prove its sources compile to PTX. Lanes **never commit** PTX, cubins or the
   per-area manifests; the coordinator does once per E-leg.
4. **Python oracles in a lane:** CPU only, the existing venv, no installs:
   `CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 HF_HOME=/mnt/nvm/repos/transcribe-app/models/huggingface /mnt/nvm/repos/transcribe-app/backend/venv/bin/python -I <script>`.
   Large outputs go to `/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/` (git-ignored); commit ≤ 5 MB of goldens per crate.
5. **Light checks only:** unit and contract tests of the touched crates, red first (the brief
   names the mutation), hooks on touched files (`scripts/safe-precommit.sh run --files <paths>`).
   **No GPU, no stack, no compose, no integration/e2e, no `--all-files`, no full suite.**
   Anything that needs a GPU is a "pending leg" row in the report.
6. **Docs before code:** read the pages the brief lists (and the pinned version's docs for every
   crate you add); end each commit body with `Docs:` naming them. Hand-written code is justified
   against the library it does not use.
7. **Commits:** one concern each, conventional, ONE scope (`kernels`, `engine`, `parity`, `tools`,
   `redaction`, `search`, `chat`, `scripts`, `build`, `docs`), hooks on, never `--no-verify`.
8. **Host:** keep the 1-minute load under 40 (check `uptime` before a build); never touch GPU 0 or 2;
   never kill a process.
9. **Report:** commits (sha + subject), the red-first evidence, pending-leg rows, open questions,
   and one cleanup line (worktree left for the coordinator, `cargo clean` done, scratch removed).

### 7.1 Dependency graph

```mermaid
flowchart LR
  subgraph F0[Wave F0: tonight, CPU only]
    A[RF-A parity harness + oracles]
    K0[RF-K0 nn kernels + ot-nn]
    E1[RF-E1 ot-encoder core + BERT reference]
    S1[RF-S1 ot-spacy loader, vocab, tokenizer]
    S2[RF-S2 ot-spacy-nn layers + transitions]
    P1[RF-P1 ot-pii recognizers]
  end
  subgraph F1[Wave F1]
    E2[RF-E2 BERT-family device path]
    E5[RF-E5 wav2vec2 gender model]
    K1[RF-K1 biased attention kernels]
    S3[RF-S3 ruler, lemmatizer, pipeline, E21 exact]
    T1[RF-T1 ot-engine-text + Text proto]
    G[RF-G diar gender integration]
  end
  subgraph F2[Wave F2]
    E3[RF-E3 MPNet + DeBERTa device]
    K2[RF-K2 generic LSTM kernel]
    P2[RF-P2 Presidio analyzer on ot-spacy]
    T2[RF-T2 Text on real backends + leases]
    V[RF-V native Silero, ort out]
    C[RF-C clustering in the engine]
  end
  subgraph F3[Wave F3]
    E4[RF-E4 GLiNER span model]
    N[RF-N search Punkt in the engine]
    M[RF-M thumbnails + renditions]
    R2[RF-R2 reranker rewire]
    R3[RF-R3 gender rewire]
    R4[RF-R4 embeddings default = engine]
  end
  subgraph F4[Wave F4]
    R1[RF-R1 redaction rewire]
    R5[RF-R5 clustering + media rewires, torch/scipy out]
    X[RF-X image gate + package removal]
  end
  K0 --> E2 & E5 & K1
  E1 --> E2 & E5
  A --> E2 & E5 & P2
  S1 --> S3
  S2 --> S3
  K1 --> E3
  E2 --> E3 --> E4
  K2 --> E4
  S3 --> P2
  P1 --> P2
  T1 --> T2
  E2 --> T2
  E5 --> G
  T2 --> R2 & R4 & N
  G --> R3
  E4 --> R1
  P2 --> R1
  T2 --> R1
  C --> R5
  M --> R5
  R1 & R2 & R3 & R4 & R5 --> X
  WN[WN: LN-C4, C5, D, H, K then LN-E] --> X
```

External dependencies: RF-T2 needs L2-C (GPU executor, governor leases, graph registry); every
`RF-R*` needs L2-F (Python engine client, thin task); RF-X needs [W3]'s deletions (L3-D*, L3-E,
L3-J) and LN-E. RF-E5's device path and RF-K1 need `wenc_softmax_rows` only for DeBERTa (LN-K);
until LN-K merges, RF-K1 carries the softmax in `nattn_deberta_rel`'s launcher order and switches
at merge.

### 7.2 Wave table

| Wave | Lanes (agent model / effort) | Start condition | Exit [E] |
|---|---|---|---|
| **F0** | RF-A (sonnet/high), RF-K0 (opus/high), RF-E1 (opus/high), RF-S1 (opus/high), RF-S2 (opus/high), RF-P1 (opus/high) | tonight (§11); RF-P1 only if fewer than two WN lanes are coding | 2026-12-11 |
| **F1** | RF-E2 (opus/high), RF-E5 (opus/high), RF-K1 (opus/high), RF-S3 (opus/high), RF-T1 (sonnet/high), RF-G (sonnet/high) | K0 + E1 first commits merged (E2, E5, K1); S1 + S2 merged (S3) | 2026-12-23 |
| **F2** | RF-E3 (opus/high), RF-K2 (opus/high), RF-P2 (opus/high), RF-T2 (opus/high), RF-V (sonnet/medium), RF-C (sonnet/high) | E-1 leg green for K0/E2; S-1 leg; L2-C merged (T2) | 2027-01-15 |
| **F3** | RF-E4 (opus/high), RF-N (sonnet/medium), RF-M (sonnet/high), RF-R2 (sonnet/medium), RF-R3 (sonnet/medium), RF-R4 (sonnet/high); RF-E6 if FD-3 says native CPU | T2 + L2-F merged; P-legs green for the model each rewire uses | 2027-01-29 |
| **F4** | RF-R1 (opus/high), RF-R5 (sonnet/medium), then RF-X (sonnet/high) | every port lane merged; V-1 green; LN-E merged | 2027-02-12, with GN ([WN] §9; committed date 2027-02-26) |

Peak parallelism is six RF lanes. WN lanes (LN-C4, C5, D, H, K, E) keep their own queue; the
coordinator keeps the total of coding agents at **≤ 7** and the host load rule of §7.0.
Independent review (opus/high, given code and upstream sources, not lane conclusions) at the F1
exit (kernels and the encoder runtime) and at the F4 exit (whole pipeline and the CI/test
pipeline per the global rule).

### 7.3 Lane briefs, waves F1–F4

F0 briefs are in §11 in full. The briefs below follow the same shape; a lane agent reads §7.0,
the brief, and the cited files.

#### RF-E2: BERT-family device path and heads

- **Goal:** `bert` family (BERT, RoBERTa/XLM-R, DistilBERT) on the device: embeddings (`nembed_ln`),
  fused QKV plan, `nattn_flash_lens_h64`/`_h32`, output plan + `wenc_add_layernorm`, FFN plans +
  `wgelu_erf`, heads (sequence classification with the manifest's activation, cross-encoder raw
  logit, pooling + normalise + DistilUSE's Dense tanh); graphs per (batch class, length bucket
  64/128/256/512); FP16 default and an FP32 oracle mode; shared arena; `ot-encoder-bench stages|run`.
- **Files:** `ot-encoder/src/{families/bert.rs,heads/*,arena.rs,graph.rs}`, `ot-encoder-bench/`.
- **Read first:** `modeling_bert.py`, `modeling_xlm_roberta.py`, `modeling_distilbert.py`
  (transformers 5.10.4 in the venv); sentence-transformers `cross_encoder/CrossEncoder.py`,
  `models/{Pooling,Dense,Normalize}.py`; cudakit guide §5–§6 (plans, epilogues, persisted
  algorithms, graphs); `ot-whisper/src/encoder.rs` (batch classes, plans) as the pattern;
  [WN] F7 (16-byte alignment, tanh GELU epilogue is not `nn.GELU`).
- **Tests (CPU, red first):** graph/shape bookkeeping against the host reference on fake device
  traits; length buckets cover 1..512 (red: off-by-one bucket); heads' activation from manifest
  (red: softmax for toxic-bert); pair layout for cross-encoders (red: passages swapped).
- **Pending legs:** E-n stages per model; P-n for toxic-bert, XLM-R, MiniLM reranker, bge-m3, the
  six BERT-family embedders.
- **Commits:** `feat(engine): run BERT-family encoders on the nn kernels` · `feat(engine): add
  classification, cross-encoder and pooling heads` · `feat(engine): capture encoder graphs per
  length bucket` · `feat(bench): add encoder stages and run subcommands`.

#### RF-E5: wav2vec2 gender model

- **Goal:** `wav2vec2` family reference + device: normalise per clip (zero mean, unit variance:
  `feature_extraction_wav2vec2.py` `zero_mean_unit_var_norm`), conv feature encoder
  (`nconv_im2col1d` + plans + `nconv_groupnorm_time` on conv0 + `wgelu_erf`), feature projection
  (LN 512 → linear 768), positional conv (`nconv_grouped`, weight norm folded at load, last frame
  dropped, GELU, add), post-LN encoder with `wattn_enc_flash_f16`, projector 768→256, masked mean,
  classifier 256→2, softmax.
- **Files:** `ot-encoder/src/{families/wav2vec2.rs,reference/wav2vec2.rs}`.
- **Read first:** `modeling_wav2vec2.py` (`Wav2Vec2FeatureEncoder`, `Wav2Vec2GroupNormConvLayer`,
  `Wav2Vec2PositionalConvEmbedding`, `Wav2Vec2Encoder`, `Wav2Vec2ForSequenceClassification`),
  `torch.nn.utils.weight_norm` docs; the cached `config.json` / `preprocessor_config.json` (§2).
- **Tests:** host reference vs a tiny random wav2vec2 (`transformers` CPU, seeded) and vs the
  real model on 3 committed 5 s clips (rel-L2 of logits ≤ 1e-5 FP32; red: skip normalisation);
  weight-norm fold equals PyTorch's computed weight (red: fold over the wrong dim).
- **Pending legs:** E-n stages; P-n gender on B3 speakers.
- **Commits:** `feat(engine): add the wav2vec2 reference model` · `feat(engine): run wav2vec2
  classification on the nn kernels`.

#### RF-K1: attention with relative bias

- **Goal:** `nattn_flash_relbias_h64` (MPNet bucket bias in-kernel) and `nattn_deberta_rel`
  (c2p/p2c gather-add, log buckets, `1/sqrt(3d)` scale) with host references and kernel parity
  tests; the DeBERTa unfused path's launch order (score GEMM → rel add → softmax rows → P·V).
- **Read first:** `modeling_mpnet.py` (`MPNetEncoder.compute_position_bias`,
  `relative_position_bucket`), `modeling_deberta_v2.py` (`DisentangledSelfAttention`,
  `make_log_bucket_position`, `build_relative_position`, `share_att_key`), scriptrs
  `crates/scriptrs-cuda-kernels/src/attention.rs` (`attention_rel_pos_f16`); [WN] §3.2 tolerance
  classes.
- **Tests:** references vs `transformers` tiny models layer by layer (red: bucket sign flipped;
  p2c transposed); kernel-builder compiles both entries.
- **Commits:** `feat(kernels): add MPNet relative-bias flash attention` · `feat(kernels): add
  DeBERTa disentangled attention terms`.

#### RF-S3: attribute ruler, lemmatizer, pipeline, exact parity on Earnings-21

- **Goal:** §4.2 items 7–8; `ot_spacy::Language::pipe(texts)` producing Docs with every
  attribute Presidio reads; `[sets.spacy]` (wheel URL + sha256, a URL source in the model
  manifest and `ot-engine models pull`); the throughput row (µs per token, docs per second).
- **Read first:** `spacy/pipeline/attributeruler.py`, `spacy/matcher/matcher.pyx` (the subset),
  `spacy/morphology.pyx`, `spacy/pipeline/lemmatizer.py`, `spacy/lang/en/lemmatizer.py`,
  `spacy/language.py` (`__call__`, component order), `engine/models/manifest.toml` and
  `ot-engine-server/src/models_cli.rs`.
- **Tests:** lemma, POS and morph parity on the committed goldens (red: ignore DEP in the matcher);
  full E21 + B3 exact gate as an ignored-by-default test the S-1/P-n legs run with
  `OT_SPACY_PARITY_DIR` set.
- **Commits:** `feat(engine): port the spaCy attribute ruler` · `feat(engine): port the English
  rule lemmatizer` · `feat(engine): run the en_core_web_sm pipeline end to end` · `feat(engine):
  provision the spaCy model package by URL and sha256`.

#### RF-T1: `ot-engine-text` and the `Text` contract

- **Goal:** crate per §3.3 with backends behind traits and fakes; proto §3.4 (`Classify`,
  `Rerank`, `EmbedText`, `Ner`, `DetectPii`, `Sentences`) + `/v1/embeddings` (OpenAI request and
  response shapes); `tokenizers` (exact pin; `Tokenizer::from_file`, `encode_batch`, truncation,
  pairs) with tokenizer parity (ids, masks, **code-point** offsets); admission with `priority` →
  class queues, bounds, `RESOURCE_EXHAUSTED` + `retry_after_ms`; `[text]` config; model sets in
  the manifest (unlocked); features in `FEATURES` and `Admin.Capacity`.
- **Read first:** [COV] §3.3 and LR-C items 1–9 (still valid except "ort" and "CUDA-banned");
  tokenizers docs (docs.rs, the pinned version); the OpenAI embeddings API reference;
  `backend/app/services/embeddings/` remote provider (request it sends); `ot-engine-server/src/grpc/`
  and `http/` patterns; `tests/layering.rs`.
- **Tests:** contract mapping (`backend/tests/unit/test_engine_contract_mapping.py`), bounds (red:
  65 texts accepted), offsets proptest over random Unicode (red: byte offsets), `/v1/embeddings`
  shape against the backend's remote client fixture.
- **Commits:** `build(engine): add the ot-engine-text crate to the map and layering` ·
  `feat(engine): define the Text service contract` · `feat(engine): tokenize text with the
  pinned tokenizers crate` · `feat(engine): serve OpenAI-compatible embeddings` · `chore(engine):
  add the text model sets to the manifest`.

#### RF-G: gender in `ot-engine-diar`

- **Goal:** [COV] LR-F items 1–4 with the model behind a `GenderClassifier` trait (fake in tests;
  `ot-encoder` wav2vec2 in production), window policy = Python's (20 s centre crop, ≥ 16,000
  samples, the task's window choice and mean-probability vote), `/healthz` real state, compat route,
  `Embed.request_gender`, `[sets.gender]`, `request_gender=false` never runs the model.
- **Read first:** [COV] LR-F; `speaker_attribute_service.py`, `tasks/speaker_attribute_task.py`;
  `/mnt/nvm/repos/diar-native/crates/diar-core/src/gender.rs` (policy reference only);
  `ot-engine-diar/src/{runner,stage,types}.rs`.
- **Commits:** `feat(engine): classify speaker gender in the diarization runner` · `feat(engine):
  return speaker gender from Embed` · `chore(engine): add the gender model set to the manifest`.

#### RF-E3: MPNet and DeBERTa-v2 device paths

- **Goal:** `mpnet` (all-mpnet-base-v2) and `deberta-v2` (GLiNER backbone) families on K1's
  kernels, references and stage tests; DeBERTa's relative embedding LN (`norm_rel_ebd`) and
  shared keys.
- **Read first:** as RF-K1 plus `modeling_mpnet.py` embeddings/pooling.
- **Commits:** `feat(engine): run MPNet encoders` · `feat(engine): run DeBERTa-v2 encoders`.

#### RF-K2: generic LSTM recurrence

- **Goal:** `nlstm_recurrence` with hidden width as a launch parameter (≥ 384), bidirectional by
  two launches, input projections as plans; host reference; parity against `torch.nn.LSTM`
  (GLiNER's `LstmSeq2SeqEncoder` uses `pack_padded_sequence`: lengths per item).
- **Read first:** speakrs `crates/speakrs-cuda-kernels/src/{lstm.rs,lstmproj.rs,lstmproj/*}`,
  `gliner/modeling/layers.py:12` (`LstmSeq2SeqEncoder`), PyTorch `nn.LSTM` docs (gate order i, f, g, o).
- **Commits:** `feat(kernels): add a generic-width LSTM recurrence`.

#### RF-P2: Presidio analyzer on `ot-spacy`

- **Goal:** `ot-pii` analyzer: recognizers (RF-P1) + `SpacyRecognizer` equivalent over
  `ot-spacy` entities (Presidio's mapping and `labels_to_ignore`) + optional GLiNER backend trait
  + `LemmaContextAwareEnhancer` on `ot-spacy` lemmas + `remove_duplicates`; raw results as
  Presidio returns them; `pii_revision` constant.
- **Read first:** `presidio_analyzer/{analyzer_engine.py,entity_recognizer.py,recognizer_registry/*,context_aware_enhancers/lemma_context_aware_enhancer.py,nlp_engine/spacy_nlp_engine.py,predefined_recognizers/nlp_engine_recognizers/spacy_recognizer.py}`.
- **Tests:** PII-300 + E21 goldens identical (red: drop the enhancer → bank-number scores below
  0.4); GLiNER backend through a fake.
- **Commits:** `feat(engine): run Presidio-compatible PII analysis on the Rust spaCy pipeline`.

#### RF-T2: `Text` on real backends

- **Goal:** wire `ot-engine-text` to `ot-encoder` (Classify, Rerank, EmbedText, Ner), `ot-spacy`
  + `ot-pii` (DetectPii, CPU pool), `ot-engine-assemble` Punkt (Sentences); GPU executor
  integration (L2-C): leases for weights and the shared arena, classes, eviction order of §6,
  persisted tuning per device; `ot_engine_model_*` metrics; lazy load and idle eviction.
- **Read first:** L2-C's governor/executor as merged; LN-C5's lease code (pattern);
  `ot-engine-diar/src/runner.rs` (how a model runner sits in the engine).
- **Commits:** `feat(engine): serve the Text service from the native encoders` · `feat(engine):
  lease encoder memory from the VRAM governor` · `feat(engine): detect PII with the Rust spaCy
  and Presidio ports`.

#### RF-V: native Silero, ONNX Runtime out of the engine

- **Goal:** replace the `ort` session in `ot-engine-vad` with scriptrs' native Silero v6 (public
  API `scriptrs::VadModel` behind feature `vad`, if it exposes what `ot-engine-vad` needs;
  otherwise a held local patch exposing `native::silero` under the `engine/upstream/` rules, or a
  port with attribution: the lane decides by reading and records why); delete `ort` from the
  workspace; I6 closes without shipping `libonnxruntime`.
- **Read first:** scriptrs `src/native/{silero,weights,spec}.rs`, `src/long_form.rs`,
  `src/lib.rs:60-80,200`; `ot-engine-vad/src/{silero,model,scan}.rs`; `engine/upstream/UPSTREAM_PRS.md`.
- **Tests:** window probabilities vs the `ort` path on committed PCM fixtures (red: wrong context
  carry); `cargo tree -i ort` empty.
- **Pending legs:** B3-n VAD rows; CPU µs per window recorded.
- **Commits:** `feat(engine): run Silero VAD natively on the CPU` · `build(engine): remove ONNX Runtime`.

#### RF-C: speaker clustering in the engine

- **Goal:** `Cluster` RPC: FP32 cosine GEMM in tiles (cudakit `MatmulPlan` with TF32 off; CPU
  fallback), condensed distances, `kodama::linkage(Method::Complete)`, `fcluster(distance)`
  equivalent; bounds; parity with scipy on CLU.
- **Read first:** `backend/app/services/clustering/similarity.py:60-155`; kodama docs (docs.rs,
  "same results as SciPy"); speakrs `src/clustering/ahc.rs`; scipy `linkage`/`fcluster` docs.
- **Commits:** `feat(engine): cluster speaker vectors with complete linkage`.

#### RF-E4: GLiNER span model

- **Goal:** GLiNER-PII end to end: whitespace word splitter and prompt (`<<ENT>>` label tokens,
  `<<SEP>>`) exactly as `gliner/data_processing/processor.py`; DeBERTa (RF-E3); first-sub-token
  word representations; BiLSTM (RF-K2); `SpanMarkerV0` (`nspan_markerv0` + projection plans);
  label representations; scores (plan) + sigmoid; decoding on CPU (`gliner/decoding/decoder.py`:
  threshold, `flat_ner=False`, `multi_label=True`) with code-point offsets.
- **Read first:** `gliner/{model.py,modeling/base.py,modeling/span_rep.py,modeling/layers.py,data_processing/processor.py,decoding/decoder.py}`,
  Presidio `predefined_recognizers/ner/gliner_recognizer.py` (chunking, mapping).
- **Commits:** `feat(engine): add GLiNER span NER on the native encoder`.

#### RF-N: search sentence splitting in the engine

- **Goal:** `services/search/sentence_splitter.py` calls `Text.Sentences`; [COV] LR-L's
  cross-language test becomes the parity row; NLTK is gone from Python (NLTK-R).
- **Commits:** `feat(search): split chunk sentences through the engine`.

#### RF-M: thumbnails and playback renditions in the engine

- **Goal:** `Media.Thumbnail` and `Media.Rendition` RPCs on the sandboxed FFmpeg child
  (`ot-engine-audio` sandbox), parity with `tasks/thumbnail.py` and the rendition tasks; the
  Python tasks become thin clients. Read [W2] L2-F and [W3] Media.Redact first so nothing is
  built twice [U: overlap].
- **Commits:** `feat(engine): render thumbnails and renditions in the sandboxed decoder` ·
  `refactor(backend): request thumbnails and renditions from the engine`.

#### RF-R2 / RF-R3 / RF-R4: Python rewires

- **RF-R2 reranker:** [COV] LR-H unchanged except the engine serves native models. Commits as LR-H.
- **RF-R3 gender:** [W3] §9 items 2–3 (L3-I1 Python half) against RF-G; delete
  `speaker_attribute_service.py`, `speaker_analysis_models.py`'s gender adapter.
- **RF-R4 embeddings:** default provider = the engine's `/v1/embeddings` for new installs; existing
  installs switch after `parity.run_startup_check` accepts (the [EMB] mechanism); OpenSearch ML
  Commons model registration and its libtorch cache removed from provisioning (FD-7); TEI overlay
  kept only as an operator choice or deleted (FD-7); `env-audit`; docs.

#### RF-R1: redaction on the engine; Presidio, spaCy, GLiNER, transformers out of Python

- **Goal:** [COV] LR-G with three changes: the NER stays spaCy (owner rule 2), so
  `pii_use_gliner` keeps its meaning; **no `REDACTION_MODEL_VERSION` bump is needed when every
  P-n row is exact** (spans identical), otherwise one bump in this commit with the reason;
  toxicity through `Text.Classify`. Deletes `pii_presidio.py` (→ `pii_engine.py`), `pii_pool.py`,
  `redaction/device.py`, the Presidio warm-up, and the packages of §8.
- **Commits:** [COV] LR-G's list.

#### RF-R5: clustering, similarity and media rewires; torch and scipy out

- **Goal:** `clustering/similarity.py` → `Cluster`; `similarity_service.py` → numpy; waveform and
  thumbnails → engine (RF-M, L2-F); delete the torch helpers of §8.

#### RF-X: image gate and removal

- **Goal:** [COV] LR-K extended to every package in §8's table; AST test that `backend/app`
  imports none of them; `requirements*.txt`, `deptry.toml`, `Dockerfile.prod`/`.lite` cleaned;
  one backend image (D23); sizes recorded in `docs/benchmark-results/v080/images.md`.

#### RF-E6 (unconditional since FD-3, 2026-12-05): native CPU encoder backend

- **Goal:** the host references promoted to a CPU backend with a pinned GEMM crate and a thread
  pool, for the lite image and every host without a card; same parity sets at FP32.
- **Built (lane CPU-E):** `ot-cpu` (new, Apache-2.0, CUDA-banned) holds the products and the pool:
  `matrixmultiply`'s sgemm through ndarray's `general_mat_mul` (already in the tree for the spaCy
  and clustering ports; safe strided views, BLIS-style packing, AVX2/FMA and NEON kernels chosen at
  run time) and one rayon pool sized by the `[cpu]` budget. `ot-encoder::cpu::Cpu` builds the
  token models, wav2vec2 and GLiNER on it as the reference's own forward pass on
  `Math::Cpu` (one implementation of each model; the two backends differ only in the arithmetic).
  The engine's `text.device = "cpu"` (the `cpu` profile's default) opens `CpuPlacement`, the gender
  model's `GenderDevice::Cpu` runs on the same backend. A row's output is the same bits alone, in a
  batch and on any pool size (`tests/reference_tiny.rs`, `ot-cpu/tests/compute.rs`).
- **No C++ ML runtime:** no `ort`, ONNX Runtime or CTranslate2 in any encoder role. CPU Whisper
  (lane CPU-W) uses the same `ot-cpu` products.

---

## 8. Python removal map and image size

Measured today in `opentranscribe-backend:otfresh-v080w2`: image **9.2 GB**, site-packages
**8,040 MB**, `/opt/diar-native` 362 MB ([COV] §5 [M]).

| Leaves | Size | Removed by | Python modules deleted with it |
|---|---|---|---|
| `nvidia-*` CUDA wheels | 4,297 MB | [W3] L3-D2/L3-J, RF-X | — |
| `torch` (+ `sympy`, `networkx`), `torchaudio`, `torchcodec`, `torch_audiomentations`, `torch_pitch_shift` | 1,628 + 93 MB + small | [W3], RF-R3, RF-R5, RF-X | `services/speaker_attribute_service.py`, `services/speaker_analysis_models.py` (gender adapter), `services/clustering/similarity.py` (torch part), `services/similarity_service.py` (torch part), `services/redaction/device.py`, `services/chat/reranker_threads.py`, `core/celery_worker_lifecycle.py` (torch part), `utils/{gpu_stats,vram_profiler,hardware_detection}.py` (torch parts), `tasks/transcription/pipeline_error.py` (CUDA classification), `scripts/{benchmark_reranker_threads,probe_torch_thread_scope,gpu_stage_vram_probe,whisper_batch_diag}.py` |
| `onnxruntime-gpu` / `onnxruntime` | 348 MB | RF-X (after L3-E) | `transcription/native_provision.py` |
| `ctranslate2`, `faster-whisper`, `whisperx` | 164 MB | [W3] L3-D2 | `transcription/{transcriber,config,cuda_health,vram_budget}.py`, `transcription/engine/*`, `services/asr/local_provider.py` |
| `pyannote.*`, `speechbrain`, `/opt/diar-native` | ~60 MB [E] + 362 MB | [W3] L3-D1, L3-E; Wave E | `transcription/diarizer.py`, `services/diarization/local_provider.py`, `services/speaker_embedding_service.py` |
| `transformers`, `sentencepiece` | 104 MB | RF-R1, RF-R3 | `redaction/detectors/toxicity.py` (model code) |
| `presidio-analyzer`, `presidio-anonymizer`, `phonenumbers`, `tldextract` | 46 MB + ~10 MB [E] | RF-R1 | `redaction/detectors/pii_presidio.py`, `redaction/pii_pool.py` |
| `spacy`, `thinc`, `blis`, `preshed`, `cymem`, `murmurhash`, `srsly`, `confection`, `weasel`, `spacy-legacy`, `spacy-loggers`, `en_core_web_sm` | 184 MB + ~13 MB [E] | RF-R1 | the `preshed` cap comment in `requirements*.txt` |
| `gliner` (nodeps) | small | RF-R1 | — |
| `sentence-transformers` | small | RF-R2, RF-R4 | `services/chat/{reranker_threads,reranker_warmup}.py` (warm-up becomes a capability probe) |
| `scipy` | ~110 MB [E] | RF-R5 (eval-only users move to `requirements-eval*.txt`, X-1) | `waveform_generator.py` resample path, `clustering/similarity.py` linkage |
| `av`, `ffmpeg-python` | ~70 MB [E] | RF-R5 after RF-M and [W3] | thumbnail/rendition FFmpeg wrappers |
| **Stay** | — | — | `numpy`, `tokenizers` (truncation counting), `global-gender-predictor` (FD-5 outcome: a stdlib-only name lookup), `yt-dlp` (ingestion, not ML) |

**Estimate [E]:** about 7.6 GB leaves; backend image **≈ 1.3–1.6 GB**, one image for GPU and CPU
hosts (no CUDA in the backend at all); the Celery GPU queues, `REDACTION_GPU_DEVICE_ID`,
`GPU_SCALE_*` and the gpu-scale overlay lose their purpose (their removal is [W3]'s and RF-X's,
via `env-audit`). Engine GPU image [E/U]: binary + embedded PTX/cubins ≈ 0.15 GB, FFmpeg ≈ 0.1 GB,
cuBLAS/cuBLASLt runtime libraries (cudakit `libraries`) ≈ 0.6–0.9 GB [U: RF-X measures], no ONNX
Runtime, no cuDNN in the `cuda-rtx30` driver-only build → ≈ 1.0–1.3 GB. Model files are volumes.

---

## 9. What [COV] (and [WN]) said that is now superseded

1. [COV] §0.3, §3.1, §5 "one runtime for every small model: ONNX Runtime on the CPU" → native GPU
   kernels for every GPU model; CPU Rust (no ORT) for spaCy, Presidio, Silero.
2. [COV] §0.4, §1.3 B8 "not in v0.8.0", O-7, LR-N "v0.9.0 proposal" → in v0.8.0 (RF-K0..K2, RF-E1..E5).
3. [COV] O-1 and §6.1 recommendation (a) "replace spaCy NER with GLiNER", LR-D/LR-G's O-1 branches,
   §6.3 risk 1 (behaviour change and re-detection) → spaCy kept and ported whole with exact parity;
   GLiNER stays opt-in; no behaviour change expected.
4. [COV] LR-B (patch `gline-rs`/`orp` to `ort` rc.15) and O-2 → dropped; GLiNER is native (RF-E4).
5. [COV] LR-C "`ot-engine-text` on ort CPU, CUDA-banned", §3.2 features `text-cpu`/`gliner` → GPU
   crate on `ot-encoder`; layering per §3.3.
6. [COV] LR-F "ORT CPU session, never the CUDA EP", D9 "gender ORT-CPU", O-5 → native GPU
   wav2vec2 (RF-E5) behind RF-G; the lite answer moves to FD-3.
7. [COV] §6.4 "0 bytes of new VRAM" → §6's budget (≈ 1.9 GB of new resident weights + arena [E]).
8. [COV] LR-J and O-3 "TEI as the default embedder; ML Commons fallback until v0.9.0" → the engine
   serves embeddings natively; ML Commons leaves in v0.8.0; TEI is at most an operator option (FD-7).
9. [COV] LR-H "rerank on ORT" and O-4 → native in the engine (RF-E2, RF-R2).
10. [COV] §3.4 thresholds (ORT FP32, \|Δ\| ≤ 1e-4) → FP16 native thresholds of §3.1, FP32 oracle
    mode held to the old 1e-4 / 1e-5 bars.
11. [COV] LR-A, XR-0..XR-4 (1 h transcripts, pooled scans, S3a/S3b legs) → RF-A, A-1, P-n, B3-n, V-1 on
    the fixed sets of §5.2.
12. [COV] LR-L / O-8 "NLTK Punkt stays Python" → search Punkt in the engine (RF-N); Snowball and
    stopwords per FD-5.
13. [COV] LR-M (gender from WeSpeaker embeddings, v0.8.x spike) → dropped; native wav2vec2 is the plan.
14. [COV] §6.5 "engine image must ship `libonnxruntime.so`" and [M0] I6's second half → not after RF-V.
15. [COV] §3.1 row 9 / LR-F "port of diar-native `gender.rs`" → policy reference only.
16. [COV] §6.1 tokenizer-file fix "generate `tokenizer.json` at export in a Python venv" → FD-4
    (mirror), because no Python runs at provisioning.
17. [WN] D20 / DN-5 cut line ("ship the bridge on GPU if GN is not green") → GN and LN-E are
    required for v0.8.0.
18. [WN] §7 step 2 (24-hour soak), §3.4 pipeline-leg sets (AMI test-16, Karpathy-10m, ladder) →
    baseline-3 (owner rule 3). O200 stays as the K-leg debugging set only.
19. [WN] DN-1 and §3.4 "GPU 2 when idle" → GPU 1 only.
20. [COV] §5 image estimate "1.5–2 GB" → §8.

---

## 10. Owner decisions still open (recommendation first)

| # | Question | Recommendation |
|---|---|---|
| **FD-1** | Share Whisper's kernels by embedding the Whisper project's built PTX in the `nn` runtime's area enum (one compiled copy, generic launchers), with only new kernels in project `nn`? | **Yes.** Renaming the shared kernels into a neutral project is left to LN-U after GN |
| **FD-2** | No `ort` stepping stones for the newly native models: the Python path stays live (and is the oracle) until each native path passes parity, then is deleted? | **Yes.** It avoids building and deleting a second path per model and the `gline-rs` patch |
| **FD-3** | Lite/CPU image: run the encoders on a native CPU backend (RF-E6) rather than `ort` CPU, and keep CT2 int8 for CPU Whisper (D19) in v0.8.0? | **Yes / yes.** CT2 on the CPU is then the only C++ ML runtime left; a native CPU Whisper is a separate CPU-kernel project. Say no to the second part only if "nothing deferred" covers the CPU tier too |
| **FD-4** | Weights: read Hugging Face safetensors in Rust at provisioning ([WN] DN-7 pattern); convert pickle-only checkpoints (gliner-pii, multilingual-toxic-xlm-roberta [S], toxic-bert [U]) and the missing `tokenizer.json` files once into the project's Hugging Face org (D22/O-11), pinned by revision and sha256; read spaCy from the pinned wheel? | **Yes.** Needs the HF org (owner action already pending under D22) |
| **FD-5** | Snowball stemmer, stopwords, the profanity word list and the WGND name→gender table stay Python (no model runtime); search Punkt moves to the engine? | **Yes.** `nltk` stays a small pure-Python dependency |
| **FD-6** | Licences: `ot-nn`, `ot-encoder`, `ot-spacy`, `ot-spacy-nn`, `ot-pii` Apache-2.0 (NOTICEs credit spaCy/thinc and Presidio, MIT); `ot-engine-text` AGPL-3.0? | **Yes** (DN-2's reasoning: upstream-able) |
| **FD-7** | Search embeddings for existing installs: switch from OpenSearch ML Commons to the engine automatically after the startup parity check, remove ML Commons provisioning, and drop the TEI overlay (or keep it as an operator option)? | **Switch and remove; keep TEI as a documented operator option** (it costs nothing in our images) |
| O-12 | Multilingual toxicity data terms for pt/tr | unchanged: fixtures only |

### 10.1 Owner answers, 2026-12-05 evening (these close §10 and O-3/O-4/O-5/O-12)

- **All recommendations approved** (FD-1, FD-2, FD-6, FD-7; O-3 engine text embedder as search default,
  O-4 reranker in the engine, O-5 gender in the CPU/lite build, O-12 datasets), with these changes:
- **FD-3: no.** "Nothing deferred" covers the CPU tier too. The lite/CPU build runs the encoders on the
  native CPU backend (RF-E6, now unconditional) **and** CPU Whisper moves off CTranslate2 onto a native
  Rust CPU path inside v0.8.0. Add a lane for it after RF-E6 (CPU kernels: GEMM through a maintained Rust
  BLAS crate, the same layer graph as `ot-whisper`'s reference model). No C++ ML runtime remains.
- **FD-5: no.** Snowball stemming, stopwords, the profanity list and the name→gender table move to Rust
  too (e.g. the maintained `rust-stemmers` Snowball port; cite its docs). `nltk` leaves Python.
  - **FD-5 outcome (PYDEP, 2026-12-07).** Done: Snowball stemming, stopwords and word tokens run in the
    engine (`text.lexical`, NLTK-R) and `nltk` is gone from Python. Decided to keep two pure-data lookups
    in the backend, each for a stated reason, to be revisited when the engine has a data-artifact kind
    in its model manifest:
    - **Profanity list** (`services/redaction/data/profanity_en.txt`, 54 terms, matched by a compiled
      stdlib `re` pattern in `detectors/wordlist.py`). It is not a package and has no runtime; the
      match runs at READ time on the text being shown, together with the user's custom words and
      allowlist in the same pass, so moving it would add an engine round trip to every read and remove
      no dependency.
    - **Name→gender** (`global-gender-predictor` 0.0.5, MIT, WGND 2.0 data in 16 gzip shards of about
      1.2 MB, loaded on demand with `json`/`gzip`/`hashlib` only: no numpy, no model, no NLP library).
      It is the production path, not a comparison copy, and has one caller
      (`metadata_speaker_extractor.cross_reference_attributes`, a ±0.1 confidence hint on speaker-ID
      suggestions that are never auto-applied). A Rust port needs the 19 MB table hosted and pinned as
      an engine artifact with its data licence recorded, which buys no capability, so it waits for the
      artifact kind.
- **FD-4, weight hosting, per licence:** host a converted model in the project Hugging Face org **only
  where its licence permits redistributing modified or converted weights** (check each model card and
  licence file; record the verdict and the NOTICE in `docs/benchmark-corpus/model_parity_sets.json` or
  the model manifest). Where redistribution is not clearly permitted, the installer downloads the
  original weights from their upstream source and converts them on the user's machine at
  provisioning, so the licence terms stay with the original. Both paths produce the same pinned sha256
  of the converted output.
- **Deployment shape (owner):** every engine capability (ASR, diarization, text models, the search
  embedder, the reranker) must run both ways: **all in one engine process on a single GPU** for a
  single-host deployment, and **as separately scaled roles** for the cloud (the same binary started with
  a role set, each role scaled on its own, e.g. the embedder as its own service). Design the `Text`
  contract (RF-T1) and the VRAM leases (RF-T2) for both from the start; test both shapes in the wave legs.

---

## 11. First wave to start tonight (F0): paste-ready briefs

Six lanes, all CPU, disjoint files. Launch RF-K0, RF-E1, RF-S1, RF-S2 and RF-A now; launch RF-P1
as well if fewer than two WN lanes are coding (keep ≤ 7 agents and load < 40). Shared files that
will conflict at merge, resolved by the coordinator in the order A, K0, E1, S2, S1, P1:
`engine/Cargo.toml` (members, workspace deps), `engine/crates/ot-engine-server/tests/layering.rs`,
`docs/design/v080_opt_wave1_plan.md` §2.1 crate map, `docs/benchmark-corpus/parity_thresholds.json`.

### 11.1 RF-A: parity harness, oracles and sets

```text
You are lane RF-A of OpenTranscribe v0.8.0. Read first, in this order:
/mnt/nvm/repos/transcribe-app/.claude/worktrees/release-v0.8.0/docs/design/v080_rust_full_pipeline_plan.md
§0, §3.1, §5 and §7.0 (your rules), then docs/design/v080_rust_model_coverage_plan.md §1.1, §3.4,
§4 and LR-A, and docs/design/v080_opt_wn_native_whisper_plan.md §3.1, §3.4 (the pattern you copy).

Worktree: git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/rf-a -b v080/rf-a-parity release/v0.8.0
Model/effort: sonnet / high. No GPU, no stack, no installs.

GOAL: one command that compares every non-Whisper model's Rust output with its Python oracle on a
small fixed set of whole documents/files, plus the oracles and sets themselves.

BUILD:
1. docs/benchmark-corpus/model_parity_sets.json: the sets of plan §5.2 (id, files with absolute
   path + sha256, licence tier, build rule). Tier B never under docs/ outputs.
2. scripts/model_parity/build_sets.py: builds inputs under
   /mnt/nvm/repos/transcribe-app/.claude/work/model-parity/inputs/ from the NAS and the main
   checkout: Earnings-21 transcripts (speech-datasets-c05ab6fd.../earnings21, nlp_references,
   wer_tags projected to CODE-POINT offsets), B3 reference transcripts (Karpathy reference.words.json
   in /mnt/nvm/repos/transcribe-app/benchmark/diarization-boundary/karpathy/..., AMI ES2004a and
   IS1009a under /mnt/nas/datasets/speech/ami), the E21-5 fixed list, the CLU vector list spec.
3. Committed in-house fixtures under backend/tests/fixtures/model_parity/: pii_synthetic.json
   (300 sentences, planted EMAIL/PHONE/SSN/CARD/IBAN/IP/BANK with inflected context words and
   non-ASCII around each entity), rerank_queries.json (50), embed_queries.json (100).
4. Oracles, scripts/model_parity/oracle_<model>.py, CPU FP32, production policy, each writing
   outputs + timings + a sha256 manifest: toxicity (transformers pipeline top_k=None, truncation,
   max_length=512; both models), rerank (CrossEncoder.predict; both models), embed (each of the 7
   catalog models with its modules.json pooling, 128-token window as backend/app/services/embeddings
   truncates), gender (speaker_attribute_service policy: 20 s centre crop, the task's windows and
   vote, per-clip probabilities), gliner (Presidio GLiNERRecognizer with pii_presidio.py's config),
   presidio (pii_presidio._build_analyzer(False) raw results per chunk before _spans_from_raw, and a
   patterns-only variant with SpacyRecognizer removed, plus the NlpArtifacts tokens/lemmas per chunk).
   Run them via §7.0 rule 4 (CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1, the backend venv, python -I).
   torch imports inside functions so --help works without torch.
5. scripts/model_parity/compare.py with kinds: scores (per-label |Δ| + flag agreement at given
   thresholds, near-ties listed not failed), order (rerank, adjacent-gap rule), cosine (+ top-10
   neighbour identity), spans (exact set + score |Δ| + near-threshold listing), labels (gender),
   exact (structural equality, first difference printed).
6. scripts/model_parity/run-model-parity.sh: --model <id>|--all, --side oracle|rust|both, --gpu N,
   --dry-run, --help; refuses GPU 0 through scripts/wn_oracle/leg-common.sh; sets
   CUDA_DEVICE_ORDER=PCI_BUS_ID; caches oracle outputs by input sha; rust side calls
   ot-encoder-bench / ot-spacy example / engine CLI when present, else exits 3 "not built";
   gates with scripts/parity_gate.py --family model on mp.* keys; writes
   docs/benchmark-results/v080/parity/<model>/<date>.{json,md}. Every wait bounded.
7. docs/benchmark-corpus/parity_thresholds.json: mp.* keys with the §3.1 thresholds and a "why".
8. scripts/fetch-rag-eval-data.sh: new group model-parity (civil_comments CC0 tier A,
   Nemotron-PII CC BY 4.0 tier A after reading the artefact LICENSE, textdetox openrail++ tier B)
   with its MANIFEST.tsv; extend, do not write a second fetcher.
9. scripts/model_parity/convert_for_mirror.py (run later by the coordinator, FD-4): pickle-only
   checkpoints to safetensors with torch.load(weights_only=True), tokenizer.json from the fast
   tokenizer, a sha256 manifest. Record which of the 10 model repos lack safetensors or
   tokenizer.json (check the local cache /mnt/nvm/repos/transcribe-app/models/huggingface/hub first).

TESTS (red first; watch each fail): backend/tests/unit/test_model_parity_harness.py: each compare
kind has a failing case (one planted label flip fails `exact`; a tie inside tolerance passes
`scores` and is listed; an order swap beyond the gap fails `order`); the sets manifest validates
(sha256 format, tier present, no tier-B path under docs/); the E21 projection round-trips a known
span (red: off-by-one); run-model-parity.sh --help/--dry-run work and --gpu 0 is refused.
Commands:
  /mnt/nvm/repos/transcribe-app/backend/venv/bin/pytest -v backend/tests/unit/test_model_parity_harness.py
  bash -n scripts/model_parity/run-model-parity.sh && scripts/model_parity/run-model-parity.sh --dry-run --all --gpu 1
  scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
Smoke each oracle on 3 inputs on CPU; the full oracle run is the coordinator's leg A-1.

COMMITS (one scope each): feat(parity): add the model parity sets and their manifest ·
feat(parity): add Python oracles for the text and gender models · feat(parity): compare engine
outputs with the oracles in one command · feat(scripts): fetch the model-parity datasets with their
licence tiers · chore(parity): add the model parity thresholds · feat(tools): convert pickle-only
checkpoints for the model mirror.
REPORT per plan §7.0 rule 9, plus the table of repos lacking safetensors/tokenizer.json.
```

### 11.2 RF-K0: the `nn` kernel project and `ot-nn`

```text
You are lane RF-K0 of OpenTranscribe v0.8.0. Read first:
docs/design/v080_rust_full_pipeline_plan.md §0, §3.2, §3.3, §7.0 (rules); then
docs/design/v080_opt_wn_native_whisper_plan.md §2.3, §2.4, §3.2 (tolerance classes, scaled excess),
§5.0 and §5.2 (LN-B1, the brief you mirror); docs-site/docs/developer-guide/engine-kernels.md;
engine/xtask/src/kernels/projects.rs; engine/kernels/manifest.toml;
engine/kernels/ot-whisper-kernels/src/{lib,common,wenc,wgelu,wattn}.rs and wattn/flash.rs;
engine/crates/ot-whisper/src/{kernels.rs,kernels/enc.rs,kernels/attn.rs,parity/*,reference/{ops,scale}.rs}
and tests/kernel_tolerances.toml; cudakit docs/guide.md §2–§6 and docs/design.md "Kernel areas and
PTX tier crates" (/mnt/nvm/repos/cudakit @ ba44686); speakrs crates/speakrs-cuda-kernels/Cargo.toml
(tier features); the cuda-oxide book appendix/supported-features.md (/mnt/nvm/repos/cuda-oxide).

Worktree: git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/rf-k0 -b v080/rf-k0-nn-kernels release/v0.8.0
Model/effort: opus / high. You may run scripts/kernel-builder.sh (owner-approved) to compile;
never commit PTX/cubins/area manifests. No GPU.

GOAL: the shared encoder kernels every new model needs, with references and parity tests, and a
runtime crate that also loads the reused Whisper areas (FD-1).

BUILD:
1. engine/kernels/ot-nn-kernels/ (Apache-2.0, SPDX headers), tier crates engine/crates/ot-nn-ptx-sm75
   and -sm80 (generated layout as ot-whisper-ptx-*), NN project const in xtask projects.rs, areas in
   engine/kernels/manifest.toml with state = "source-only": nembed, nattn (lens h64 + h32 only),
   nconv, npool, nhead (plan §3.2 table rows marked K0).
2. engine/crates/ot-nn: NnKernels area enum embedding nn areas AND the whisper project's wenc,
   wgelu, wattn PTX through ot-whisper-ptx-* const lookups (cudakit guide §3); launchers (only
   unsafe, // SAFETY:, shape checks first). For the reused entries: make ot-whisper's launchers in
   kernels/enc.rs and kernels/attn.rs generic over the runtime in ONE commit
   (refactor(engine): ...); if that file is being changed by a WN lane on release/v0.8.0 when you
   start (git log -3 on it), write thin launchers in ot-nn instead plus a test that their parameter
   lists equal the Whisper launchers', and say so in the report.
3. Host references (f64 inside, f32 at PyTorch's rounding points, as ot-whisper reference/ops.rs)
   for every new kernel, in ot-nn/src/reference/; tolerance rows in
   ot-nn/tests/kernel_tolerances.toml using ot_whisper::parity (no copy of the metric).
4. bin ot-nn-bench kernels --all --report <json> (the E-leg caller until model lanes land).
5. Workspace members, layering.rs rows (ot-nn -> ot-whisper only; CUDA allowed), W1 §2.1 crate map row.

KERNEL NOTES: nattn_flash_lens_* = wattn/flash.rs's algorithm with a per-item `lens` buffer and
the scale as a parameter; keys >= lens[g] are -inf exactly as frames are today. nconv_im2col1d is
generic in kernel/stride/padding; nconv_groupnorm_time normalises each channel over time (wav2vec2
conv0: GroupNorm(512, 512)); nconv_grouped is the 16-group positional conv (k 128, pad 64).

TESTS (CPU, red first): each reference vs a PyTorch CPU computation dumped by a committed script
(scripts/encoder_oracle/kernel_refs.py, run per plan §7.0 rule 4) within its class; planted
defects that must fail by >= 2x the limit: lens ignored (keys past the length used), scale
hard-coded 1/8 on h32, im2col stride off by one, group norm over channels instead of time, mean
pool including masked rows. scripts/kernel-builder.sh build --project nn compiles every area.
Commands:
  cd engine && export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/rf-k0 CARGO_BUILD_JOBS=4
  ../scripts/engine-cargo-hook.sh fmt && ../scripts/engine-cargo-hook.sh clippy
  cargo test --locked -p ot-nn && cargo test --locked -p ot-engine-server --test layering
  ../scripts/kernel-builder.sh build --project nn
  cd .. && scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)

COMMITS: build(kernels): add the nn kernel project and its tier crates · feat(kernels): add
embedding and length-masked flash attention kernels · feat(kernels): add 1-D convolution and group
norm kernels · feat(kernels): add pooling and head activation kernels · feat(engine): load the nn
and shared Whisper kernel areas in ot-nn · (if taken) refactor(engine): make the Whisper encoder
launchers generic over the runtime.
PENDING LEG: E-1 (coordinator builds artifacts, runs ot-nn-bench kernels on GPU 1).
REPORT per plan §7.0 rule 9.
```

### 11.3 RF-E1: `ot-encoder` core and the BERT-family host reference

```text
You are lane RF-E1 of OpenTranscribe v0.8.0. Read first:
docs/design/v080_rust_full_pipeline_plan.md §0, §2, §3.1 rows 6-14, §3.3, §7.0 (rules);
docs/design/v080_opt_wn_native_whisper_plan.md §2.2 (WN-10: the runtime takes ids, not text), §5.6
(LN-C1, the brief you mirror); engine/crates/ot-whisper/src/{st,weights,manifest,layout,encoder}.rs,
reference/{ops,scale,model/*}.rs, parity/*; transformers 5.10.4 sources in
/mnt/nvm/repos/transcribe-app/backend/venv/lib/python3.12/site-packages/transformers/models/
{bert/modeling_bert.py,xlm_roberta/modeling_xlm_roberta.py,distilbert/modeling_distilbert.py};
sentence-transformers models/{Pooling,Dense,Normalize}.py and cross_encoder/CrossEncoder.py;
docs.rs safetensors 0.8.0.

Worktree: git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/rf-e1 -b v080/rf-e1-encoder-core release/v0.8.0
Model/effort: opus / high. No GPU.

GOAL: crate ot-encoder (Apache-2.0) and bin ot-encoder-bench: model config and manifest, weight
loading from a Hugging Face snapshot's safetensors into our layout (fused QKV [3d, d] so the flash
kernels read QKV; reuse ot_whisper::st, do not copy it), and the FP32 host reference of the bert
family (BERT, RoBERTa/XLM-R with position offset padding_idx+1, DistilBERT) with every head:
sequence classification (activation from config: problem_type multi_label -> sigmoid, else softmax),
cross-encoder raw logit, sentence-transformers pooling (mean/cls, Normalize, Dense+tanh for
distiluse). The reference is the device path's oracle and, under FD-3, the CPU backend; write it
clear first, fast later. The crate takes token ids and masks; tokenization is ot-engine-text's.

BUILD: engine/crates/ot-encoder/src/{lib,config,manifest,weights,layout}.rs,
src/reference/{bert,ops}.rs (ops reuse ot_whisper::reference::ops where identical), src/heads/,
bin engine/crates/ot-encoder-bench (subcommand `reference --model <snapshot> --ids <json>`);
scripts/encoder_oracle/tiny_bert.py (seeded tiny BERT/RoBERTa/DistilBERT configs, dumps
safetensors + per-layer activations + head outputs; CPU per plan §7.0 rule 4) and
scripts/encoder_oracle/real_refs.py (toxic-bert, ms-marco-MiniLM-L-6-v2, all-MiniLM-L6-v2 from the
main checkout's HF cache on 3 inputs each; outputs outside git, a sha256 manifest committed).
Workspace members, layering.rs (ot-encoder -> ot-whisper; ot-encoder-bench -> ot-encoder), W1 §2.1
crate map rows. Do not create ot-nn (lane RF-K0 owns it); the device path is lane RF-E2's.

TESTS (CPU, red first): tests/reference_tiny.rs per family, layer by layer, rel-L2 <= 1e-6
(red: post-LN applied pre-residual; RoBERTa position offset 0); tests/reference_real.rs (ignored
unless OT_ENCODER_REAL_DIR is set) logits |Δ| <= 1e-5 for toxic-bert and the cross-encoder,
cosine >= 0.999999 for MiniLM (red: mean pool counts padding); a weight file whose tensor shape
or sha differs from the manifest is refused (red: accept it).
Commands:
  cd engine && export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/rf-e1 CARGO_BUILD_JOBS=4
  ../scripts/engine-cargo-hook.sh fmt && ../scripts/engine-cargo-hook.sh clippy
  cargo test --locked -p ot-encoder -p ot-encoder-bench && cargo test --locked -p ot-engine-server --test layering
  cd .. && scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)

COMMITS: build(engine): add the ot-encoder crate to the map and layering · feat(engine): load
encoder weights from Hugging Face safetensors · feat(engine): add the BERT-family host reference ·
feat(engine): add classification, cross-encoder and pooling heads to the reference ·
feat(parity): add tiny and real encoder oracles.
PENDING: none of its own (RF-E2 builds the device path on this).
REPORT per plan §7.0 rule 9.
```

### 11.4 RF-S1: `ot-spacy` package loader, vocabulary and tokenizer

```text
You are lane RF-S1 of OpenTranscribe v0.8.0. Read first:
docs/design/v080_rust_full_pipeline_plan.md §2 (spaCy facts), §4 entirely, §5.2 (E21, B3, TOK-ADV),
§7.0 (rules). Sources (exact versions, in
/mnt/nvm/repos/transcribe-app/backend/venv/lib/python3.12/site-packages/): spacy/tokenizer.pyx
(incl. Tokenizer.explain), spacy/strings.pyx (hash64 seed 1, line 68), spacy/vocab.pyx,
spacy/lexeme.pyx, spacy/attrs.pyx, spacy/lang/{lex_attrs,char_classes,punctuation,tokenizer_exceptions}.py,
spacy/lang/en/{lex_attrs,stop_words,tokenizer_exceptions,punctuation}.py, murmurhash/mrmr.pyx and its
bundled C sources, srsly msgpack + msgpack_numpy encoding; the package
en_core_web_sm/en_core_web_sm-3.8.0/{config.cfg,meta.json,tokenizer,vocab/*}; docs.rs for
fancy-regex, rmp-serde or rmpv, zip (pin exact versions, cite pages).

Worktree: git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/rf-s1 -b v080/rf-s1-spacy-tokenizer release/v0.8.0
Model/effort: opus / high. CPU only.

GOAL: crate ot-spacy (Apache-2.0, NOTICE crediting spaCy MIT) that reads the original
en_core_web_sm 3.8.0 package files (no Python export), and produces tokens identical to spaCy's:
text, code-point idx, trailing whitespace, and every lexeme attribute the models use (ORTH, LOWER,
NORM incl. tokenizer-exception NORM and lexeme_norm lookup, PREFIX, SUFFIX, SHAPE, IS_SPACE, SPACY,
IS_PUNCT, IS_STOP, LIKE_NUM) with their StringStore hashes. Prefix/suffix/infix and url_match
patterns compile with fancy-regex (look-around). Also spend <= 30 minutes searching crates.io and
GitHub for an existing maintained Rust spaCy port and record the result.

BUILD: engine/crates/ot-spacy/src/{lib,package,strings,lexeme,attrs,tokenizer,regex_compat}.rs;
example binary `spacy_tokens` (reads texts, prints the token table as JSON) for the parity runner;
scripts/spacy_oracle/dump_tokens.py (CPU, plan §7.0 rule 4): for each document, every token and
attribute + hash; builds TOK-ADV (~10,000 adversarial strings: URLs, emails, numbers with units,
contractions, emoji, CJK, combining marks, hyphenation, quotes, whitespace runs) from Earnings-21
text plus generated cases. Commit TOK-ADV and its goldens (<= 5 MB) under
engine/crates/ot-spacy/tests/fixtures/; E21/B3 dumps go to
/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/spacy/ with a committed sha256 manifest.
Workspace members, layering.rs (ot-spacy: no internal deps yet; CUDA-banned), W1 §2.1 row.
Do NOT create ot-spacy-nn (lane RF-S2 owns it; RF-S3 joins them later).

TESTS (red first): hash vectors equal Python's for 1,000 strings (red: seed 0); word_shape and
NORM tables (red: NORM ignores exceptions); TOK-ADV identical boundaries and attributes (red: drop
the infix look-behind); package loader reads every file and the strings.json count matches.
An ignored test runs E21 + B3 when OT_SPACY_PARITY_DIR is set (leg S-1).
Commands:
  cd engine && export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/rf-s1 CARGO_BUILD_JOBS=4
  ../scripts/engine-cargo-hook.sh fmt && ../scripts/engine-cargo-hook.sh clippy && ../scripts/engine-cargo-hook.sh deny
  cargo test --locked -p ot-spacy && cargo test --locked -p ot-engine-server --test layering
  OT_SPACY_PARITY_DIR=/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/spacy cargo test --locked -p ot-spacy -- --ignored
  cd .. && scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)
(You may run the E21 tokenizer parity yourself: it is CPU and takes minutes.)

COMMITS: build(engine): add the ot-spacy crate to the map and layering · feat(engine): read the
spaCy model package natively · feat(engine): hash strings and lexeme attributes as spaCy does ·
feat(engine): port the spaCy tokenizer · feat(parity): add the spaCy tokenizer oracle and
adversarial set.
REPORT per plan §7.0 rule 9, plus: Earnings-21 token parity result, any regex constructs that
needed translation, the Rust-port search result.
```

### 11.5 RF-S2: `ot-spacy-nn` thinc layers, tagger and transition systems

```text
You are lane RF-S2 of OpenTranscribe v0.8.0. Read first:
docs/design/v080_rust_full_pipeline_plan.md §2 (spaCy facts), §4 entirely, §7.0 (rules). Sources in
/mnt/nvm/repos/transcribe-app/backend/venv/lib/python3.12/site-packages/:
thinc/layers/{hashembed,maxout,layernorm,expand_window,residual,with_array,list2ragged,ragged2list,softmax,linear,chain,concatenate,clone}.py,
thinc/backends/{numpy_ops.pyx (hash at line 310, maxout, seq2col),ops.py,cpu_kernels.hh},
thinc/model.py (to_bytes/from_bytes), spacy/ml/models/{tok2vec,parser}.py, spacy/ml/tb_framework.py,
spacy/ml/parser_model.pyx, spacy/ml/_precomputable_affine.py, spacy/pipeline/{tagger.pyx,transition_parser.pyx},
spacy/pipeline/_parser_internals/{_state.pxd,_state.pyx,stateclass.pyx,transition_system.pyx,arc_eager.pyx,ner.pyx,nonproj.pyx};
en_core_web_sm-3.8.0/{config.cfg,tok2vec/*,tagger/*,parser/*,ner/*}.

Worktree: git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/rf-s2 -b v080/rf-s2-spacy-nn release/v0.8.0
Model/effort: opus / high. CPU only.

GOAL: crate ot-spacy-nn (Apache-2.0, NOTICE crediting spaCy/thinc MIT): a reader for thinc's
model bytes (msgpack + numpy extension) and, all in f32 as NumpyOps: HashEmbed (MurmurHash3
x86_128 on uint64 with the layer's seed), MultiHashEmbed, MaxoutWindowEncoder (per-document zero
padding = receptive field), the tagger softmax, the TransitionBasedParser model (lower linear,
PrecomputableAffine over nF state tokens, maxout, upper linear), the ArcEager and BiluoPushDown
transition systems (state, context features: nF 3 for ner, 8 for the parser, move validity,
greedy best-valid loop, set_annotations) and nonproj.deprojectivize. Input per document: the
per-token attribute hash arrays (ot-spacy will supply them in RF-S3; here they come from the
oracle dump). Output: tags, heads, deps, entities.

BUILD: engine/crates/ot-spacy-nn/src/{lib,thinc_bytes,hash,layers/*,tok2vec,tagger,parser_model,
state,arc_eager,ner,nonproj,greedy}.rs; scripts/spacy_oracle/dump_nn.py (CPU, plan §7.0 rule 4):
per document the attribute arrays, each tok2vec output, tagger scores, parser and NER action
sequences with valid masks and score vectors per step, final annotations; commit goldens for 20
documents (<= 5 MB) under engine/crates/ot-spacy-nn/tests/fixtures/, the rest outside git with a
sha256 manifest. Workspace members, layering.rs (no internal deps; CUDA-banned), W1 §2.1 row.

TESTS (red first): every parameter read from the package hashes equal to the oracle dump's;
per layer rel-L2 <= 1e-6 vs thinc (red: expand_window pads across documents; wrong hash seed);
REPLAY test: the oracle's action sequences through the Rust state machines give identical
annotations, independent of numerics (red: allow an entity to begin on a whitespace token;
skip deprojectivize); end-to-end actions identical on the 20 documents; a margin report (smallest
best-minus-runner-up per step) printed by the bench example.
Commands:
  cd engine && export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/rf-s2 CARGO_BUILD_JOBS=4
  ../scripts/engine-cargo-hook.sh fmt && ../scripts/engine-cargo-hook.sh clippy && ../scripts/engine-cargo-hook.sh deny
  cargo test --locked -p ot-spacy-nn && cargo test --locked -p ot-engine-server --test layering
  cd .. && scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)

COMMITS: build(engine): add the ot-spacy-nn crate to the map and layering · feat(engine): read
thinc model weights natively · feat(engine): port the thinc tok2vec layers · feat(engine): port the
spaCy tagger and parser model · feat(engine): port the arc-eager and BILUO transition systems ·
feat(parity): add the spaCy model oracle dumps.
REPORT per plan §7.0 rule 9, plus the smallest decision margin seen and where.
```

### 11.6 RF-P1: `ot-pii` Presidio recognizers (launch if ≤ 1 WN lane is coding)

```text
You are lane RF-P1 of OpenTranscribe v0.8.0. Read first:
docs/design/v080_rust_full_pipeline_plan.md §3.1 row 9, §7.0 (rules);
docs/design/v080_rust_model_coverage_plan.md LR-E (scope rule, file list, validators, the
phonenumber/tldextract gaps of §6.1); backend/app/services/redaction/detectors/pii_presidio.py:36-135
(_ENTITY_MAP, our custom SSN recognizer); Presidio 2.2.366 in
/mnt/nvm/repos/transcribe-app/backend/venv/lib/python3.12/site-packages/presidio_analyzer/:
analyzer_engine.py, entity_recognizer.py (remove_duplicates), pattern_recognizer.py,
recognizer_registry/*, predefined_recognizers (the recognizers for EMAIL_ADDRESS, PHONE_NUMBER,
US_SSN, CREDIT_CARD, IBAN_CODE, IP_ADDRESS, US_BANK_NUMBER), context_aware_enhancers/
lemma_context_aware_enhancer.py; docs.rs for regex, fancy-regex, phonenumber, a public-suffix crate.

Worktree: git -C /mnt/nvm/repos/transcribe-app worktree add .claude/worktrees/rf-p1 -b v080/rf-p1-pii-recognizers release/v0.8.0
Model/effort: opus / high (privacy-critical: a silent recall loss leaks PII). CPU only.

GOAL: crate ot-pii (Apache-2.0, NOTICE crediting Presidio MIT; no engine deps; CUDA-banned):
Presidio-compatible pattern recognizers, validators (Luhn, IBAN country formats + mod-97, SSN
invalidate rules, IP via std::net, email with a public-suffix check pinned to tldextract 5.4.0's
snapshot), phone detection matching PhoneRecognizer's behaviour (if the phonenumber crate has no
matcher, port the leniency logic you need and say so), the LemmaContextAwareEnhancer taking
tokens + lemmas + indices from the caller (RF-P2 wires ot-spacy), and remove_duplicates. Output
raw (entity, start, end, score, recognizer) in CODE POINTS, as Presidio returns before
_spans_from_raw. Scope rule: port only recognizers whose entity is in _ENTITY_MAP, AND first prove
by reading AnalyzerEngine/remove_duplicates whether a dropped recognizer can change a kept span;
if it can, port it too and say why.

BUILD: engine/crates/ot-pii/src/{lib,patterns,validators,phone,email,context,dedup,offsets}.rs
(patterns and base scores as data with attribution); scripts/model_parity/... is RF-A's — your
oracle is scripts/pii_oracle/dump_patterns.py (CPU, plan §7.0 rule 4: Presidio patterns-only with
our SSN recognizer, raw results + NlpArtifacts tokens/lemmas per chunk) over PII-300 (if RF-A has
not merged, generate an interim 100-sentence set under engine/crates/ot-pii/tests/fixtures/ with
planted entities, inflected context words and non-ASCII text) and the 2,000-char chunks of
B3/E21 transcripts; goldens <= 5 MB committed; a fuzz target engine/fuzz/fuzz_targets/pii_detect.rs
(pathological input stays under a time bound). Workspace members, layering.rs, W1 §2.1 row.

TESTS (red first): tests/golden_patterns.rs identical (entity, start, end, recognizer), score
|Δ| <= 1e-9 (red: drop the context enhancer -> bank-number scores below 0.4); per-recognizer tests
with Presidio's own test vectors (cite presidio's tests files); proptest: no span splits a code
point (red: byte offsets).
Commands:
  cd engine && export CARGO_TARGET_DIR=/mnt/nvm/repos/transcribe-app/.claude/tmp/cargo-target/rf-p1 CARGO_BUILD_JOBS=4
  ../scripts/engine-cargo-hook.sh fmt && ../scripts/engine-cargo-hook.sh clippy && ../scripts/engine-cargo-hook.sh deny
  cargo test --locked -p ot-pii && cargo test --locked -p ot-engine-server --test layering
  cd .. && scripts/safe-precommit.sh run --files $(git diff --name-only release/v0.8.0)

COMMITS: build(engine): add the ot-pii crate to the map and layering · feat(engine): add
Presidio-compatible PII pattern recognizers · feat(engine): add PII validators for cards, IBAN,
SSN and IP · feat(engine): detect phone numbers and email addresses · feat(engine): score PII
context words like Presidio · test(engine): fuzz the PII detector.
REPORT per plan §7.0 rule 9, plus every phone/email mismatch class you could not close.
```

---

## 12. Estimates and items not verified

- All VRAM figures in §6 except Whisper's ([WN] §2.5) and speakrs' ([MP] §3.3) are [E] from
  parameter counts; V-1 replaces them.
- Image sizes in §8 beyond the measured site-packages rows are [E]; RF-X measures.
- Whether FP16 encoders reach the [EMB] cosine ≥ 0.9999 bar [U: first P-n leg]; fallback: FP32
  for the last layer or FP32 mode for embedders (weights are small).
- Whether `scriptrs::VadModel` exposes per-window probabilities the engine needs [U: RF-V].
- Whether `toxic-bert` ships safetensors and which repos need the mirror [U: RF-A item 9].
- Whether thinc's msgpack-numpy encoding is fully readable natively [U: RF-S2; fallback FD-4].
- Whether any Presidio recognizer outside `_ENTITY_MAP` affects kept spans [U: RF-P1].
- The `phonenumber` crate's matcher coverage and metadata version vs Python 9.0.43 [U: RF-P1].
- Overlap of RF-M with L2-F (waveform) and [W3] Media.Redact [U: RF-M reads first].
- Lane-day and wave dates in §7.2 are [E]; the critical path stays [WN]'s GN (target 2027-02-12,
  committed 2027-02-26).
- `run-baseline3.sh` is in flight in lane `v080-ln-bench` [U].

## 13. References

- Repository: `engine/Cargo.toml`, `engine/kernels/manifest.toml`, `engine/xtask/src/kernels/projects.rs`,
  `engine/kernels/ot-whisper-kernels/src/{wenc,wgelu,wattn}.rs`, `wattn/flash.rs`,
  `engine/crates/ot-whisper/src/{lib,st,weights,kernels}.rs`, `engine/crates/ot-engine-diar/{Cargo.toml,src/load.rs}`,
  `engine/crates/ot-engine-server/Cargo.toml`, `engine/crates/ot-engine-vad/src/silero.rs`,
  `engine/models/manifest.toml`, `backend/app/services/redaction/detectors/pii_presidio.py`,
  `backend/app/services/speaker_attribute_service.py`, `backend/app/services/clustering/similarity.py`,
  `backend/app/core/{embedding_models,chat_defaults}.py`, `scripts/kernel-builder.sh`, `scripts/wn_oracle/`.
- Upstream clones (local): avencera/speakrs `f359ab1` (0.8.1), avencera/scriptrs `fdc42fd` (pin
  0.5.1 = `859cea0`), avencera/cudakit `ba44686` (0.3.0, `docs/guide.md`, `docs/design.md`),
  NVlabs/cuda-oxide (rev pinned in [WN] §12). sam3rs (native CLIP text encoder, [COV] B8) is not
  cloned locally [U]; it is cited as a blueprint only.
- Python sources at the exact pinned versions in `backend/venv` site-packages: spaCy 3.8.18,
  thinc 8.3.14, murmurhash, `en_core_web_sm` 3.8.0, presidio-analyzer 2.2.366, transformers
  5.10.4, sentence-transformers 5.7.0, gliner 0.2.30, torch 2.11.0.
- Docs: cudakit guide (§2 profile and library policy, §3 kernel areas, §4 loading, §5 GEMMs and
  `MatmulPlan`, §6 graphs); the cuda-oxide book; docs.rs for `tokenizers`, `fancy-regex`,
  `rmp-serde`/`rmpv`, `zip`, `kodama`, `phonenumber`, `safetensors` 0.8.0; OpenAI embeddings API
  reference; Hugging Face TEI docs (only for FD-7's operator option); Higham, *Accuracy and
  Stability of Numerical Algorithms* §3.1 (the scaled-excess bound reused from [WN] §3.2).
- Owner decisions: [COV] §9 "Owner answers, 2026-12-05 (final)"; [M0] §4 baseline-3; the
  2026-12-05 evening answers (kernel builder for lanes approved).
