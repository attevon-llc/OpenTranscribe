# v0.8.0 live transcription and live speaker ID: prior-art review and execution plan

- **Date:** 2026-12-06. **Base:** `integration/v080-w9` at `7360de86a`.
- **What this is.** A review of `v080_opt_wave4_plan.md` (**W4**) against proven open-source
  designs, the corrections that follow, and the order to build in. It does not replace W4: W4's
  contracts (§3), privacy rules (§0.8) and rulings (D3, D15, D17) stand unless a row here says
  "CHANGE". Where the two disagree, this file wins for lanes L4-B1 to L4-H.
- **Owner's instruction (2026-12-06).** Live transcription and speaker ID must work fully and
  correctly on industry-standard designs and existing repositories. Nothing is hand-rolled that
  others have built and proven. The only new thing is our pure-Rust engine.
- **Other inputs:** `v080_live_and_media_ux_plan.md` §3 (**UX**), `v080_optimization_plan.md`
  §6 and §9 (**MP**), `.claude/work/lane-rules-v080.md` (lane rules, SHARING MODE).

## 0. Summary

**The W4 design is sound.** Its transport, wire protocol, slot model, privacy rules and the
choice of algorithms all match what the reference systems do. The corrections are about
faithfulness and order, not direction:

1. **Three pieces of W4 are our own inventions with no reference behind them.** They move out of
   the first build and return only if a measurement asks for them: mid-session consolidation and
   relabel (L4-C), the AIMD control loop (L4-D), and the device-resident voiceprint index (L4-G).
2. **Two ports in W4 differ from their reference in ways W4 does not state.** LocalAgreement-2
   (window, trimming, prompt length, word comparison) and the diart clustering step (the
   fallback for a short unseen speaker, the meaning of `rho_update`, the output aggregation).
   Both are corrected in §2 and pinned by golden fixtures in §3.
3. **Every port gets a parity test against the reference's own output** (§3). W4 has none.
   W4 tells L4-B2 to "port the commit rule S6b measured", but no S6, S6b or S10 result exists in
   the tree (`docs/benchmark-results/v080/go-no-go.md` and `spikes/` are absent). The reference
   is the published code, not the spike.
4. **Endpointing becomes one shared module** built from two references: Silero's `VADIterator`
   for speech start and end, and sherpa-onnx's three endpoint rules. W4 has two separate ad-hoc
   silence timers and a force-commit rule; the spike's energy gate must not be ported.
5. **The first engine is Parakeet re-decode,** not the NVIDIA streaming model: it runs on the
   batch weights that are already loaded (no extra VRAM), needs no licence acceptance, and no
   operator-side weight export. The streaming model follows in phase 3.
6. **A defect to fix in L4-B1's brief:** scriptrs' `Stream::transcript()` decodes every token
   from the stream's start on each call, so a two-hour session costs more every tick.

**Minimum set that makes live work end to end** (one engine, live speaker numbers, generic
labels): **L4-A, L4-F** (both in flight), **L4-P** (golden fixtures), **L4-V** (VAD iterator and
endpoint rules), **L4-B2a** (LocalAgreement-2 and Parakeet re-decode), **L4-C1** (diart port),
**L4-H1** (internal servicer and heartbeat), **L4-E1** (archive, session end, batch hand-off).
Then identity: **L4-H2, L4-G1**. Then the rest (§4).

## 1. Sources

"Fetched" means the page or file was read in this pass. Commits are the default-branch heads on
2026-12-06 and are the pins for §3.

| # | Source | Pin / version | Licence | Status |
|---|---|---|---|---|
| S1 | `ufal/whisper_streaming`, `whisper_online.py` (`HypothesisBuffer`, `OnlineASRProcessor`, `VACOnlineASRProcessor`); Macháček, Dabre, Bojar, arXiv:2307.14743 | `6da90b44b7e5` | MIT | fetched |
| S2 | `ufal/SimulStreaming` README (AlignAtt; successor of S1); Papi, Turchi, Negri, "AlignAtt", Interspeech 2023, arXiv:2305.11408 | `077ea37d5ab4` | MIT | README and abstract fetched; policy source not read |
| S3 | `collabora/WhisperLive` README | `209fc2491141` | MIT | fetched |
| S4 | `QuentinFuxa/WhisperLiveKit` README, `docs/API.md`, `whisperlivekit/diarization/sortformer_backend.py` | `4ee98621ca62` | Apache-2.0 | fetched |
| S5 | `k2-fsa/sherpa-onnx`: `sherpa-onnx/csrc/endpoint.h`, `endpoint.cc`, `rust-api-examples/`; crate `sherpa-onnx` 2.0.3 | `f9313978dfe3` | Apache-2.0 | fetched |
| S6 | `thewh1teagle/sherpa-rs` 0.6.8 (docs.rs) | `857bedd35ec5` | — | fetched; superseded by S5's official crate |
| S7 | `juanmc2005/diart`: `blocks/clustering.py`, `mapping.py`, `blocks/diarization.py`, `blocks/embedding.py`, `blocks/aggregation.py`, `functional.py`; Coria, Bredin, Ghannay, Rosset, ASRU 2021, arXiv:2109.06483 | `392d53a1b0cd` | MIT | fetched |
| S8 | `nvidia/diar_streaming_sortformer_4spk-v2` model card; Medennikov et al., Interspeech 2025, arXiv:2507.18446; NeMo `nemo/collections/asr/modules/sortformer_modules.py` | NeMo `a12deb916b25` | CC-BY-4.0 (model) | fetched |
| S9 | `nvidia/nemotron-speech-streaming-en-0.6b` and `nvidia/parakeet_realtime_eou_120m-v1` model cards | — | NVIDIA Open Model License | fetched |
| S10 | scriptrs README "Streaming (CUDA)" and `src/streaming.rs` (local clone `/mnt/nvm/repos/scriptrs`, tag v0.5.1 + our patch) | `859cea0ec49e` | — | read |
| S11 | speakrs 0.8.1 README (local clone) | v0.8.1 | — | read; it has no streaming API |
| S12 | `snakers4/silero-vad`, `src/silero_vad/utils_vad.py` (`VADIterator`) | `446da2ad95fc` | MIT | fetched |
| S13 | NVIDIA Riva ASR overview (streaming, end of utterance, streaming Sortformer) | docs, 2026-12 | — | fetched |
| S14 | Deepgram: endpointing and interim results, `utterance_end_ms`, KeepAlive | docs, 2026-12 | — | fetched |
| S15 | AssemblyAI Universal-Streaming v3: message types, turn detection | docs, 2026-12 | — | fetched |
| S16 | OpenAI Realtime VAD guide (`server_vad`, `semantic_vad`) | docs, 2026-12 | — | fetched |
| S17 | LiveKit: "About LiveKit" (WebRTC against WebSocket), Agents turn detection | `livekit/agents` `044d577640de` | Apache-2.0 | fetched |
| S18 | MDN `AudioWorkletProcessor.process()` | 2026-12 | — | fetched |
| S19 | docs.rs: `rubato` 5.1.0, `voice_activity_detector` 0.2.1, `pathfinding` 4.17.0 (`kuhn_munkres_min`) | — | rubato MIT/Apache-2.0 | fetched |
| S20 | `wenet-e2e/wespeaker` (the embedding family speakrs runs) | `9fecd6cb4f47` | Apache-2.0 | pin only; not read |

**Not verified in this pass; the owning lane reads them before it relies on them:** the NeMo
cache-aware streaming and buffered RNNT inference documentation (the docs URL returned 404),
Google Speech-to-Text v2 `StreamingRecognize` field details (the page was cut off), the Riva
proto fields, `webrtc-vad`, pyannote's own streaming notes, and the `tokio-tungstenite` and
`lsap` crates. No decision below depends on them.

## 2. Component review

Each component: the proven design, what W4 already matches, what must CHANGE, and what we do not
hand-roll.

### 2.1 Transport and wire protocol (L4-A, in flight)

**Proven design.** Every speech-to-text streaming API read here sends audio as binary WebSocket
frames and receives JSON events:

- Deepgram: binary audio; text control frames; `is_final` marks a result that will not change,
  `speech_final` marks an endpoint; a text `KeepAlive` every 3–5 s, and the socket is closed
  after 10 s with neither audio nor keep-alive [S14].
- AssemblyAI v3: `Begin`, `Turn`, `Termination` events; binary audio; `Terminate` from the
  client, and the client keeps the socket open to receive the last final [S15].
- WhisperLiveKit: binary PCM s16le 16 kHz mono from an AudioWorklet; an empty frame ends the
  audio; `ready_to_stop` then close 1000; a `diff` mode with `seq` and a line count the client
  checks, reconnecting when they disagree; 403 on upgrade when the server is full [S4].
- WhisperLive: 16 kHz mono PCM over WebSocket; `--max_clients 4`, `--max_connection_time 600` [S3].
- LiveKit's case for WebRTC is media delivery over unreliable networks ("efficient codecs and
  automatically adapting to unreliable network conditions") [S17]. That is a two-way call on a
  lossy link, not one-way capture to a same-origin server.

**W4 already matches.** WebSocket (D7), PCM16 16 kHz frames, immutable `final` with `eou`
(= Deepgram `is_final` + `speech_final`), replaceable `partial`, `stop` → last finals → `ended`
→ close 1000, `busy` + 1013 when full, bounded queues, token before upgrade.

**CHANGE (small, for L4-A and L4-F; no new event types).**

- T-1. State the client resync rule in §3.4 and test it in L4-F: a `final` whose `idx` is not
  the client's current word count for that `utt`, or a gap in `seq`, means the client is out of
  sync. It stops rendering live text, shows the recover notice, and keeps recording
  (WhisperLiveKit's `n_lines` rule [S4]).
- T-2. Name the idle rule after Deepgram's: the engine ends a session `idle` after
  `live.max_session_idle_ms` with no audio frame. The browser sends audio frames continuously
  (silence included) so no keep-alive message is needed; say so in §3.4.
- T-3. `ready.commit_policy` gains no value now. `align_att` is reserved for L4-B3 (§2.4).

**Do not hand-roll.** The socket is `axum`'s `ws` feature (already in L4-A). No WebRTC stack.
No custom keep-alive: WebSocket Ping/Pong as W4 has it.

### 2.2 VAD and endpointing (new lane L4-V; used by L4-B1 and L4-B2)

**Proven design.**

- **Speech start and end: Silero's `VADIterator`** [S12]. Start when probability ≥ `threshold`
  (0.5); end when it stays below `neg_threshold` = `max(threshold − 0.15, 0.01)` for
  `min_silence_duration_ms`; `speech_pad_ms` = 30; 512-sample windows at 16 kHz. Every reference
  that names its VAD names Silero: whisper_streaming's voice activity controller [S1],
  WhisperLive [S3], LiveKit [S17], and Riva, which recommends Silero for VAD-based end of utterance [S13].
- **Voice activity controller** [S1, `VACOnlineASRProcessor`]: audio reaches the recogniser only
  while voice is active; outside voice only the last 1 s is kept as pre-roll; an end event sets
  "currently final" and flushes.
- **Endpoint rules: sherpa-onnx `endpoint.h` / `endpoint.cc`** [S5] (Kaldi's rule set):
  rule 1, 2.4 s of trailing silence even if nothing was decoded; rule 2, 1.2 s of trailing
  silence after something was decoded; rule 3, the utterance reached 20 s. Any rule fires.
- **Silence lengths in use elsewhere:** Riva 240 ms early and 500 ms final [S13]; OpenAI
  `server_vad` example 500 ms [S16]; Deepgram default 10 ms, 300–500 ms advised for people who
  pause [S14]; AssemblyAI 128–1280 ms by mode [S15].

**W4 already matches.** The engine's Silero port (`ot-engine-vad`, ruled RF-V) gives one
probability per 512 samples, and `regions.rs` already has Silero's threshold arithmetic for
files. W4's 320 ms (streaming) and 600 ms (re-decode) lie inside the range above.

**CHANGE.**

- V-1. New module `endpoint/` owned by **L4-V**, shared by every engine. It lives in `ot-engine-vad/src/endpoint/` (built), not in `ot-engine-live`: it is pure logic over the probability stream the VAD crate already owns, it needs nothing of the session plumbing, and `ot-engine-live` depends on `ot-engine-vad` either way.
  `vad_iter.rs` is a faithful port of `VADIterator` over our probability stream. `rules.rs` is a
  faithful port of sherpa's three rules, with trailing silence taken from the VAD iterator.
  W4's `asr/endpoint.rs` (L4-B2) and the inline VAD timer in `asr/streaming.rs` (L4-B1) are
  **removed from those briefs**; both engines take an `Endpointer` from this module.
- V-2. Config replaces the two scalars: `[live.endpoint] min_silence_ms`,
  `rule1_silence_s = 2.4`, `rule2_silence_s` (0.32 streaming, 0.6 re-decode; per engine),
  `rule3_max_utterance_s = 20`, `preroll_s = 1.0`.
- V-3. Rule 3 replaces W4 §8.3's "over the cap, force-commit the previous hypothesis up to
  `now − cap / 2`". No reference force-commits unagreed words in the middle of a window.
- V-4. The spike's energy gate (`tools/engine-spikes/.../endpoint.rs`) is a stand-in and is not
  ported.

**Do not hand-roll.** The VAD model (we have it). The endpoint predicate (port S5, §3 P3). Not
adopted: `voice_activity_detector` 0.2.1 [S19] and the `sherpa-onnx` crate [S5], because both
bring ONNX Runtime into an engine that deliberately has none; `webrtc-vad`, because no reference
system here uses it. Model-based end of utterance (`parakeet_realtime_eou_120m-v1`, an `<EOU>`
token at p50 160 ms, English only, no punctuation [S9]) is noted for later; it is a new model.

### 2.3 Streaming ASR: the NVIDIA streaming model (L4-B1, phase 3)

**Proven design.** Cache-aware FastConformer-RNNT: the encoder keeps cached state per stream
and never recomputes overlapping audio; latency is fixed by the trained lookahead (80, 160, 560,
1120 ms chunks; average WER 8.43, 7.67, 7.07, 6.93 %) [S9]. **scriptrs already implements it**
(`StreamingModel`, `Stream::push`, `process(&mut [&mut Stream])`, one chunk per stream per
batch, about 15 MB of device state per stream, and at FP32 "NeMo's streaming tokens exactly")
[S10]. sherpa-onnx has no true streaming Parakeet: its Parakeet examples are "simulated
streaming" (VAD segments into an offline recogniser) [S5].

**W4 already matches.** One batched `process` per tick over ready slots (Triton Direct),
catch-up rounds for lagging slots, the licence gate, immediate finals for complete words (a
greedy transducer does not revise emitted tokens).

**CHANGE.**

- B1-1. **`Stream::transcript()` cost.** Its documentation says "Each call decodes every token
  from the stream's start, so its cost grows with the stream's length" [S10,
  `src/streaming.rs`]. Step 0 of the lane measures it at 10, 60 and 120 minutes of stream.
  The fix has two parts: (a) at a **rule-2 silence endpoint** the lane finishes the `Stream` and
  opens a new one inside the same `SlotLease` (the pattern of sherpa-onnx's streaming examples,
  which reset the stream at an endpoint; not re-read in this pass, so the lane confirms it);
  (b) an upstream proposal for an incremental token read, recorded in
  `docs/design/v080_upstream_proposals.md` and carried through `engine/upstream/pins.toml` if
  (a) alone does not hold the budget. A rule-3 endpoint closes the utterance in the protocol but
  does **not** restart the stream (restarting in mid-speech drops the encoder's left context).
- B1-2. Endpointing comes from L4-V (V-1).
- B1-3. Parity (§3 P6): the live path's token sequence for a file equals scriptrs' own
  `examples/stream_bench.rs` output for the same file, lookahead and precision. Our ticker and
  catch-up must add no drift. Written in the lane, run in the wave.
- B1-4. Default chunk stays 160 ms (`lookahead = 1`). 560 ms is offered as the "accuracy"
  setting through the existing `start.lookahead_ms`; nothing else is tunable.

**Do not hand-roll.** The model runtime, chunking and caches (scriptrs). Token to word assembly
(L2-A's). No second streaming runtime (sherpa-onnx stays MP's CPU-tier evaluation).

### 2.4 Re-decode engines and partial-versus-final stabilisation (L4-B2a Parakeet, L4-B2b Whisper)

**Proven design.** LocalAgreement-2 from whisper_streaming [S1]. WhisperLiveKit uses the same
policy for non-Whisper offline models (its `canary` and `funasr` backends are
"LocalAgreement-only") [S4], which is the precedent for running it on Parakeet. The reference
behaviour, from `whisper_online.py` at the pin:

| Step | Reference behaviour |
|---|---|
| Window | The whole audio buffer since the last trim is re-decoded on every update. |
| Skip committed | Keep words with `start > last_committed_time − 0.1`. If the first kept word starts within 1 s of `last_committed_time`, drop a leading n-gram (n = 1..5, smallest first) equal to the committed tail. |
| Agreement | `flush()` commits the longest common prefix of the new and the previous hypothesis, comparing **word text exactly**; the committed tuple comes from the new hypothesis. The first hypothesis commits nothing. |
| Trimming | Default `("segment", 15)`: when the buffer exceeds 15 s, cut at the end of the second-to-last decoder segment, only if that end lies inside committed text. `sentence` mode cuts at the second-to-last committed sentence. Uncommitted words are never force-committed. |
| Prompt | Committed text that precedes the buffer, newest first, up to **200 characters**. (The paper says 200 words; the code counts characters.) |
| Update rate | `--min-chunk-size` 1.0 s. |
| Endpoint | With the voice activity controller: on a VAD end, `finish()` returns the uncommitted tail as final. |

Its authors now call it outdated: "In 2025, WhisperStreaming is becaming outdated, replaced by
SimulStreaming" [S1 README], which uses the AlignAtt policy (stop decoding when the decoder's
cross-attention reaches the last `frame_threshold` frames of audio), claims about five times
the speed, recommends large-v3 and needs a ≥ 10 GB card [S2]. WhisperLiveKit's default policy is
now `simulstreaming` with `--frame-threshold 25` [S4].

**W4 already matches.** LocalAgreement-2; the 1 s / 5-gram seam rule; append-only committed
words as a type invariant; 1 s Whisper hop; `flush` at an endpoint; at most one window per
session per batch (Triton Oldest); drop late partial hops, never finals.
`tools/engine-spikes/crates/spike-asr-common/src/local_agreement.rs` is already a port of
`HypothesisBuffer` with the reference's constants (5 words, 0.1 s, 1.0 s) and is the starting
point, but it has no parity fixture.

**CHANGE to W4 §8.**

- B2-1. **Decision: v0.8.0 ships LocalAgreement-2 for both re-decode engines.** It treats the
  recogniser as a black box, so one implementation serves Parakeet and Whisper. AlignAtt needs a
  per-step attention hook inside `ot-whisper`'s device decode loop; it becomes **L4-B3**, after
  G4, if the owner wants lower Whisper latency (Q5).
- B2-2. **Window = the reference's.** Replace W4's `max(utterance_start, committed_boundary −
  context_s)` with "the buffer since the last trim". `context_s` is deleted from `[live.redecode]`.
  A shorter window is an optimisation that may return only with a wave measurement showing equal
  committed words.
- B2-3. **Trimming = the reference's `segment` mode,** `buffer_trimming_s = 15`. For Whisper the
  segments are `ot-whisper`'s; for Parakeet they are scriptrs' `TranscriptionResult.chunks`
  (step 0 confirms the field carries usable ends; if not, the `sentence` mode on committed
  sentence-final punctuation). `window_max_s` is deleted; rule 3 (§2.2) is the only backstop.
- B2-4. **Prompt = 200 characters** (`prompt_chars = 200`), not `prompt_words = 200`: it is what
  the reference runs, and 200 words would overrun Whisper's prompt budget (half of its text
  context).
- B2-5. **Word comparison is exact by default.** W4's case-folded, punctuation-stripped
  comparison becomes an option `agreement.compare = "exact" | "folded"`, default `exact`, and may
  become the default only with a T5/T6 measurement.
- B2-6. `min_word_age_ms` is deleted (it came from the cleanroom design, not from a reference).
- B2-7. Pre-roll and gating follow the voice activity controller (§2.2): no decode while the VAD
  says silence; a new utterance's window starts `preroll_s` before the VAD start.
- B2-8. The lane is split: **L4-B2a** = `agreement.rs`, `oldest.rs`, `redecode.rs`,
  `ParakeetDecoder`, `resolve_auto` (minimum set). **L4-B2b** = `WhisperDecoder`, prompt, LID.
- B2-9. "This lane ports the commit rule S6b measured" is replaced by "this lane ports S1 at its
  pin and proves it with the goldens of §3 P1". M4 rows T5–T7 measure it; they do not define it.

**Do not hand-roll.** The commit policy, trimming and prompt (port S1, parity-tested). No new
stabilisation heuristics. NeMo's own buffered RNNT inference is the alternative for Parakeet;
its documentation was not reachable in this pass, and LocalAgreement-2 already has the
WhisperLiveKit precedent, so it is not pursued.

### 2.5 Online diarization (L4-C1 minimum; L4-C2 deferred)

**Proven design.** diart [S7]: every `step` (0.5 s), segment a rolling window, extract one
overlap-aware embedding per local speaker, map local speakers to global centroids by constrained
incremental clustering, aggregate the permuted windows, binarise. At the pin:

| Part | Reference behaviour |
|---|---|
| Defaults | `duration` 5 s, `step` 0.5, `latency` = `step` (range `step`..`duration`), `tau_active` 0.6, `rho_update` 0.3, `delta_new` 1.0, `gamma` 3, `beta` 10, `max_speakers` 20 (diart's cap; ours is off by default, see C-2). Tuned sets in the README, e.g. AMI 0.507 / 0.006 / 1.057. |
| Active, long | A local speaker is **active** if its max activation in the window ≥ `tau_active`, **long** if its **mean activation over the whole window** ≥ `rho_update`. |
| First window | Every active speaker becomes a centre. |
| Assignment | Cosine distance local × centre; inactive rows and columns masked; pairs with distance ≥ `delta_new` masked; `scipy.optimize.linear_sum_assignment` on the matrix with a 1e10 sentinel. |
| Unmatched active speaker | If long and a centre is free: a new centre. **Otherwise it is assigned to the nearest active centre not already taken, without a threshold check.** |
| Update | Only matched, long speakers: `centers[g] += embeddings[l]` (a running sum). |
| Embedding weights | `weights = seg^gamma * softmax(beta * seg)^gamma`, passed to the embedding model's pooling; embeddings L2-normalised. |
| Output | `DelayedAggregation(step, latency, "hamming")` over `round(latency / step)` windows for the region `[end − latency, end − latency + step]`, then `Binarize(tau_active)`. |

The alternative is Streaming Sortformer v2 [S8]: end to end, an arrival-order speaker cache,
1.04 s latency; **at most 4 speakers** (DIHARD III DER 13.2 % with ≤ 4 speakers, 42.6 % with
≥ 5), mainly English-trained. WhisperLiveKit now defaults to it and marks its diart backend
deprecated [S4]; Riva offers it in beta [S13]. Its card announces a successor for 8 speakers.

**Decision: diart's method on speakrs' models now.** Reasons: no speaker cap; it runs on
weights we already load; and its centroids live in the same WeSpeaker space as stored
voiceprints, which live identification needs anyway (Sortformer yields no such embedding, so the
embedding leg would have to run beside it). Sortformer is a new model class to port; it is an
evaluation after G4 (Q4).

**W4 already matches.** Rolling window, 0.5 s tick, cannot-link by assignment, running-sum
centroid update, first-appearance numbers, one batched segmentation and one batched embedding
call per tick, an assignment crate instead of a hand-written Hungarian.

**CHANGE to W4 §9.**

- C-1. **Split.** **L4-C1** = `online.rs`, `cluster.rs`, `aggregate.rs` (new), `labels.rs`.
  **L4-C2** = `consolidate.rs` and `speaker_relabel`, **deferred**. Minute-by-minute batch
  re-clustering with a two-flip relabel rule is our invention; no reference system relabels in
  mid-session. The batch pass at session end already replaces the live labels. C2 is built only
  if T8/T9 show C1 misses the DER or stability gate. The `speaker_relabel` event stays in the
  protocol, unused.
- C-2. **`cluster.rs` follows the table above exactly.** In particular: (a) add the unmatched
  fallback (W4 says nothing about a short, far speaker: it must go to the nearest free centre and
  not update it); (b) `rho_update` keeps diart's meaning, mean activation over the window. W4's
  "≥ 1.0 s of speech" for a new speaker is expressed as `rho_update = 1.0 / window_s` and tuned,
  not as a second rule; (c) **no speaker cap by default** (owner rule: diarization finds any number of speakers): `ot-diart`'s `max_speakers` is `Option<usize>`, `None` grows the centre table on demand, and `[live.diar] max_speakers` is an optional key whose absence means unbounded (`Some(20)` reproduces diart); (d) the first window creates a
  centre for every active speaker.
- C-3. **`aggregate.rs` is a port of `DelayedAggregation` (Hamming) and `Binarize`.** W4's
  "frame decisions aggregated over overlapping windows with a 1.0 s look-back" becomes
  `latency_s = 1.0` (two windows at a 0.5 s step). `turn` events come from the binarised output.
- C-4. **One declared deviation, D-C1:** embeddings come from speakrs' masked embedding path
  (the one batch and enrolment use), not from diart's soft overlap-penalty weights, so live
  centroids and voiceprints share one space. The parity fixtures therefore start **after** the
  embedding step: given segmentation and embeddings, our assignments equal diart's.
- C-5. Assignment crate: `pathfinding` 4.17.0 `kuhn_munkres_min` [S19] on costs scaled to
  integers, with diart's sentinel for masked pairs. The solver needs rows ≤ columns: the
  cost matrix always has at least as many columns as local speakers (`count + locals` with
  no cap; `cap >= locals` is enforced when a cap is set).
- C-6. Starting thresholds are diart's AMI row (0.507 / 0.006 / 1.057), re-tuned on AMI dev
  because both the window (10 s, not 5 s) and the embedding model differ. `delta_new` is the one
  to watch.

**Do not hand-roll.** Clustering, aggregation, binarisation (port S7, parity-tested). The
assignment solver (crate). The models (speakrs). No new consolidation scheme in the first build.

**As built (L4-C1B, 2026-12-07).** `ot-engine-live/src/diar/` runs the loop; the server feeds it
from the speakrs runner (`ot-engine-server/src/live_diar.rs`), behind the live crate's
`LiveDiarModels` trait, so the live crate still names no GPU crate.

- Window = the segmentation model's own (10 s, `SegmentationModel::window_samples`), not a key.
  diart only answers once it holds a full window; here the stream is the session's audio after
  `window - step` seconds of silence, so the first window ends 0.5 s into the session and the
  loop is otherwise diart's (window `k` starts at `k * step` in diarizer time).
- Audio the ring no longer holds is read as silence, so windows always tile the stream. A session
  that falls behind runs up to `max_windows_per_tick` windows per tick, in order.
- One runner unit per call per tick: speakrs 0.8.1 has no public multi-recording window batch,
  so inside the unit each window is one `SegmentationModel::run`; the masked embeddings are one
  `EmbeddingModel::embed_batch`. The 7-class powerset is decoded by a stated table
  (`PowersetMapping` is exported only under speakrs' private `_metrics` feature).
- Embeddings are L2-normalised before clustering (diart's embedding block does the same).
- Keys in `[live.diar]`: `tick_ms`, `step_ms`, `latency_ms`, the three thresholds (C-6 values),
  `max_speakers` (0 = no cap), `max_windows_per_tick`, `call_deadline_ms`.
- Still to measure (wave): T8/T9 DER and label latency on real audio, the threshold sweep on AMI
  dev, and the tick time with real models on GPU 1.

### 2.6 Live speaker ID against the voiceprint index (L4-H2, L4-G1; L4-G2 deferred)

**Proven design.** Open-set speaker identification is cosine scoring of an L2-normalised
embedding against enrolled centroids, with a threshold. sherpa-onnx ships it as a host-side
`SpeakerEmbeddingManager` (register, search, verify, remove) with a brute-force search [S5,
rust examples 39–41; S6 `embedding_manager`, `speaker_id`]. speakrs' embedding model is
WeSpeaker ResNet34 [S11, S20], the space our `speakers_v5` profiles are in.

**W4 already matches.** One matrix product and a top-2, bands plus a margin, hold ticks and
hysteresis, tombstone-first deletion, scope decided only by Python, raw cosine in the engine,
no vectors on pub/sub. Keep all of it. Do not add a second embedding family (ECAPA): it would
split the voiceprint space.

**CHANGE to W4 §10 and §11.**

- G-1. **Split.** **L4-G1** = `index.rs` on the **host** `TopK` (L1-G's reference, which W4
  already requires as the parity oracle), `store.rs`, `sync.rs`, `matcher.rs`. This is the whole
  identity feature with no device code. **L4-G2** = the device matrix (cudakit GEMM, fp16,
  `LeaseKind::Index`), built only if T10 on the host misses p95 ≤ 1 ms at the profile count the
  owner names (Q7). `cpu_below_profiles` therefore defaults to "always host" until T10, the
  opposite of W4's 0.
- G-2. The query is the session centroid (diart's running sum) **L2-normalised**; state it in
  `matcher.rs` and test it.
- G-3. Parity (§3 P7): for a fixed profile set and query, the live top-1 and its raw cosine equal
  the batch matcher's.
- H-1. **Split.** **L4-H1** = the `internal-rpc` service, its auth interceptor, `Heartbeat`
  (minimum set; L4-E1's handlers attach to it). **L4-H2** = `GetProfileCentroids`,
  `ValidateIndexVersion`, the `voiceprint_changes` publishers, `LiveBands`.
- H-2. Until T11 measures HIGH-band precision ≥ 0.95 on live windows, `live.identity_display`
  defaults to `suggestion_only`. The bands were to come from spike S10, which has no result in
  the tree; a name shown on an uncalibrated band is the failure D17 exists to prevent. The
  setting is already restrict-only, so this stays inside the ruling (Q8).

**Do not hand-roll.** The scoring rule (cosine top-k, as S5). A device kernel before a
measurement asks for one.

### 2.7 Latency budget

| W4 target | Reference figure | Verdict |
|---|---|---|
| Streaming chunk p95 ≤ 150 ms at 32 streams | scriptrs FP16, 32 streams, 160 ms chunks: p99 7.0 ms per chunk on an RTX 5090 [S10] | Holds with margin on a 3080 Ti; T3 confirms. |
| First word p50 ≤ 400 ms (streaming) | 160 ms chunk + lookahead [S9] | Consistent. |
| End of utterance → final p50 ≤ 600 ms (streaming, 320 ms silence) | Riva 240 ms early / 500 ms final [S13]; the EOU model 160 ms p50 [S9] | Consistent. |
| Whisper finalization p50 ≤ 3.5 s | 3.3 s average, large-v2 on an A40, 1 s chunks [S1 paper] | Consistent; no margin. AlignAtt is the lever (L4-B3). |
| Parakeet re-decode finalization p50 ≤ 1.2 s | No published figure; two agreeing decodes at a 320 ms hop | Plausible; T5 decides. |
| Speaker label p50 ≤ 1.0 s / p95 ≤ 2.0 s | diart 0.5–5 s latency [S7]; Sortformer low-latency 1.04 s [S8] | **At risk.** A new speaker needs enough speech for an embedding and for the long test, then a 0.5 s tick. Expect p50 near 1.0–1.5 s. See Q9. |
| Online DER ≤ 35 % at 1 s (AMI) | diart reports about 27.5–34 % across its latency range (MP §6.4) | Reachable only with tuned thresholds (C-6). |
| Voiceprint lookup p95 ≤ 1 ms at 100k | Brute-force host search is the shipped design in sherpa-onnx [S5] | Host first; T10 decides (G-1). |

### 2.8 Backpressure and priority against batch on one 8–12 GB card (L4-D1; L4-D2 deferred)

**Proven design.** Capacity is a hard slot count and a refusal: WhisperLive `max_clients` [S3],
WhisperLiveKit 403 when full [S4]. A consumer that falls behind takes all pending audio at its
next update (whisper_streaming's loop [S1]). Priority between classes on one model is Triton's
dynamic batcher with priority levels and its sequence batcher (cited in W4 §4.2, §12.2).

**W4 already matches.** Slots and `busy`; coalescing; partial hops dropped before finals;
the live-open cap applied before a batch is dispatched.

**CHANGE to W4 §12.**

- D-1. **Split.** **L4-D1** = `LiveOpenCap` only (the static cap while a session is open).
  **L4-D2** = `Aimd` and `ControlLoop`, **deferred**: a TCP-style control loop over batch sizes
  has no reference system behind it and no S6 measurement under it. It is built only if T14/T15
  show the static cap does not hold live p95.
- D-2. **Parakeet re-decode first is also the VRAM answer.** It adds no model: live and batch
  share the Parakeet weights already resident. The streaming model adds its weights plus about
  15 MB per stream [S10] and waits for the residency measurement (S7, not yet run).

**Do not hand-roll.** Quantiles (`hdrhistogram`, as W4 says). A control loop without evidence.

### 2.9 Persistence and the hand-off to batch (L4-E1 minimum; L4-E2 rest)

**Proven design.** Live text is a draft; a batch pass over the saved audio produces the record.
S3 multipart upload for an object of unknown final length (W4 §13.2 cites the S3 pages).

**W4 already matches.** Multipart archive, checkpoints, an idempotent `SessionEnded`, the
existing save path, batch dispatch, nothing from live written as a final speaker label.

**CHANGE to W4 §13.**

- E-1. **Split.** **L4-E1** = `persist.rs` (archive, `SessionEnded`), `finalise_session`,
  `build_draft` from the tail only, batch dispatch. **L4-E2** = checkpoints, the sweeper,
  `/recover`, `carry_confirmed_identities`, the erasure store. E2 is not optional for release
  (the erasure store is a privacy requirement); it is only not needed to see live work.
- E-2. DV-14 (re-uploading part 1 with the true WAV header) is our own trick. E1 ships the
  placeholder-length header that W4 names as the fallback; the re-upload is added in E2 only
  after the wave's MinIO test proves part overwrite.

**Do not hand-roll.** Multipart (`object_store`, already pinned at 0.14.2). The save path.

### 2.10 Browser capture (L4-F, in flight)

**Proven design.** `getUserMedia` → `AudioWorkletNode` → PCM frames over the worklet's port →
WebSocket binary frames. The render quantum is 128 frames today and "you must always check the
size of the sample array rather than assuming a particular size" [S18]. WhisperLiveKit's PCM
path is exactly this [S4]. AssemblyAI accepts audio at the source rate through a `sample_rate`
parameter [S15], so the client does not resample.

**W4 and L4-F already match.** `AudioContext({sampleRate: 16000})` first (DV-12), a worklet
framer, a `MediaRecorder` backup on the same stream, `bufferedAmount` back-pressure.

**CHANGE.**

- F-1. Add a test that the framer is correct for render quanta other than 128 (64, 256, and a
  size that changes between calls).
- F-2. **`frontend/src/lib/live/resampler.ts` is a hand-written Kaiser windowed-sinc
  resampler.** It is kept for the first wave because it is built and tested. In phase 3 lane
  **L4-R** replaces it: the client sends device-rate PCM (`start.sample_rate` already exists;
  allow 44100 and 48000), the engine resamples with `rubato` 5.1.0's synchronous FFT resampler
  [S19], and `resampler.ts` and its test are deleted. One resampler, a maintained one, on the
  side we can measure.
- F-3. Set the microphone constraints explicitly (`channelCount: 1`, `echoCancellation`,
  `noiseSuppression`, `autoGainControl`) and report them in `start`, so M4 rows record what the
  browser did to the audio. The defaults are Q10.
- F-4. Implement and test the resync rule T-1.

**Do not hand-roll.** A second resampler. An audio codec (PCM16 on a LAN is what the references
send).

## 3. Port-with-parity rule

**Rule.** An algorithm we re-implement in Rust is done only when all of this holds:

1. The reference file, repository, commit and the file's sha256 are recorded in
   `scripts/live_goldens/refs.toml`, and the port's module doc names them and the licence
   (attribution added to `engine/THIRD_PARTY_LICENSES.md`).
2. A committed generator under `scripts/live_goldens/` runs the **unmodified reference code** on
   scripted inputs and writes golden files to `engine/crates/ot-engine-live/tests/fixtures/`.
   Each golden's header carries the reference commit and the generator's own sha256.
3. A Rust test loads every golden and compares within the stated tolerance.
4. The test is watched failing first, by changing one reference constant in the port.
5. Every deviation from the reference is a named config option, off by default, listed in a
   "Deviations" table in the module doc, with the measurement that justifies turning it on.

Goldens are generated once by lane **L4-P**, not by each port lane. The diart generator needs
`torch` and `pyannote.core`; it runs in a throwaway `python:3.12-slim` container (CPU wheels)
started by the coordinator when SHARING MODE allows, never in a worktree venv. The others are
plain Python run with the shared backend venv.

| # | Port (file) | Reference, pin | Golden inputs → outputs | Tolerance |
|---|---|---|---|---|
| P1 | LocalAgreement-2, trimming, prompt (`asr/agreement.rs`, part of `redecode.rs`) | S1 `whisper_online.py` `HypothesisBuffer` and `OnlineASRProcessor`, `6da90b44b7e5`, driven through a scripted `ASRBase` fake (the module's `librosa` import is stubbed; no model runs) | Hypothesis sequences with times: the paper's Figure 1 case, 20 seeded edit sequences (insert, delete, substitute, time jitter), 3 sequences recorded from the spike on real audio → per update: committed words, tentative tail, `buffer_time_offset`, prompt | Words, their order and the update at which each is committed: exact. Times: 1e-6 s. Prompt: equal string. |
| P2 | Silero stream iterator (`endpoint/vad_iter.rs`) | S12 `utils_vad.py` `VADIterator`, `446da2ad95fc`, with a stub model that returns scripted probabilities | Probability sequences (clean turn, short dip, long pause, speech at sample 0, back-to-back turns) → start and end sample indices | Exact. |
| P3 | Endpoint rules (`endpoint/rules.rs`) | S5 `endpoint.h` / `endpoint.cc`, `f9313978dfe3` | A table of (decoded-something, trailing silence, utterance length) → fired rule, transcribed from the source with its defaults 2.4 / 1.2 / 20 | Exact. No generator: the predicate is three comparisons; the table cites the source lines. |
| P4 | Incremental clustering (`diar/cluster.rs`) | S7 `blocks/clustering.py` + `mapping.py`, `392d53a1b0cd` | Seeded sequences of (segmentation frames × 3 local speakers, 256-d embeddings): 2, 4 and 7 speakers, overlap, a short unseen speaker, more speakers than a set `max_speakers`, and 40+ speakers with no cap → per step: local → global map, active centres, centre matrix | Maps and active sets: exact (inputs avoid tied costs). Centres: 1e-5. |
| P5 | Delayed aggregation and binarise (`diar/aggregate.rs`) | S7 `blocks/aggregation.py` (`DelayedAggregation`, Hamming) and diart's `Binarize` block (the lane records its file in `refs.toml`) | Permuted window sequences at latency 0.5, 1.0 and 2.0 s → aggregated scores and segments | Scores 1e-5; segment edges within one frame. |
| P6 | Streaming token use (`asr/streaming.rs`; a use, not a port) | S10 scriptrs `examples/stream_bench.rs` at the pinned tag | Three files, lookahead 1, FP32 → token ids and times | Exact. Wave run (GPU). |
| P7 | Live identity scoring (`voiceprint/matcher.rs`, host `TopK`) | The batch matcher (`backend/app/services/speaker_matching/`) in raw cosine | A fixed profile set and queries → top-2 ids and scores | Ids exact; scores 1e-4. |
| P8 | AlignAtt (`ot-whisper`, only if L4-B3 is approved) | S2 `ufal/SimulStreaming`, `077ea37d5ab4`, its computationally unaware simulation | Audio chunks → tokens emitted per chunk, greedy | Exact tokens per chunk. Wave run (GPU). |

## 4. Corrected lane table

Rules for every lane: W4 §0 and `.claude/work/lane-rules-v080.md` (worktree under
`.claude/worktrees/<lane>` from the branch the lane rules name, shared dependencies, SHARING MODE while
it lasts, light checks only, red first, one concern per commit, cleanup at the end). "Lane runs"
is CPU unit tests of the touched crate or file plus hooks on touched files. Everything on a GPU,
a stack or a database is a wave run.

**Phase 1 — minimum: live works end to end (Parakeet, live speaker numbers, generic labels).**

| Lane | Scope | Depends on | Model / effort | Files | Red-first tests (lane runs) | Wave runs |
|---|---|---|---|---|---|---|
| L4-A | In flight. Add T-1, T-2 to §3.4 | — | sonnet / high | `ot-engine-live/src/{protocol,ws,session}.rs` | idle end without a keep-alive message | T1, T2 |
| L4-F | In flight. Add F-1, F-3, F-4 | L4-A schema | sonnet / high | `frontend/src/lib/live/{pcmFramer,capture,wsClient,transcriptModel}.ts` | framer at quanta 64 / 256 / varying; `idx` mismatch and `seq` gap stop live text and keep recording | X4 |
| **L4-P** | Reference pins, generators, goldens P1–P5, P7 | — | sonnet / medium | `scripts/live_goldens/{refs.toml,gen_la2.py,gen_vad_iter.py,gen_endpoint_rules.py,gen_diart.py,gen_voiceprint.py,manifest.py}`, fixtures in `ot-engine-live/tests/fixtures/{la2,diart,voiceprint}/` and `ot-engine-vad/tests/fixtures/live/` (built: reproducibility, manifest and second checks in `scripts/live_goldens/GOLDENS.md`) | generator refuses a reference file whose sha256 differs from `refs.toml` | the diart generator container (coordinator) |
| **L4-V** | `VADIterator` port, endpoint rules, pre-roll | L4-A, L4-P (P2) | sonnet / medium | `ot-engine-vad/src/endpoint/{mod,config,endpointer,vad_iter,rules}.rs`; `[live.endpoint]` in `ot-engine-config` once L4-A's `[live]` section is merged | P2 and P3 goldens; red by setting `neg_threshold = threshold`; rule 2 never fires before a decoded word | — |
| **L4-B2a** | LocalAgreement-2, Oldest batching, Parakeet re-decode, `resolve_auto` | L4-A, L4-V, L4-P (P1) | sonnet / high | `ot-engine-live/src/asr/{agreement,oldest,redecode,parakeet}.rs`, `asr/mod.rs` table | P1 goldens (red: slack 0.1 → 0.2); proptest "committed is append-only" (red: commit the newest hypothesis); trim only inside committed text; no decode during VAD silence; W4 §8.4's `OldestFormer` and `resolve_auto` tests | T5 (1, 4 sessions), T7 |
| **L4-C1** | diart port: online loop, clustering, aggregation, labels | L4-A, L4-P (P4, P5) | sonnet / high | `ot-engine-live/src/diar/{mod,online,cluster,aggregate,labels}.rs` | P4, P5 goldens (red: update centres from short speakers); unmatched short speaker maps to the nearest free centre and leaves it unchanged; numbers follow first appearance and are never reused; one segmentation and one embedding call per tick for N sessions | T8, T9, threshold sweep on AMI dev |
| **L4-H1** | `internal-rpc` service, auth interceptor, `Heartbeat` | L4-A | sonnet / medium | `backend/app/internal_rpc/{__init__,server,auth,live_control}.py`, compose service | a call without the internal secret or with a token for another engine is refused | — |
| **L4-E1** | Archive, `SessionEnded`, finalise, draft from the tail, batch dispatch | L4-A, L4-H1 | sonnet / medium | `ot-engine-live/src/persist.rs`; `backend/app/services/live/{draft,finalise}.py`; `internal_rpc/live_control.py` (`SessionEnded`) | `SessionEnded` twice finalises once; draft speakers are `SPEAKER_XX` and no row carries a profile | X1 (stopped variant), X2 |

Phase 1 wave (coordinator, GPU 1, once): T1, T2, T5 at 1 and 4 sessions, T7, T8, T9, X1, X2,
X4, plus the P4/P5 generator run. Exit: a browser session on Parakeet shows partials, finals
and "Speaker n" turns, stops, and becomes a file that the batch pass refines.

**Phase 2 — identity.**

| Lane | Scope | Depends on | Model / effort | Files | Red-first tests (lane runs) | Wave runs |
|---|---|---|---|---|---|---|
| **L4-H2** | Profile scope, `GetProfileCentroids`, `ValidateIndexVersion`, change events, bands; `suggestion_only` default (H-2) | L4-H1 | sonnet / high | W4 §11.3 files | W4 §11.4; plus the default display is `suggestion_only` until the setting is raised | T12, T13 (shape B) |
| **L4-G1** | Host index, store, sync, matcher | L4-C1, L4-H2 contract, L4-P (P7) | sonnet / high | `ot-engine-live/src/voiceprint/{mod,index,store,sync,matcher}.rs` (host `TopK` only) | P7; a deleted row never matches (red first); query is L2-normalised; W4 §10.4's matcher, LRU and sync tests | T10 (host), T11, T12, T13 |

**Phase 3 — the rest.**

| Lane | Scope | Depends on | Model / effort | Files | Red-first tests (lane runs) | Wave runs |
|---|---|---|---|---|---|---|
| **L4-B1** | NVIDIA streaming engine with B1-1..B1-4 | L4-A, L4-V, L4-I | sonnet / high | `ot-engine-live/src/asr/streaming.rs` | W4 §7.4; plus the stream is replaced at a rule-2 endpoint and kept at rule 3; transcript cost is flat across a long fake session | T0, T3, T4, P6 |
| **L4-B2b** | Whisper re-decode: decoder, 200-character prompt, LID lock | L4-B2a | sonnet / high | `ot-engine-live/src/asr/whisper.rs` | prompt ≤ 200 characters, only from committed text before the buffer; trimming on `ot-whisper` segment ends | T6, T7 |
| **L4-D1** | Static live-open cap | L4-B2a | sonnet / medium | `ot-engine-gpu/src/sched.rs` (`LiveOpenCap` only) | W4 §12.5's cap tests | T14, T15 |
| **L4-E2** | Checkpoints, sweeper, `/recover`, confirmed identities, erasure store, header re-upload if proven | L4-E1, L4-H2 | sonnet / medium | W4 §13.3, the remainder | W4 §13.4 | X1 (killed, abandoned), erasure |
| **L4-R** | Engine-side resampling with `rubato`; delete `resampler.ts` | L4-A, L4-F merged | sonnet / medium | `ot-engine-live/src/resample.rs`, `protocol.rs` (`sample_rate` set), `frontend/src/lib/live/{capture,pcmFramer}.ts` | 48 kHz and 44.1 kHz sweeps: aliasing below −70 dB; 16 kHz input bypasses the resampler | browser check on Firefox |

**Deferred; each needs the named evidence and an owner yes.** All opus / high.

| Lane | Scope | Built only if |
|---|---|---|
| L4-C2 | Consolidation and `speaker_relabel` | T8 or T9 fails with L4-C1 after the threshold sweep |
| L4-G2 | Device-resident index | T10 on the host misses p95 ≤ 1 ms at the owner's profile count |
| L4-D2 | AIMD control loop | T14 / T15 show the static cap does not hold live p95 |
| L4-B3 | AlignAtt for Whisper (P8) | The owner wants Whisper latency below what T6 measures |
| — | Streaming Sortformer or its 8-speaker successor | After G4, as an evaluation against L4-C1 on AMI |

```mermaid
flowchart LR
  A[L4-A] --> V[L4-V] --> B2a[L4-B2a]
  P[L4-P goldens] --> V
  P --> B2a
  P --> C1[L4-C1]
  A --> C1
  A --> H1[L4-H1] --> E1[L4-E1]
  A --> F[L4-F]
  B2a --> W1((phase 1 wave))
  C1 --> W1
  E1 --> W1
  F --> W1
  H1 --> H2[L4-H2] --> G1[L4-G1]
  C1 --> G1
  G1 --> W2((phase 2 wave))
  B2a --> B2b[L4-B2b]
  V --> B1[L4-B1]
  B2a --> D1[L4-D1]
  E1 --> E2[L4-E2]
```

L4-P, L4-V, L4-H1 and the L4-C1 code start now, in parallel. L4-I and L4-J continue as planned;
the harness needs the Parakeet engine first, then the others.

**G4 changes that follow.** Rows T10 (device), the consolidation part of T8 and the AIMD part of
T15 apply only when their deferred lane is built. G4 line 6 (re-decode at the S6b values) reads
"the values T5 and T6 measure, recorded as the baseline", since no S6b result exists. MP §6.1
targets are not loosened here.

## 5. Risks

| # | Risk | Mitigation |
|---|---|---|
| R-1 | Speaker label p50 ≤ 1.0 s is tighter than the method's latency (§2.7) | T8 measures; Q9 |
| R-2 | diart's thresholds were tuned for a 5 s window and another embedding model | C-6 sweep on AMI dev before T9 |
| R-3 | Live bands are uncalibrated (no S10 result) | H-2: suggestions only until T11 |
| R-4 | `Stream::transcript()` cost grows with session length | B1-1; measured in the lane's step 0 |
| R-5 | Parakeet `chunks` may not give usable trim points | B2-3 fallback to sentence mode; step 0 |
| R-6 | The diart golden generator needs a container with CPU torch | L4-P; coordinator runs it once; fixtures are committed |
| R-7 | Whisper finalization has no margin against its target | L4-B3 (AlignAtt) is the known lever |
| R-8 | L4-A and L4-F are in flight and receive small changes | T-1, T-2, F-1, F-3, F-4 are additive; no event is renamed |
| R-9 | Sources not fetched (§1) | No decision depends on them; lanes read them first |

## 6. Owner decisions (one line each; the stated default applies until answered)

1. **Q1.** Confirm D7: WebSocket, not WebRTC, for v0.8.0? Default: WebSocket (every STT API read here uses it).
2. **Q2.** First live engine is Parakeet re-decode (no licence, no extra VRAM), and `auto` prefers the NVIDIA streaming model once it is installed and accepted? Default: yes.
3. **Q3.** Which NVIDIA streaming model is the default when installed: Nemotron Speech Streaming EN 0.6B or the multilingual Nemotron 3.5? Default: EN. Will you accept its licence on the test host for M4 (W4 DV-20)?
4. **Q4.** Online diarization by diart's method on our models now, Streaming Sortformer (≤ 4 speakers) evaluated after G4? Default: yes.
5. **Q5.** Whisper live ships LocalAgreement-2 now; AlignAtt (L4-B3) only if T6 latency is not good enough? Default: yes.
6. **Q6.** Defer mid-session consolidation and relabel (L4-C2) until a measurement asks for it? Default: defer.
7. **Q7.** How many voiceprint profiles must one live session match against (1k, 10k, 100k)? It decides whether the device index (L4-G2) is ever built. Default: host index, sized for 10k.
8. **Q8.** Live identity shows suggestions only until T11 proves HIGH precision ≥ 0.95, then follows the batch policy (D17)? Default: yes.
9. **Q9.** If T8 shows speaker-label p50 between 1.0 and 1.5 s, accept it, or trade accuracy for a 0.5 s aggregation latency? Default: decide on the T8 numbers.
10. **Q10.** Browser echo cancellation, noise suppression and automatic gain for live capture: on or off by default? Default: echo cancellation on, the other two off, re-decided by T11.
11. **Q11.** Defer the AIMD control loop (L4-D2) and ship the static live-open cap? Default: defer.
12. **Q12.** W4 DV-9 is still open: under a forced-redaction lock, withhold live captions (`after_session`)? Default: withhold.

## 7. Standards applied, and how each is checked

| Standard | Applies to | Check |
|---|---|---|
| Docs and existing libraries before custom code | every lane | §3 rule; each commit cites the source rows of §1 in a `Docs:` trailer |
| No hand-rolled duplicate of a library | L4-V, L4-B2a, L4-C1, L4-R | review question per lane: "which row of §3 covers this file?" |
| Tests that can fail | every port | step 4 of the §3 rule (watched red on a changed constant) |
| Rust gates (clippy `-D warnings`, cargo-deny, cargo-shear) | engine lanes | `scripts/engine-cargo-hook.sh` on touched crates |
| Python gates (ruff, mypy), thin handlers, bounded pools | L4-H1, L4-H2, L4-E1, L4-E2 | hooks on touched files; W4 §18 |
| Frontend gates, 12 locales, light and dark | L4-F, L4-R | commit hook; `check:i18n` |
| One test sweep per wave | coordinator | the phase waves of §4 |
