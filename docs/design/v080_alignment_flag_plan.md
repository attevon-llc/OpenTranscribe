# v0.8.0: optional wav2vec2 CTC forced alignment for word timestamps

Status (2026-12-09): built and merged: wav2vec2 CTC word alignment in the engine behind a flag (`b8a185230`, rf-al),
the alignment measurement helpers and baseline-3 results (`681eb7726`), and forced alignment of one edited segment
(`402a06854`). The section 11 wave runs are still pending. Original status: **plan** (2026-12-06, branch `v080/rf-al-alignment-flag`, cut from `release/v0.8.0` at
`748d2d78e`). Owner request: Whisper's own word timestamps (cross-attention DTW, `ot-whisper`'s
`align` module, LN-C4) stay the default. An optional second pass, CTC forced alignment with a
wav2vec2 model (the WhisperX approach), can be switched on **per language** for tighter word
timing, aligning small chunks so an error cannot drift past its chunk. The flag ships **OFF**
unless the measurement in section 8 shows a clear win at small cost.

A fresh agent executes sections 3 to 9 in the order of section 10. Nothing here needs the owner
except the default (section 8.3), which the measurement decides and the report states.

## 0. Decisions in one screen

| # | Decision | Section |
|---|---|---|
| A1 | Algorithm: per chunk, wav2vec2 CTC emissions → `log_softmax` → **Viterbi over the CTC state lattice** (blank-interleaved, 2L+1 states), exactly `torchaudio.functional.forced_align`'s recursion, window and tie rules, then `merge_tokens` spans → character spans → word start/end. Out-of-vocabulary characters use WhisperX 3.8.6's **wildcard** column (max non-blank log-prob per frame). | §2 |
| A2 | Chunks: one chunk per Whisper segment; a segment longer than `max_chunk_seconds` (default 10 s, at most 20 s, the encoder's clip limit) is split at the midpoint of the widest DTW word gaps. Aligned words can never leave their chunk, which is what bounds drift. A chunk that cannot be aligned (too few frames for its tokens, no tokens) keeps its DTW times. | §2.3 |
| A3 | No maintained crate does CTC forced alignment in a form we can use (survey §3); the Viterbi is a small, tested Rust implementation in a new CPU crate `ot-engine-align`, checked against `torchaudio.functional.forced_align` 2.11.0 on committed fixtures. | §3, §6 |
| A4 | First model set: **English only**, `facebook/wav2vec2-base-960h` @ `22aad52d435eb6dbaf354bdad9b0da84ce7d6156` (Apache-2.0, safetensors from the publisher; the same fairseq checkpoint as torchaudio's `WAV2VEC2_ASR_BASE_960H`, WhisperX's English default). Other languages are follow-ups (§4.2). | §4 |
| A5 | The model runs on `ot-encoder`'s existing wav2vec2 paths (FP32 host reference, FP16 CUDA path, both already proven on the gender model) with a new **CTC head** (`lm_head`, a per-frame linear layer). No new kernels. | §5 |
| A6 | Setting: DB-backed `SystemSettings` key `engine.forced_alignment_languages` (CSV of ISO 639-1 codes, default empty = off), admin Engine panel, 12 locales; it travels in the frozen config snapshot to `AsrOptions.align_languages` (proto field 14, feature `jobs.align`). The engine aligns when the transcript's language is listed **and** it serves a verified alignment set for it; otherwise Whisper's times stand, and `Provenance.word_timing` says which ran. | §7 |
| A7 | Measurement: baseline-3 through the engine (`scripts/bench/wn_oracle/run-baseline3-engine.sh`) on GPU 1, alignment off vs on, scored by `scripts/bench/parity/asr_metrics.py` (word-start median/p90 abs error, % within 20/50/100/200 ms), plus the `align` stage seconds and peak VRAM. Results in `docs/results/benchmarks/v080/rf-al/README.md`. | §8 |

## 1. Read first (with intent)

- `engine/crates/ot-encoder/src/{audio.rs,head.rs,backend.rs,export/wav2vec2.rs,reference/wav2vec2.rs,families/wav2vec2.rs,layout.rs,heads/mod.rs,manifest.rs}`: the wav2vec2 front end, the head enum, the exporter (accepts only `Wav2Vec2ForSequenceClassification` today), the FP32 host reference and the CUDA path. The CTC head slots in where `Head::MeanClassify` does.
- `engine/crates/ot-engine-diar/src/gender_model.rs` and `engine/crates/ot-engine-server/src/diar/gender.rs`: how a verified model set (`[models.gender] dir`) is exported in memory and loaded on the host or the card; the alignment model is loaded the same way.
- `engine/crates/ot-engine-server/src/jobs/{work.rs,request.rs}` and `asr/{mod.rs,recognise.rs}`: `WorkStage` runs recognition beside diarization; `Transcript { language, segments: Vec<pb::Segment> }` is what alignment refines in place.
- `engine/crates/ot-engine-asr/src/validate.rs::validate_words`: the word invariants aligned words must keep (finite, `start < end`, ordered starts, inside the file).
- `engine/models/manifest.toml`, `engine/crates/ot-engine-server/src/models/provision.rs`: model sets, pins, `serve_status`.
- `backend/app/api/endpoints/engine_roles/engine_settings.py`, `backend/app/engine_client/config.py` (`to_snapshot`), `backend/app/engine_client/{request_builder.py,contract.py}`, `frontend/src/components/settings/EngineSettings.svelte`: the settings pattern end to end.
- `scripts/wn_oracle/{run-baseline3-engine.sh,engine_baseline3.py}`, `scripts/parity/{align.py,asr_metrics.py}`: the measurement harness and the word-start metric.

## 2. The algorithm

### 2.1 Sources

- WhisperX v3.8.6, `whisperx/alignment.py` (BSD-2-Clause), <https://github.com/m-bain/whisperX/blob/v3.8.6/whisperx/alignment.py>:
  `DEFAULT_ALIGN_MODELS_TORCH` / `DEFAULT_ALIGN_MODELS_HF` (lines 32-80), the per-segment loop of
  `align()` (lowercase, spaces as `|`, unknown characters as a wildcard column, one wav2vec2 pass
  per segment, `log_softmax`, trellis, backtrack, `merge_repeats`, frame → seconds by
  `duration / frames`, word = min char start .. max char end).
- PyTorch tutorials: "CTC forced alignment API tutorial"
  (<https://docs.pytorch.org/audio/2.8/tutorials/ctc_forced_alignment_api_tutorial.html>, the
  `torchaudio.functional.forced_align` + `merge_tokens` API) and "Forced Alignment with
  Wav2Vec2" (<https://docs.pytorch.org/audio/2.8/tutorials/forced_alignment_tutorial.html>, the
  trellis/backtrack WhisperX copies).
- `torchaudio.functional.forced_align` reference
  (<https://docs.pytorch.org/audio/2.8/generated/torchaudio.functional.forced_align.html>) and its
  CPU kernel `src/libtorchaudio/forced_align/cpu/compute.cpp` (BSD-2-Clause): the recursion, the
  reachable-state window and the tie rules ported here. Verified present in torchaudio 2.11.0
  (2026-12-06).
- A. Graves et al., "Connectionist Temporal Classification", ICML 2006: the CTC state lattice.
- transformers 5.10.4 `Wav2Vec2ForCTC` (`modeling_wav2vec2.py`): `lm_head` is a linear layer on
  the last hidden state (dropout is identity at inference); the CTC blank is
  `config.pad_token_id`.

### 2.2 One chunk

Input: the chunk's PCM (16 kHz, `[t0, t1)` on the file timeline), its words (Whisper's text,
leading space and punctuation kept), the model's vocabulary and blank id.

1. **Tokens.** Per word: lowercase (Unicode `to_lowercase`), drop characters of Unicode general
   category punctuation that are not in the vocabulary (`'` is in it and stays), map every other
   character not in the vocabulary (digits, symbols, foreign script) to the **wildcard**. A word
   left with no character becomes one wildcard token, so every word owns at least one token and
   therefore at least one frame (this is what keeps `start < end`). Between words the word
   delimiter `|` (when the vocabulary has one); none before the first or after the last word.
   Vocabulary keys are lowercased once at load (WhisperX does the same: `c.lower()`).
2. **Emissions.** The wav2vec2 pass with the CTC head over the chunk (`do_normalize` applied by
   the encoder), `log_softmax` per frame in `f64` on the host. With a wildcard present, one
   extra column = the frame's max over non-blank columns (WhisperX 3.8.6).
3. **Viterbi.** `torchaudio`'s `forced_align` recursion over states `s = 0..2L` (even = blank,
   odd = token `(s-1)/2`): `α[0][s]` for the first one or two states, then
   `α[t][s] = e[t][label(s)] + max(α[t-1][s], α[t-1][s-1], α[t-1][s-2] if s is a token and
   token(s) ≠ token(s-2))`, restricted to the reachable window the kernel advances per frame
   from `L + R` (`R` = adjacent repeats), with its tie rule: the skip wins only if strictly
   greater than both others, then the one-step move only if strictly greater than both, else
   stay. End at `S-1` if `α[T-1][S-1] > α[T-1][S-2]`, else `S-2`; backtrack. Infeasible
   (`T < L + R`) → the chunk keeps its DTW times. Two adjacent wildcards count as a repeat (they
   share one column), as in torchaudio.
4. **Spans.** `merge_tokens`: consecutive frames on the same non-blank state make one span
   `[start_frame, end_frame)`. Word start = its first token's span start, end = its last token's
   span end; `|` spans belong to no word.
5. **Seconds.** `t = t0 + frame · (samples / frames) / 16000` (the tutorial's ratio; WhisperX's
   `duration / frames` is the same number). Rounded to the millisecond as WhisperX does.

Word `probability` stays Whisper's (it is the recognition confidence; the CTC score is a
different quantity and the contract has no field for it). Segment bounds are unchanged; aligned
words lie inside them because chunks do.

### 2.3 Chunks and drift

WhisperX aligns one whole segment per pass. Whisper segments here are usually 2-10 s, so most
segments are one chunk. A segment longer than `max_chunk_seconds` is split greedily: walk its
words, and close a chunk at the midpoint of the gap between word `k` and `k+1` (DTW times) when
adding word `k+1` would pass the limit; a single word longer than the limit is its own chunk
(clipped to 20 s). The first chunk starts at the segment's `start_s`, the last ends at its
`end_s`. Each chunk is aligned independently, so a misalignment is confined to its chunk.

### 2.4 Failure handling

Every failure is per chunk and leaves the chunk's DTW words untouched, counted in the job's
log line (`align_chunks`, `align_fallback_chunks`): no tokens, too few frames, a clip shorter
than one frame (padded to the 400-sample minimum first, as WhisperX does), an encoder error
other than a device fault. A **device fault** fails the job (as the gender model's
`DeviceFault` does) so a broken card is not hidden. After alignment, `validate_words` runs on the
result; a violation is a bug and fails the job loudly.

## 3. Crate survey (crates.io, 2026-12-06)

| Crate | Version | Licence | What it is | Why not |
|---|---|---|---|---|
| `wav2vec2-rs` | 0.1.0 | MPL-2.0 | wav2vec2 + CTC alignment on candle/wgpu/ort/cudarc | brings its own model runtime (candle, wgpu, ort), MPL; we already run wav2vec2 on our kernels |
| `forced-alignment` | 0.5.2 | MIT/Apache-2.0 | word alignment on candle + hf-hub | candle + hf-hub runtime, downloads models itself, 54 downloads, a month old |
| `rlx-wav2vec2-asr` | 0.2.11 | GPL-3.0-only | WhisperX-style alignment for the RLX framework | GPL-3.0 is incompatible with the engine's Apache-2.0 crates |
| `sicada-decode` | 0.1.1 | Apache-2.0 | WFST decoding incl. CTC forced alignment | a WFST framework for a 2L+1 lattice; 27 downloads |
| `asry` | 0.3.1 | MIT/Apache-2.0 | a cut/batch/whisper/align state machine | ort + whispercpp runtime |

None is a standalone, maintained CTC Viterbi; each bundles a second model runtime or has an
incompatible licence. The recursion is ~80 lines; `ot-engine-align` implements it, documents the
port (`forced_align` CPU kernel) and proves parity with `torchaudio.functional.forced_align`
2.11.0 on committed fixtures (§9).

## 4. Models

### 4.1 First set: English

| Key | Value |
|---|---|
| Set | `align-en` (`engine/models/manifest.toml`), dir `align-en` → `<models root>/align-en/<revision>/` |
| Repository | `facebook/wav2vec2-base-960h` |
| Revision | `22aad52d435eb6dbaf354bdad9b0da84ce7d6156` |
| Licence | Apache-2.0 (model card + repo metadata), ungated |
| Files (size, sha256) | `model.safetensors` 377607901 `8aa76ab2243c81747a1f832954586bc566090c83a0ac167df6f31f0fa917d74a` (Hub LFS oid); `config.json` 1596 `d3ec255c063d9f95057b553b19c20135b259875834a4fe9deb218a6be25b4cf3`; `preprocessor_config.json` 159 `b225d617c025463b9e157e06afea8b90dc7078fc70b013c533328423e0486b4a`; `vocab.json` 291 `19727f8944fe6459fc3f240ae2c198395b740f6a029bd23e06656266b83bcf64` |
| Architecture | `Wav2Vec2ForCTC`, group-norm feature encoder, post-LN, no conv bias, exact GELU: exactly what `ot-encoder` already runs; vocab 32 (blank `<pad>` = 0, word delimiter (id 4), the letters A to Z and the apostrophe) |

WhisperX's English default is torchaudio's `WAV2VEC2_ASR_BASE_960H`, a `.pth` torchaudio
converted from fairseq's `wav2vec_small_960h.pt`; `facebook/wav2vec2-base-960h` is the same
checkpoint published by its authors as safetensors, so it is downloaded as the upstream document
and nothing is converted on disk (owner rule: models pinned by sha256, downloaded as published).
The model is downloaded by the operator's deployment and never redistributed, like the gender set,
so its licence is recorded in the manifest, not `NOTICE`; the ported code's sources are in
`engine/crates/ot-engine-align/NOTICE`.

### 4.2 Follow-ups (not in this lane)

| WhisperX default | Architecture | Blocker |
|---|---|---|
| fr/de/es/it: torchaudio `VOXPOPULI_ASR_BASE_10K_*` | wav2vec2 base, group norm | published only as torchaudio `.pth`; needs an upstream safetensors source or a local conversion the owner approves |
| ja/zh/nl/pt/ar/ru/pl/... `jonatasgrosman/wav2vec2-large-xlsr-53-*` (HF) | XLSR-53 large: `feat_extract_norm = "layer"`, `do_stable_layer_norm = true`, `conv_bias = true` | `ot-encoder` refuses that variant: needs a pre-LN layer block and per-conv layer norm (host + device); licences vary per checkpoint |
| ja/zh (no spaces) | | the word split (`LANGUAGES_WITHOUT_SPACES`) |

The per-language setting and `[models.align.dirs]` are already shaped for them: a new language
is a manifest set plus a config line once the encoder runs its architecture.

## 5. ot-encoder: the CTC head

- `head.rs`: `Head::Ctc { vocab: Vec<String>, blank: u32 }` (tokens in id order, from
  `vocab.json`; `blank = pad_token_id`). `output_width = vocab.len()`; `validate`: non-empty,
  `blank < len`. Weights reuse the classifier names: `head.cls.weight [vocab, d]`,
  `head.cls.bias [vocab]` (`layout.rs` shapes; `manifest.rs` treats `Ctc` as an audio head).
- `backend.rs`: `Output::Frames { vocab: usize, logits: Vec<f32> }`, `[Σ frames][vocab]` raw
  logits, rows in batch order (`AudioDims::frames(clip.len())` frames each).
- `export/wav2vec2.rs`: accept `Wav2Vec2ForCTC` (read `vocab.json`, check `vocab_size`, take
  `lm_head.weight/bias`); `classifier_proj_size` becomes optional (absent for CTC). Everything
  else (group norm only, etc.) stays refused by name.
- `reference/wav2vec2.rs`: `Ctc` → `linear(hidden, d, W, b)` per frame, recorded as stage
  `c<i>.logits`. `families/wav2vec2.rs`: after the layers, one cuBLASLt product
  `[frames, d] × [vocab, d]ᵀ` into the `mid` scratch (FP16 out, vocab 32 keeps rows 16-byte
  aligned), downloaded and widened to `f32`; `scratch_lens` counts `frames · vocab`.
- `HeadWeights`/`heads/device.rs`: the text paths keep refusing audio heads.
- `ot-engine-diar`'s gender loader keeps requiring `MeanClassify` (unchanged).

## 6. ot-engine-align (new CPU crate) and the engine

- **Crate** `engine/crates/ot-engine-align` (Apache-2.0, depends on `ot-encoder` only; added to
  `tests/layering.rs`): `text.rs` (tokens per word, §2.2 step 1), `ctc.rs` (`forced_align`,
  `merge_tokens`), `chunk.rs` (§2.3), `aligner.rs` (`Aligner { backend: Box<dyn AudioBackend>,
  vocab, blank, delimiter, max_chunk_s }` with `align(pcm, &mut [SegmentWords]) ->
  AlignReport`), its own plain input types (text, start, end per word), no proto.
- **Server** `engine/crates/ot-engine-server/src/align.rs`: load per language from
  `[models.align]` (`max_chunk_seconds`, `[models.align.dirs] en = "<dir>"`) when the set is
  verified (`provision::serve_status`, as `diar/gender.rs`); device = the CUDA card when the ASR
  model runs on CUDA (ordinal 0), else the host reference. `/healthz`: `align_languages`.
  Feature `jobs.align` advertised when at least one language is served.
- **Pipeline**: `WorkStage` (`jobs/work.rs`) runs alignment after recognition when
  `opts.align_languages` contains `transcript.language` and that language is served, on the
  blocking pool (`spawn_blocking`, bounded per job), timed as stage `align`
  (`StageName::Align`). `Provenance.word_timing` (proto field 11): `whisper-dtw` or
  `ctc-align:facebook/wav2vec2-base-960h@22aad52`.
- **Proto** `AsrOptions.align_languages = 14` (`repeated string`), `Provenance.word_timing =
  11`; `StageTimings` documents `align`. Regenerate the Python stubs
  (`scripts/build/gen-engine-proto.sh`) and the HTTP descriptor if the drift hook asks.
- **Config** `engine/config/defaults.toml`: `[models.align] max_chunk_seconds = 10.0`, an
  empty `[models.align.dirs]`; validation 1 ≤ `max_chunk_seconds` ≤ 20.

## 7. Backend and UI

- `backend/app/core/constants.py`: `FORCED_ALIGNMENT_LANGUAGES_KEY =
  "engine.forced_alignment_languages"`, `FORCED_ALIGNMENT_SUPPORTED_LANGUAGES = ("en",)` (the
  languages with a pinned set; the UI offers only these).
- `engine_settings.py`: field `forced_alignment_languages` (list in the response, list or CSV in
  the update, normalised to sorted lower-case CSV, unknown codes → 422), env fallback
  `ENGINE_FORCED_ALIGNMENT_LANGUAGES` (none: default empty), description; the response also
  carries `forced_alignment_supported_languages`.
- `transcription/engine/config.py`: `forced_alignment_languages: tuple[str, ...] = ()` read in
  `from_db_with_env_fallback`, carried by `to_snapshot`/`from_snapshot`.
- `engine_client/request_builder.py`: `asr.align_languages = snapshot["forced_alignment_languages"]`;
  `contract.py` `FIELD_FEATURES`: `AsrOptions.align_languages → "jobs.align"`. An engine that
  does not advertise `jobs.align` gets no field (the job keeps Whisper's times instead of failing).
- Frontend `EngineSettings.svelte`: a "Word timing" block with one checkbox per supported
  language, the hint that Whisper's own timing stays when unchecked; i18n keys in all 12 locales;
  light/dark parity; regenerate `openapi.d.ts`.

## 8. Measurement

### 8.1 Protocol

Baseline-3 (`docs/results/benchmark-corpus/parity_baseline3.json`: `karpathy_full`, AMI `ES2004a`,
`IS1009a`; references `<main checkout>/benchmark/parity_refs`, word times), each file solo, run
by `scripts/bench/wn_oracle/run-baseline3-engine.sh` on GPU 1 (`CUDA_DEVICE_ORDER=PCI_BUS_ID`), same
engine binary, two legs: `off` (no `align_languages`) and `on` (`--align-languages en`, a new
driver flag that sets the request field). Scores: `scripts/bench/parity/asr_metrics.py` per file:
`word_start_median_abs_s`, `word_start_p90_abs_s`, `pct_start_within_{20,50,100,200}ms`, WER
(must be identical: alignment never changes text). Cost: the `align` stage seconds and its share
of the job wall, peak VRAM (`nvidia-smi` sampling as the runner does).

### 8.2 Also reported

The bias-corrected start metrics (the scorer's `*_bias_corrected`), because a constant offset
between reference conventions and the aligner is a different finding from scatter; and
`align_fallback_chunks` per file.

### 8.3 Decision rule (what "clear win at small cost" means)

ON by default for English only if, on **both AMI files** (AMI's word times are the
reference this question is about; Karpathy reported beside them): median |Δstart| falls by at
least 20 % **and** `pct_start_within_100ms` rises by at least 5 points, Karpathy does not
regress by more than 1 point, and the `align` stage costs at most 5 % of the solo job wall.
Otherwise the flag ships OFF and the report says by how much it missed.

## 9. Tests (red first)

- `ot-engine-align`: unit tests for tokens (case, punctuation, wildcard, empty word, `|`),
  chunking (limits, midpoint splits, single long word), `forced_align` on hand-built lattices
  (repeats need a blank, infeasible input, tie rules), spans → words → seconds; a parity test
  against `torchaudio.functional.forced_align` 2.11.0 on seeded emissions committed as JSON by
  `scripts/bench/align_oracle/ctc_refs.py` (uv script, CPU, pinned torch/torchaudio).
- `ot-encoder`: a seeded tiny `Wav2Vec2ForCTC` fixture (`scripts/bench/encoder_oracle/wav2vec2_refs.py
  tiny-ctc`), host reference logits vs `transformers` 5.10.4 (same bounds as the classifier);
  the export accepts the CTC config and refuses the others; `device_wav2vec2` GPU test runs the
  CTC head against the host reference on GPU 1 (FP16 bounds of the classifier test).
- A real-model check (ignored by default, out of git): base-960h on the three baseline-3 clips,
  host and device logits vs `transformers`.
- Server: alignment skipped for an unlisted language, a served language refines words, the
  provenance names it, a fallback chunk keeps DTW times, validation holds (host reference on the
  tiny CTC fixture, no GPU).
- Backend: settings resolve/update/normalise/422, snapshot round trip, request builder sets the
  field and `required_features` gets `jobs.align`, contract table covers the new field; frontend
  vitest for the block.

## 10. Sequencing and commits (one concern each)

1. `docs(design)`: this plan.
2. `feat(encoder)`: the CTC head (export, host, device) + tiny fixture + oracle mode.
3. `feat(engine)`: `ot-engine-align` (text, ctc, chunk, aligner) + torchaudio fixtures.
4. `feat(engine)`: model set `align-en` in the manifest.
5. `feat(proto)`: `align_languages`, `word_timing`, generated stubs.
6. `feat(engine)`: server wiring (config, load, stage, provenance, feature, health).
7. `feat(backend)`: setting, snapshot, request field, contract.
8. `feat(frontend)`: Engine panel block + 12 locales + openapi.
9. `feat(scripts)`: `--align-languages` in the baseline-3 driver.
10. `docs(benchmark)`: results and the recommendation; the default follows §8.3.

## 11. Pending wave runs (not run in the lane)

Full backend unit suite, `scripts/test/run-integration-tests.sh`, e2e, `--all-files` pre-commit and
pre-push, the engine workspace test sweep, the engine image build with the new crate.
