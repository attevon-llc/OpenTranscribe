# v0.8.0 live transcription: latency review and plan

Status (2026-12-09): merged into the December release (`integration/dec-next`): the live latency rows and server-side
measurement (`246bedd4f`, `8f16c1d71`), the event-driven streaming tick, preload at claim and live diarizer priority
(`510bcf7f3`), and the streaming fixes. The plan body is unchanged. Still pending: the live G4 recheck (live against
batch quality) in the GPU session. Written (2026-12-08) from the `int-next` tree at
`e41f15025`, the scriptrs clone at `/mnt/nvm/repos/scriptrs` (`ot/v080-parakeet-110m`, `5a817b6`),
the vendored `cudakit-0.3.0` / `speakrs-0.8.1`, and the raw runs under `.claude/tmp/{m3,m4}` of the
main checkout. No GPU, container or stack was used for this review.

How to read the evidence tags: **[measured]** = computed from a raw file named beside it;
**[code]** = read in the named file; **[doc]** = read on the cited page during this review (through
a fetch tool that summarises, so quotes are near-verbatim); **[unverified]** = from memory or
inference, to be checked before anyone relies on it.

## Top 3 findings

1. **The "400 ms Nemotron chunk" is not chunk compute and not a missing scriptrs kernel. It is
   live work sharing the card with batch work, with nothing that arbitrates between them.**
   In the T15 run (2 streams, FP16, RTX 3080 Ti) 55 % of the 1,072 `process` calls took 4-8 ms;
   a third took 128-512 ms (mean of all calls 89 ms). The slow calls happen at the same moments as
   slow ticks of the live diarizer (Pearson 0.74-0.79), whose own p95 alone is 31 ms (measured on
   the A6000), and batch diarization was running on the card for 39 % of that run (66 whole-file speakrs
   units, 235 s of GPU time in 600 s) although batch ASR was being refused. Parakeet shows the
   same signature (window p50 12 / p95 30 ms alone, p95 1.9 s beside batch). scriptrs streaming already
   has captured CUDA graphs, device-resident state, cross-stream batching, pinned staging, FP16
   and a fused attention kernel. No CUDA stream priority is used anywhere, and the batch-size caps
   cannot shorten a whole-file diarization unit. **No run of Nemotron alone exists; that is the
   first measurement to make.**
2. **Most live latency is waiting that the design builds in, not GPU time.** Nemotron at the
   shipped lookahead 6: first word p50 843 ms, of which about 750 ms is waiting for a 560 ms chunk
   to fill and then for a free-running 560 ms tick; compute is about 6 ms. The targets in the
   thresholds file (chunk p95 150 ms, first word p50 400 ms) were written for 160 ms chunks
   (lookahead 1), so the shipped default cannot meet them. Processing a chunk when it is ready
   instead of on a timer removes about 250 ms at p50 with certainty. Whisper AlignAtt's 1.05 s is
   half a hop (0.5 s) plus the frame threshold (0.5 s). Parakeet re-decodes a whole window every
   second and waits for a second agreeing answer; NVIDIA's documented way to stream Parakeet
   (left / chunk / right context with the decoder state carried over) is the method we have not
   used.
3. **The harness cannot tell these causes apart, and several numbers are wrong.** The chunk
   histogram's buckets double (128, 256, 512 ms), so "p95 400.1 ms" is an interpolation inside one
   bucket and the 150 ms bound falls inside another. Four gate rows read histograms that nothing
   feeds (n = 0). `partial_lag_ms` measures time after the audio was already received but is held
   to the first-word bound. The scorer identifies a word by its end time, which overstates
   re-decode first-word latency: Parakeet alone is reported as 940 / 2,742 ms (n = 3,962) and is
   640 / 2,097 ms (n = 2,378) when a word is counted once. Word times are the engine's own, not a
   reference's.

Verdict on the owner's two suspicions: (a) *scriptrs streaming may be incorrect*: no defect found;
its chunk geometry matches NeMo's `setup_streaming_params` and tokens match NeMo exactly on
LibriSpeech, but its serving configuration (FP16, AMI audio, more than 4 streams, long streams) is
not proven (section 3). (b) *a known technique is missing*: yes, three, and none is a kernel:
GPU arbitration between live and batch, event-driven chunk processing, and stateful chunked
decoding for Parakeet (section 4).

---

## 1. Per-stage latency budget

### 1.1 What every live session shares

| Stage | Where | Cost | Evidence |
|---|---|---|---|
| Client frame | browser / `ot-live-sim` | 40 ms frames in every run so far | [code] `ot-engine-bench/src/bin/ot-live-sim.rs` `--frame-ms`, default 40 |
| Ingress (send to ring write) | `ot-engine-live/src/session.rs` `on_audio` | mean 2.2 ms (66.7 s / 30,000 frames), p95 about 1 ms in the cell run | [measured] `.claude/tmp/m4/t15/LB-static-after.prom`; `en2/.../measurement.json` |
| VAD (Silero v6, CPU) | `asr/speech.rs`, run inline on the session's tokio task, one or two 32 ms frames per socket frame | p50 2.8 ms, p95 22 ms beside batch | [measured] M-3 item 2. The histogram `stage="vad"` also holds whole-file batch VAD (max bucket 20 s), so it is not a live number |
| Event to client | `sink.rs` + `ws.rs` writer task (woken by `Notify`) | under 1 ms on loopback | [code] |

### 1.2 NVIDIA streaming (Nemotron EN 0.6B, lookahead 6, FP16)

Code path: `on_audio` posts samples to the session mailbox; one thread per lookahead
(`ot-engine-live/src/asr/streaming.rs` `Engine::work`) wakes every chunk length (560 ms), pushes
each session's audio into its scriptrs `Stream` (CPU mel), calls `StreamingModel::process` once,
then reads every stream's tokens and emits events.

| Stage | Budget (lookahead 6) | Kind | Evidence |
|---|---|---|---|
| Chunk fill: a word's audio waits until its chunk is complete | 0-560 ms, mean about 280 | algorithmic wait | [code] `chunk_samples = 1280 * (1 + lookahead)`; [doc] chunk = current frame + right context |
| Tick phase: a complete chunk waits for the next timer tick | 0-560 ms, mean about 280 | **queue wait the design adds** | [code] `Engine::work`: `next += self.tick`, no wake when a chunk is ready |
| `process`: mel upload, encoder graph, decode graphs, token download | 4-8 ms in 55 % of calls (2 streams); 128-512 ms in 33 % | compute, plus waiting for the GPU | [measured] histogram below |
| Token read and word assembly (`tokens()`, `StreamWords`) | not measured: outside the timed region | compute, grows with stream length | [code] `tick_once`: `started.elapsed()` wraps only `process`; scriptrs: "Each call decodes every token from the stream's start" |
| RNNT emission delay (the model emits a token some frames after the sound) | not measured | model | [unverified] |

`ot_engine_live_chunk_latency_seconds{engine="nvidia_streaming"}`, T15 static, 600 s, 2 sessions,
batch ASR refused but batch diarization running [measured, `LB-static-after.prom`]:

| le (ms) | 4 | 8 | 16 | 32 | 64 | 128 | 256 | 512 | 1024 |
|---|---|---|---|---|---|---|---|---|---|
| cumulative | 1 | 592 | 658 | 670 | 678 | 720 | 963 | 1067 | 1072 |

Sum 95.17 s over 1,072 calls. The AIMD run has the same shape (654 of 1,074 under 8 ms).

Measured first word, same run [measured, `LB-static.jsonl`]: p50 841 ms, p95 1,313 ms (n = 2,294
words). Partial events arrive a median 41 ms after the newest audio they were computed from, and
34 % arrive 120 ms or more after it. So at p50 roughly 750-800 ms of the 841 ms is chunk fill plus
tick phase plus emission delay, and 40-90 ms is compute and transport. At p95 the slow GPU mode
adds up to 512 ms.

Where the "400 ms" in the capacity cell comes from: n = 291 calls in 180 s (one per tick), p95
"400.1 ms" [measured, `en2/runs/nvidia_streaming/.../measurement.json`]. With doubling buckets that
value only says that more than 5 % of calls fell in the 256-512 ms bucket. The cell's four batch
clients each ran for 2-36 s before being refused at the Parakeet load (23 "a model could not be
loaded" lines), and the cell kept no scrape, so what they ran on the GPU in that time cannot be
read back. In T15, where scrapes exist, the batch side ran 66 `speakrs-community1` `diarize` units
(235.0 s of `model_compute_seconds`) while 130 Parakeet loads failed.

### 1.3 Parakeet (TDT, windowed re-decode, LocalAgreement-2)

Code path: `asr/window.rs` decides a window every `hop_ms` (1,000) while VAD says speech;
`asr/redecode.rs` queues it; one thread forms batches (one window per session) and submits them as
class `Live` to the batch Parakeet backend's scriptrs scheduler (`asr/parakeet.rs`,
`submit_shared`); `asr/agreement.rs` commits the longest common prefix of two consecutive answers.

| Stage | Budget | Evidence |
|---|---|---|
| Hop wait: a word waits for the next window | 0-1,000 ms, mean 500 | [code] `hop_ms = 1000` |
| Queue + decode of a window up to 15-20 s | alone: p50 12.5 ms, p95 30 ms (A6000). Beside batch: p50 52-63 ms, **p95 1.84-1.91 s** | [measured] M-2B, M-3 |
| Commit: a second answer must agree | at least one more hop (1,000 ms); a word whose text changes waits again, and blocks every later word | [code] `agreement.rs`, longest common prefix |
| End of utterance | `min_silence_ms` 600 + `rule2_silence_s` 0.6, then one last window | [code] `defaults.toml` `[live.endpoint.redecode]` |

Measured, 2 sessions alone on the 3080 Ti [measured, `.claude/tmp/m3/t15/L.jsonl`, word counted
once]: first display p50 640 / p95 2,097 ms; final p50 1,668 / p95 5,144 ms. Beside batch: first
display p50 932 / p95 4,847 ms; final p50 2,162 / p95 7,095 ms. The 4.9 s first-word figures are
the window waiting behind batch work on the same model and card (window p95 1.9 s) plus one or
more missed hops, not decode time.

In 8 % (Parakeet) and 12 % (Whisper LocalAgreement) of consecutive partial pairs, the first
uncommitted word differed from the previous answer only in case or punctuation
[measured, `L.jsonl`, `m3/live/t6/la-s1/run.jsonl`; a lower bound, it looks at one word]. With
`compare = "exact"` each of those costs every later word one more hop.

### 1.4 Whisper (native kernels, AlignAtt default)

Code path: same window loop; `asr/alignatt.rs` keeps the buffer (up to 30 s) and the committed
tokens; each update encodes the padded 30 s window and decodes with the committed tokens forced;
`ot-whisper/src/alignatt.rs` `decide` commits every token whose most-attended frame is more than
`frame_threshold` (25 frames = 0.5 s) before the end of the audio.

| Stage | Budget | Evidence |
|---|---|---|
| Hop wait | 0-1,000 ms, mean 500 | [code] |
| Frame threshold: the last 0.5 s of audio is never committed | 500 ms | [code]; [doc] SimulStreaming README: decode "only until this number of frames from the end of audio", 0.02 s per frame |
| Encode 30 s + forced prefix + new tokens, run to the end of the decode and trimmed afterwards | about 50-100 ms by subtraction; not measured directly (the histogram mixes queue and compute) | [code] `ot-whisper/src/alignatt.rs`: "What the device spends after the stop is the only difference" |

0.5 + 0.5 + decode = the measured first word p50 1,048 ms (p95 1,543) [measured, M-3 `aa-s1`].
Nothing is shown before it is final, which is why AlignAtt's first word is later than
LocalAgreement's (561 ms p50 when a word is counted once) while its final is much earlier.

### 1.5 Online diarization label

`[live.diar]`: tick 500 ms, step 500 ms, latency 1,000 ms, own copy of the speakrs models on its
own CUDA stream. Tick alone p50 17.5 / p95 30.6 ms (A6000); beside batch p95 424-587 ms
[measured, M-2B, M-3]. Label p50 0.86-1.37 s, p95 1.09-1.68 s, n = 7 per run [measured]: with
n = 7 the "p95" is the maximum, not a percentile.

### 1.6 Metric audit: what each number measures

| Metric | What it really measures | Problem |
|---|---|---|
| `ot_engine_live_chunk_latency_seconds{engine="nvidia_streaming"}` | wall time of one `process` call (all streams, all catch-up chunks) | Compute and GPU waiting are not separated; mel push, stream open (including a model load) and token read are excluded; buckets double, so a 150 ms bound cannot be resolved; a tick that ran 0 chunks still counts |
| same, `engine="parakeet"` / `"whisper"` | queued-to-answered of one window | Queue wait and compute in one number: 30 ms alone and 1.9 s beside batch are different causes |
| `live.streaming.first_word_ms`, `live.streaming.eou_final_ms`, `live.diar.label_ms`, `live.vp.identity_ms` (bench `cell/measure.rs` `ROWS`) | nothing: `ot_engine_live_word_latency_seconds`, `..._eou_latency_seconds`, `..._speaker_label_seconds`, `..._identity_seconds` are defined nowhere in the engine | n = 0 in every cell, so these gates never judge |
| `live.client.<type>_lag_ms` (`load/lag.rs`) | receive time minus the send time of the frame holding the event's `t` | The header says `t` is "the seconds of audio the server had received". True for `partial`; for `final` `t` is the last word's end. So `partial_lag` is transit after the audio arrived and `final_lag` is a word latency, under one name |
| capacity bound for streaming partials (`capacity/engine.rs` `partial_lag_bound_ms`) | holds `partial_lag` (transit) to the thresholds file's first-word bound (700 ms) | A category error: a card can pass it while first words are over a second late |
| `score_live_latency.py` first word | first event holding a word, minus the send time of the frame holding the word's end **as the engine reported it**; a word is keyed `(utt, round(end, 3))` | A word whose end moves is counted again (re-decode engines re-time words every window; streaming moves "Hello" 11.87 to "Hello," 12.67 when the comma arrives). Two words with one end time collapse. Anchored on hypothesis times, not reference times |
| `stage="vad"` | live per-frame VAD and batch whole-file VAD together | Needs a class label |
| `resource_exhausted` in a capacity cell | batch job refusals | Counted as a reason the live count "broke" |
| `defaults.toml` `[live.redecode]` comment: "The streaming engine emits per 80 ms chunk" | | False at the shipped lookahead 6 (560 ms) |

---

## 2. Why live work slows down 20-60 times beside batch (the top finding in detail)

Facts:

- Every model opens its own cudakit runtime, and so its own CUDA stream, on the one primary
  context of the process [code: `ot-engine-gpu/src/cuda.rs` `CudaContext::new`; scriptrs
  `cuda/streaming.rs` `CudaRuntime::open(0, Options::default())`; speakrs `inference/cuda/runtime.rs`].
- `cudakit::Options` has two fields (`tier`, `force_ptx_jit`). `new_stream_with_priority` exists in
  `cudakit-cudarc-0.19.10/src/driver/safe/core.rs` and has no caller in cudakit, scriptrs, speakrs
  or the engine [code].
- One streaming chunk is a captured graph of roughly 370 encoder kernels (24 layers of about 15
  launches plus subsampling) and one or more decode graphs of 16 steps each, with a host read of
  the frame cursors between decode graphs [code: scriptrs `cuda/encoder/stream.rs`
  `enqueue_stream`, `cuda/decoder.rs` `STEPS_PER_CHECK`, `run_with`]. Kernel counts are my estimate
  from the source, not a profile [unverified].
- The engine's arbitration is per model and per batch: while a live session is open a batch model
  forms batches of `live_open_max_batch` (1) [code: `ot-engine-gpu/src/sched.rs`, `batcher.rs`].
  A speakrs batch unit is a whole recording, "cannot be interrupted (speakrs has no step hook)"
  [code: `defaults.toml` `[live.diar]`, `ot-engine-diar/src/runner.rs`], and averaged 3.56 s of GPU
  time in T15.
- CUDA documents stream priority as a hint: "do not preempt already-running work or provide any
  other functional guarantee on execution order" [doc: CUDA runtime API, stream group]. Kernels of
  different streams in one context can run concurrently "in principle"; work of different contexts
  is time-sliced and never concurrent [doc: CUDA programming guide, asynchronous execution; MPS
  architecture]. The graphs page does not say a graph launch is exclusive against other streams
  [doc].

Hypothesis H1 (strongly supported, not yet proven): a live chunk is a chain of several hundred
small kernels; each one waits for whatever heavy batch kernel is on the device, so the chain's time
becomes (kernels) x (a fraction of a batch kernel's time). 370-530 kernels at about 0.5 ms each is
the observed 128-512 ms mode.

What would falsify H1: Nemotron alone, with no batch work and live diarization idle, still showing
the 128-512 ms mode. Then the cause is inside `process` (host syncs, the decode loop) and the
scriptrs lane in section 6.4 applies instead.

Second-order facts that matter for the fix:

- Live Parakeet and live Whisper windows run on the **batch model's own runtime and stream**, so a
  stream priority cannot separate them from batch work on that model. Only the scheduler's order
  (scriptrs U18 urgent, U20 backlog cap) and how long one batch launch lasts do.
- The batch side that slowed Nemotron was work for jobs that were then refused. A job whose ASR
  model cannot load should not spend GPU time on diarization first. The memory-admission fix that
  just merged makes the load succeed, which removes the waste but puts real batch ASR beside live
  as well; M-3 already measured that case for Parakeet (window p95 1.84 s).
- `cudaMalloc` / `cudaFree` "causes the GPU to synchronize across all executing CUDA streams"
  [doc: CUDA programming guide, stream-ordered memory allocation]. Idle eviction and on-demand
  loads now happen while sessions are open; each free or allocation stalls every live stream.
  Unmeasured here; the GPU session records load and eviction times against tick times.

---

## 3. Correctness of scriptrs streaming against NVIDIA's reference

### 3.1 What was checked and holds

| Item | NeMo (reference) | scriptrs | Verdict |
|---|---|---|---|
| Chunk sizes | `chunk_size = [1 + 8L, 8(L+1)]` mel frames for subsampling 8 and lookahead L (`setup_streaming_params`, `chunked_limited`) [doc: `conformer_encoder.py`, values derived from the quoted code] | `first_chunk_mel = 8*frames - 7`, later chunks `8*frames` new frames, `frames = 1 + L` [code: `cuda/encoder/stream.rs`] | match |
| Pre-encode cache | `pre_encode_cache_size = [0, 9]` [doc: `subsampling.py` `get_streaming_cache_size`] | `MEL_CONTEXT = 9` | match |
| Dropped frames | `drop_extra_pre_encoded = 1 + (9-1)//8 = 2`, and 0 on a stream's first step [doc: `calc_drop_extra_pre_encoded`] | `DROP = 2`; a first chunk is placed 16 mel frames in so the same drop applies | equivalent |
| Attention cache | `last_channel_cache_size = att_context_size[0]` (70 EN, 56 multilingual), layer inputs cached | per-slot ring of projected keys and values, `context` from the weights file, `context % frames == 0` enforced | equivalent maths, cheaper (no re-projection) |
| Conv cache | `cache_last_time` | `[slots, layers, kernel-1, d_model]` | match |
| Decoder state across chunks | `previous_hypotheses` carried into `conformer_stream_step` | `DecoderStates` per slot, `resume` / `save`, a fresh row starts from blank | match |
| Batch of streams per step | yes, one chunk per stream as a batch tensor [doc: `speech_to_text_cache_aware_streaming_infer.py`, `batch_size=32`] | yes, bucketed batch with padding rows on spare slots | match |
| Model family | FastConformer cache-aware **RNNT** [doc: model card] | the shared `CudaDecoder` with the exported `max_symbols`; that the streaming export carries no TDT durations was not opened [unverified] | consistent with exact token parity |
| Token parity | | exact token ids and frames against NeMo dumps, EN lookaheads 13/6/1/0 and 3.5 lookaheads 13/3, FP32 and FP16, 3 copies, slot reuse [measured: `streaming-parity-results.md`] | pass |

No incorrect behaviour was found in the streaming configuration.

### 3.2 What the LibriSpeech parity test cannot see

| Gap | Why it matters | Test that closes it |
|---|---|---|
| Latency of any kind | parity compares tokens only | section 5 |
| Batches above 4 | the test uses `max_batch 4`; the 8 / 16 / 32 buckets and their padding rows never run | parity at 9, 17 and 32 concurrent copies (GPU) |
| FP16 on hard audio | the test says tokens "should not change on this clean audio"; serving is FP16 on meetings | AMI dev WER, FP16 against FP32, same streams |
| Long streams | utterances are under about 35 s. The engine does **not** end a stream at a rule-3 cut, so speech with no pause keeps one stream open; `transcript()` and `words_from_tokens` then re-read every token on every tick | 60-minute stream with VAD held in speech; time of the token-read phase must stay flat |
| The engine's own path | `the_live_path_finalises_nemos_streaming_words_at_fp32` is FP32, one session, lookahead 6 (EN) / 3 (multilingual) | same test at FP16 and with 4 sessions staggered |
| Stream restarts on real audio | a stream ends at each VAD speech end and a fresh one starts with empty caches; correct by construction, but accuracy at the seam on conversational audio is unmeasured | AMI dev WER live against the same model fed whole utterances |
| No deadline on `process` | a stalled device stalls the tick thread and every session on it | fake backend that blocks; the lane must report `degraded` |
| Cold start | the model loads on the tick thread at a session's first audio | time from first audio to first word, cold and warm, reported separately |
| Word end times | a punctuation token that arrives chunks later extends its word's end ("Hello" 11.87 s became "Hello," 12.67 s) [measured, `LB-static.jsonl`] | unit test on `ot_engine_asr::parakeet::words::words_from_tokens`; check whether batch has the same drift |

One documentation point to re-check: the multilingual card may list right contexts {0, 1, 3, 6, 13}
(search summary only [unverified]); our config says 0, 3, 6, 13.

---

## 4. Missing methods, ranked

Gains are for the RTX 3080 Ti. "Certain" means it follows from the code with no measurement.

| # | Method | Have it today? | Expected gain | Certainty | Needs GPU to confirm |
|---|---|---|---|---|---|
| 1 | **Arbitrate the GPU between live and batch**: a host-side turn gate with short batch units, and/or CUDA stream priorities | No | live chunk, window and diar-tick p95 from 400-1,900 ms to under about 60 ms beside batch | High that it is the cause; medium on which mechanism works | Yes (spike first, section 6.2) |
| 2 | **Process a chunk when it is ready**, with a short batching window (Triton's `max_queue_delay` idea [doc: Triton dynamic batcher]), instead of a free-running tick | No | first word about -250 ms p50 and -500 ms p95 at lookahead 6; about -60 ms p50 at lookahead 1 | Certain | Only for the batch-window value |
| 3 | **Lookahead per latency class** (1 = 160 ms chunks as the design notes planned; 6 stays the accuracy setting) | Offered per session, default 6 | another -400 ms p50. Cost per NVIDIA's card: average WER 7.07 to 7.67 %, AMI 11.88 to 14.71 % [doc: model card] | Certain on latency; WER on our audio unmeasured | Yes (WER on AMI dev) |
| 4 | **Parakeet: stateful chunked streaming** (left 10 s, chunk 2 s, right 2 s, decoder state carried; NeMo `speech_to_text_streaming_infer_rnnt.py`, recommended on the parakeet-tdt-0.6b-v3 card [doc]) in place of full re-decode plus LocalAgreement-2 | No. scriptrs has the pieces (offline encoder, `DecoderStates`, `resume`) but no API | finals without waiting for a second answer (-1 hop or more at p50, the 5-7 s p95 tail goes); about half the encoder work per session | Medium | Yes |
| 5 | Parakeet / LocalAgreement `compare = "folded"` | Option exists, off | removes the 8-12 % of updates blocked by case or punctuation only | Medium | Yes (config only) |
| 6 | **Whisper AlignAtt: show the withheld tail as a tentative partial** | No (nothing is shown until final) | first display about -0.5 s p50; finals unchanged; adds flicker, to be measured | High | Yes (word-change rate) |
| 7 | Whisper hop 500 ms and frame-threshold sweep (25, 20, 15, 10) | Config only (hop is shared by both re-decode engines today) | -250 ms p50 per halving of the hop, at twice the GPU work; -100 ms per 5 frames at a WER cost | Certain on latency | Yes (WER, capacity) |
| 8 | Whisper: stop the decode on the device at the AlignAtt threshold (as SimulStreaming does [doc]) | No, runs to the end and trims | saves the decode steps after the stop; bounds a hallucinated tail | Medium, small | Yes |
| 9 | Do not start diarization for a batch job whose ASR model is not admitted | No | removes wasted GPU time beside live | High | Yes (metrics diff) |
| 10 | Incremental token read for a stream (`Stream::transcript` re-decodes from the start) | No (upstream proposal already noted in the design archive, B1-1) | bounds per-tick host work on long streams | High, small until streams are long | No |
| 11 | Pre-load the streaming model when a session opens, not at its first audio | No | cold first word earlier by the load time | Certain | No |
| 12 | Stream-ordered allocation (`cudaMallocAsync`) or no load / eviction while a session is open | No | removes all-stream stalls at each load or free [doc] | Unknown | Yes |

Already present, so **not** missing (each checked in code):

- CUDA graphs for the per-chunk launch sequence: `replay_or_capture` for the encoder, a 16-step
  decode graph (`cuda/streaming.rs`, `cuda/decoder.rs`).
- Many sessions' chunks in one launch: `StreamingModel::process` takes one chunk per stream per
  batch, bucketed to few shapes.
- Device-resident state: K/V, conv and predictor state live in slot arenas; only mel goes up and
  tokens come down per chunk.
- Pinned staging and one wait per download group: `HostStaging`, `decoder.output`.
- Fused attention kernel and KV cache of projected keys and values.
- FP16 GEMMs. INT8 / FP8 are refused for streaming by scriptrs; with compute at about 6 ms per
  tick they would not change any number above.

Evaluated and **not recommended**:

- *Whisper encoder reuse across overlapping windows.* Whisper's encoder attends over the whole
  30 s window in both directions, so new audio changes every frame's output; there is no exact
  reuse [unverified against the paper text; it follows from the architecture in Radford et al.
  2022, arXiv 2212.04356].
- *Decoder self-attention KV reuse across updates.* The decoder's states depend on the encoder
  output through cross-attention, which changes every update. Reuse inside one update (the forced
  prefix in one pass) is valid; whether `ot-whisper` does it is a check for lane W [unverified].
- *Shorter encoder input (`audio_ctx` in whisper.cpp).* The model was trained on 30 s windows; the
  quality reports are anecdotal (GitHub issues, search summaries only) [unverified]. Experiment
  only, never a default without AMI WER.
- *A second process with MPS or time-slice priority for live.* Doubles the fixed VRAM overhead on a
  12 GB card; different contexts never run concurrently [doc].

---

## 5. Testing done properly

### 5.1 Metrics to report

| Metric | Definition | Source |
|---|---|---|
| First display, per word | first event that shows any text at that word position, minus the time the word ended in the audio | Shangguan et al. 2020, "mean partial delay" (arXiv 2006.01416) [doc] |
| First correct display | first event from which the word's final text is shown and never changes | same paper's stability view |
| Final (commit) latency | the `final` holding the word, minus the word's end | |
| End of utterance to final | the utterance's last `final`, minus the end of speech from the reference alignment | FastEmit "partial recognition latency", arXiv 2010.11148: last token against forced-alignment end of speech, PR50 / PR90 [doc] |
| Word-change rate | words shown in a partial that later change or disappear, over words in the finals (UPWR) | Shangguan et al. 2020 [doc] |
| Committed-word changes | must be 0 | existing |
| Per-chunk compute | `process` time split from queue time, per engine | engine histogram |
| Tick phases | feed, process, answer | engine histogram |
| Speaker label | first `speaker` event minus `first_heard` | existing; report n |
| WER of the live finals | against AMI references, both normalisers | `score_asr_parity.py` |
| Batch throughput beside live | audio seconds per second, as a share of alone | G5, 50 % floor |

Report p50, p95 and p99 with n, and a bootstrap interval over utterances. Do not gate a p95 with
n under 100 (the label rows have n = 7).

Word times: anchor on the **reference** word times in `benchmark/parity_refs/ami/*.json` for words
the scorer matches to a reference word, report the match rate, and keep the hypothesis-anchored
value beside it. The engine's own word ends drift (section 3.2, last row).

### 5.2 Sources of bias to remove

| Bias | Evidence | Fix |
|---|---|---|
| Word identity by end time | n 3,962 against 2,378; 940 / 2,742 against 640 / 2,097 ms | key by `(utt, word index)`: finals carry `idx`; a partial's words follow the committed count |
| Hypothesis-anchored times | "Hello" 11.87 to 12.67 | reference anchoring (5.1) |
| The sim sends frame n at `n * frame`, before its audio could have been captured | [code] `pacer.rs` `deadline`, `client.rs` send loop | send frame n at `(n + 1) * frame`; compute latency from audio time, not frame send time |
| Phase lock: the 560 ms tick is exactly 14 sim frames, so each session probably keeps one tick phase for its whole life | [measured] partial transit clusters at 40-41 ms; the cause is my reading, not traced [unverified] | random start offset per session, `--frame-ms 20`, at least 8 sessions or repeated runs |
| Coordinated omission: a late sim frame hides delay | lateness up to 192 ms seen in session 0 [measured, `LB-static.jsonl`] | record scheduled against actual send; fail a run whose lateness p99 is over 5 ms (wrk2 / HdrHistogram practice [unverified: search summary]) |
| Sim and engine share the host's CPUs | host load 50-70 recorded in the owner's notes | record load average; pin the sim; reject runs over a load threshold |
| Doubling buckets and interpolated quantiles | "400.1 ms" | buckets with steps of 1.5x or less between 4 ms and 1 s, or `hdrhistogram` (already a dependency of `ot-engine-gpu`) |
| One run per row | every table so far | 3 runs, report the spread |
| Cold and warm mixed | model loads at first audio | discard the first 30 s or report cold separately |
| A cell whose batch side never ran counts as "beside batch" | `audio_s_per_s` 0.0 in the Nemotron cell | a cell with batch throughput 0 is invalid, not "broke" |
| No scrape kept by a capacity cell | the Nemotron cell could not be diagnosed | keep the start and end scrape in the run directory |

### 5.3 Datasets

- **AMI** (CC BY 4.0): dev for every tuning decision, test only for the final report. Mix-Headset
  audio as in M-1 to M-4 (`.claude/tmp/m1/ami_dev4.json` for the 4-meeting live set).
- **ICSI** (CC BY 4.0): second meeting domain, final report only.
- **LibriSpeech** test-clean: NeMo token parity only, never a latency or product WER claim.
- Karpathy and any other local set: development checks only (owner rule).

### 5.4 The matrix

Per card class (12 GB: RTX 3080 Ti on GPU 1; 48 GB: RTX A6000 when a window is given):

| Axis | Values |
|---|---|
| Engine | nvidia_streaming lookahead 6; nvidia_streaming lookahead 1; parakeet; whisper turbo AlignAtt |
| Sessions | 1, 4, 16 alone; then the knee search (`live-capacity`) under load |
| Batch load | none; ASR only (`"diarize": false` in the mix); the g5 mix (ASR + diarization, 4 closed-loop clients) |
| Runs | 3 per cell, 300 s each after 30 s warm-up |

Alone cells give the per-stage budget; the knee search gives capacity. 12 alone cells and 4 knee
searches per card.

### 5.5 What the existing harnesses get right and wrong

| Tool | Right | Wrong |
|---|---|---|
| `ot-engine-bench live-capacity` / `cell` | real engine process per cell, real batch background, knee search, VRAM peak, `degraded` now breaks a count (`capacity/trial.rs` `judge`) | judges streaming on `chunk_ms` at 150 ms and on transit held to the first-word bound; three rows never fed; batch refusals break a live count; no alone mode (`MixError::NoBatch`); no scrape kept; p95 only |
| `ot-live-sim` | absolute-deadline pacing, real WebSocket protocol, clock probes, full event log | frames sent one frame early; no start-phase randomisation; lateness not checked |
| `scripts/bench/score_live_latency.py` | end-to-end from the client's view; nearest-rank percentiles; committed-word check | word key; hypothesis anchoring; no word-change rate; no reference end of speech |
| `t15run.sh` (scratch, `.claude/tmp/m4`) | whole product path (API mint, Celery batch), scrapes before and after | scratch, not in the repo; one run; batch side not validated as running; 2 sessions only |
| scriptrs `gpu_streams_transcribe_like_nemo` | exact tokens and frames, uneven pushes, slot reuse | section 3.2 |

---

## 6. Execution plan

Rules for every lane (owner's standing rules): one lane = one worktree under
`<repo>/.claude/worktrees/<name>` on its own branch; light checks only in a lane (unit tests, the
`engine-*` hooks on touched files via `scripts/dev/safe-precommit.sh run --files <paths>`); no GPU,
container or stack in a lane; conventional commits with one scope; no `--no-verify`; build output in
`CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<lane>`. Each lane reads the docs of the crates
it touches and cites them in its commit message. Sequence: lanes M and S and the spike first, merge,
then one GPU session; lanes G, P and W follow what the session shows.

### 6.1 Lane M: metrics and harness (first; everything else is judged with it)

| Step | Files | Change | Check |
|---|---|---|---|
| M1 | `engine/crates/ot-engine-core/src/live_metrics.rs`, `metric_labels.rs` | Buckets for live latency rows: 1, 2, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 2048, 4096, 8192, 16384 ms. New: `live_tick_seconds{engine,phase=feed\|process\|answer}`, `live_tick_chunks{engine}`, `live_window_queue_seconds{engine}`, `live_window_compute_seconds{engine}` | unit test on registration and prefill |
| M2 | `ot-engine-live/src/asr/streaming.rs` (`tick_once`), `asr/redecode.rs` (`decode`), `ot-engine-server/src/live_asr.rs` | feed the new rows; do not observe a tick that ran 0 chunks | existing fake-backend tests extended |
| M3 | `ot-engine-live` (`sink.rs` or the two ASR engines), `ring.rs` | feed `live_word_latency_seconds{engine,kind=partial\|final}` and `live_eou_latency_seconds{engine}` server-side: emit time minus the arrival `Instant` the ring already stores for the sample at the word's end; feed `live_speaker_label_seconds`. Or delete the rows from `cell/measure.rs` if a row cannot be fed: no gate may read an empty series | test that fails when a `ROWS` metric name is not registered by the engine |
| M4 | `ot-engine-server` VAD stage metric | class label (`live` / batch class) on `stage="vad"` | unit |
| M5 | `scripts/bench/score_live_latency.py`, `backend/tests/unit/` test beside the existing one | word key `(utt, idx)`; first display, first correct, final; UPWR; `--ref <dir>` for reference anchoring and end of speech; p50 / p95 / p99 with n | regression on the kept logs: `.claude/tmp/m3/t15/L.jsonl` must give first display 640 / 2,097 ms, n = 2,378; `.claude/tmp/m4/t15/LB-static.jsonl` 841 / 1,313 ms, n = 2,294 (nearest-rank p50 / p95; rule: a `final`'s words sit at its `idx`, a `partial`'s words start at the count of words already final in that utterance; the numbers came from `.claude/tmp/live-review/decomp.py`). Copy both logs' needed lines into a small fixture; the scratch dirs are not durable |
| M6 | `ot-engine-bench/src/pacer.rs`, `client.rs`, `sim.rs`, `report.rs` | frame n sent at `(n+1) * frame`; random start offset per session from the seed; log scheduled and actual send; lateness summary in the run's end line | pacer unit tests |
| M7 | `ot-engine-bench/src/capacity/{cli,trial,engine}.rs`, `cell/measure.rs`, `load/lag.rs`, `docs/results/benchmark-corpus/parity_thresholds.json` | judge on the fed word-latency rows; batch refusals reported, not a live break; cell invalid when batch throughput is 0; `--batch none` for alone cells; keep both scrapes; correct the `lag.rs` header and name the rows `partial_transit` and `final_lag`; thresholds per lookahead | `capacity` unit tests; `cell_e2e.rs` |
| M8 | `engine/config/defaults.toml` | correct the "per 80 ms chunk" comment; say the 150 ms budget is a lookahead-1 figure | config tests |

### 6.2 Spike X: does priority or a gate fix contention? (code now, 30 GPU minutes later)

`tools/engine-spikes/crates/spike-contention` (new, in the existing spike workspace). Two CUDA
streams in one context through `cudakit` / `cudarc`: stream A loops a heavy kernel (large FP16
GEMMs sized to 2, 10 and 50 ms each); stream B runs a chain of 500 small kernels plus one host
read, every 160 ms, 500 times. Four modes: B alone; A + B default priorities; B on
`new_stream_with_priority` at the top of the range cudarc's `result::stream::get_priority_range`
returns and A at the bottom; a
host mutex that A takes per kernel batch and B takes for its whole chain. Output: B's chain time
p50 / p95 / p99 and A's throughput, one JSON line per mode. Docs to cite: CUDA runtime API stream
group, programming guide (asynchronous execution, CUDA graphs).

Decision rule: priority mode brings B's p95 within 2x of alone at 10 ms A-kernels: build G2 first.
Otherwise build G1. Either way keep the numbers for the upstream PR text.

### 6.3 Lane S: streaming engine (no upstream change needed)

| Step | Files | Change | Check |
|---|---|---|---|
| S1 | `ot-engine-live/src/asr/streaming.rs` (`Engine::work`, `Session::post`, `Lane::start`) | `post` notifies the lane's condvar; the thread feeds on wake and calls `process` when the oldest unprocessed audio has waited `batch_window_ms` or every open stream has taken audio since the last call; `process` returning 0 chunks is not a tick. New key `[live.streaming] batch_window_ms` (default 40; 0 = at once), validated in `ot-engine-config`. The chunk-length timer stays only as the upper bound | fake backend with a clock: a chunk complete at T is processed by T + window; 32 sessions with random phases produce at most `chunk / window` calls per chunk period |
| S2 | same file, `ot-engine-server/src/live_stream/registry.rs` | start the model load when a session takes its `Claim` (blocking pool), not at first audio | test with the fake loader |
| S3 | `ot-engine-asr/src/parakeet/words.rs` | a word's end is its last non-punctuation token's end; first prove with a failing test whether batch shares the drift | unit |
| S4 | `ot-engine-live/src/asr/streaming.rs` | a deadline on a tick: past it the sessions get `degraded` | fake backend that blocks |
| S5 | `ot-engine-live/src/asr/speech.rs` call site | VAD off the tokio worker if M4 shows p95 over 10 ms alone (Rust rule: blocking work on a blocking pool) | measure first |

Lane S status (2026-12-08, branch `fu/lives`): S1-S4 coded with red-first tests; G2's live
diarizer part (speakrs U22, engine feature `ot-engine-diar/stream-priority` in the CUDA images)
and G3 (a job's diarization starts once its recognition answers its first window) were done in
the same lane. Not changed, to be measured in the GPU session:

- **S5, VAD placement.** With M4's class label on `stage="vad"`, step 1 (Nemotron alone, 1, 4
  and 16 sessions) records the `live` VAD p50 / p95 / p99 per 40 ms socket frame, and the tokio
  worker's busy time (tokio's `RuntimeMetrics::worker_total_busy_duration` [unverified: check
  it is stable in the pinned tokio], or `ot_engine_live_ingress_seconds` p95 as the symptom: a VAD call holding a worker delays the
  next frame's ring write). Move the VAD to `spawn_blocking` only if the live VAD p95 is over
  10 ms alone at 16 sessions or ingress p95 grows with the session count; otherwise record the
  numbers here and close S5.
- **S1.** `live_tick_chunks` (lane M) must show no zero-chunk `process` calls beyond the
  chunk-length safety net; if calls with ready streams run 0 chunks, the readiness lead
  (`live_stream::READY_LEAD_SAMPLES`, derived from scriptrs 0.5.1's frontend) is too large.
  Step 3 sets `batch_window_ms` from the first-display p50 / p95 against calls per second at
  16 sessions (0, 20, 40, 80).
- **S2.** First word cold (first session after an idle eviction) against warm, reported apart.
- **S4.** No `degraded` (`partials_skipped`) in steps 1-3; one per stalled round only.
- **G2 / U22.** The live diarizer tick p95 beside the g5 mix (step 2) against 424-587 ms before,
  and `cuStreamGetPriority` of the live copy (speakrs' ignored GPU test).
- **G3.** In T15 (step 7) no `speakrs-community1` `diarize` unit for a job whose ASR model was
  refused, and batch throughput at or above M-4's (diarization now starts after the job's VAD,
  language identification and first decoded window instead of at once).

### 6.4 Only if H1 is falsified: scriptrs `process` profile

Add timing spans (feature-gated) around `stage`, encoder graph, each decode graph and each host
read in `cuda/streaming.rs` `execute` and `cuda/decoder.rs` `run_with`; run `examples/stream_bench.rs`
alone at 1, 2 and 32 streams. Look for: a second mode tied to token count, the number of decode
graph launches per chunk, and the wait policy of `synchronize` under CPU load.

### 6.5 Lane G: live against batch on the GPU (after the spike)

- **G1, turn gate (engine).** `ot-engine-gpu/src/sched.rs` gains a gate beside `LiveOpenCap`: a
  live step (streaming tick, live diar tick, live window) announces itself and takes the turn;
  batch runners take it per dispatched unit (`runner.rs`, between `Continuous` steps for decode
  lanes) and only while no live step is waiting. A batch unit synchronises its stream before
  giving the turn back. Unit tests on the fake device: a live step waits at most one batch unit.
  Then each batch unit must be short:
  - Parakeet slices: U20's backlog cap already bounds a launch while a session is open; add
    `model_compute_seconds` by class to see the real slice time.
  - Whisper decode lanes: one `Continuous` step is the unit.
  - **speakrs whole-file diarization: needs a step hook upstream** (a callback between
    segmentation batches and between embedding batches that may block). New local branch
    `ot/v080-step-hook` in the speakrs clone, patch `engine/upstream/patches/speakrs/0002-step-hook.patch`,
    ledger row and `pins.toml` entry as `engine/README.md` "Patched upstream crates" describes.
- **G2, stream priority (three small upstream patches).** cudakit `Options { stream_priority:
  Option<i32> }` using `new_stream_with_priority`; scriptrs `StreamingConfig::priority`; speakrs
  runtime option for the live copy. The engine asks for the highest priority for the streaming
  model and the live diarizer. Does nothing for live Parakeet / Whisper windows (same stream as
  batch).
- **G3, no diarization before admission.** Find where a batch job starts diarization relative to
  the ASR model's admission (`ot-engine-server/src/jobs/`, and the Celery side that submitted 5,402
  times in 10 minutes) and make the GPU stages start only after every model the job needs is
  admitted. First check on the merged tree whether the admission fix already removed the case.

### 6.6 Lane P: Parakeet live

- P1 (config, GPU session): `[live.redecode] compare = "folded"`.
- P2 (design + scriptrs patch, only if P1 and G leave final p95 over the bound): a chunked stream
  API in scriptrs on the offline encoder: window = left context + chunk + right context, decode
  only the chunk's frames, carry `DecoderStates` between windows; parity target = NeMo's
  `speech_to_text_streaming_infer_rnnt.py` output with `chunk_secs=2 left_context_secs=10
  right_context_secs=2` (dump script beside `dev-tools/nemo/stream_ref.py`). Engine side: a
  `ChunkedEngine` in `ot-engine-live/src/asr/`; if it wins on AMI dev, the Parakeet re-decode path
  is deleted in the same change (no two paths for one job).

### 6.7 Lane W: Whisper live

- W1: `ot-whisper/src/alignatt.rs` `decide` also returns the tokens after the stop;
  `ot-engine-live/src/asr/alignatt.rs` emits them as a `partial` (never committed, never forced).
- W2: per-engine hop: `[live.redecode.whisper] hop_ms` overriding `[live.redecode] hop_ms`
  (`ot-engine-config/src/live_schema.rs`, `ot-engine-server/src/live_asr.rs`).
- W3: count decode steps after the AlignAtt stop (`ot-whisper/src/observe.rs`); only if they are a
  real share, stop on the device.
- Check and record: whether the forced prefix is decoded in one pass with a self-attention KV
  cache.

### 6.8 The GPU session (GPU 1, RTX 3080 Ti; about 4 hours)

Preconditions: lanes M, S and spike X merged into the integration branch and its one test wave
green; `nvidia-smi` shows GPU 1 idle; the host-coordination lock taken; no other OpenTranscribe
stack up (one stack at a time on GPU 1); GPU 0 and GPU 2 never touched. All host CUDA commands
carry the three variables below. Every command runs in the foreground under `timeout`, output
captured once to a file.

```bash
R=/mnt/nvm/repos/transcribe-app
W=$R/.claude/worktrees/<integration worktree>
T=$R/.claude/tmp/live-lat            # scratch, deleted when the results file is written
BIN=$R/.claude/tmp/cargo-target/live-lat/release
export CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_FORBIDDEN_GPUS=0,2
mkdir -p $T

# builds (CPU): bench binaries and the engine image from the integration tree
(cd $W/engine && CARGO_TARGET_DIR=$R/.claude/tmp/cargo-target/live-lat \
  timeout 3600 cargo build --release --locked -j 12 -p ot-engine-bench --bins) > $T/build-bench.log 2>&1
(cd $W && timeout 5400 scripts/engine/engine-image-build.sh) > $T/build-image.log 2>&1
```

The engine for alone cells is a standalone container on GPU 1 with local tokens: copy the pattern
of `.claude/tmp/m3/live/engine-live.sh` and `.claude/tmp/m4/livecap/ot-engine-m1.sh` (image, models
mount, keys dir, `--gpus '"device=1"'`, port 18910) into `$T/ot-engine.sh`, with the operator file
`$T/op.toml` = `.claude/tmp/m4/livecap/op.toml` plus the keys under test. If those scratch files are
gone, their content is in the M-3 / M-4 results files' item 1 / 3a.

| Step | Command (each row once per listed variant) | Pass |
|---|---|---|
| 0. Spike | build: `(cd $W/tools/engine-spikes && CARGO_TARGET_DIR=$R/.claude/tmp/cargo-target/live-lat-spike timeout 3600 cargo build --release -p spike-contention)`; run: `timeout 1800 $R/.claude/tmp/cargo-target/live-lat-spike/release/spike-contention --out $T/spike.jsonl` | produces the four modes; pick G1 or G2 by the rule in 6.2 |
| 1. Nemotron alone (H1) | `timeout 900 $BIN/ot-live-sim run --corpus $R/.claude/tmp/m1/ami_dev4.json --audio-root /mnt/nas/datasets/speech --seed 1 --sessions 1 --stagger-s 5 --engines nvidia_streaming --mint local --key $T/key --ws-url ws://127.0.0.1:18910/v1/live --frame-ms 20 --max-seconds 300 --out $T/ns-alone-1/run.jsonl`; scrape `/metrics` before and after; repeat with `--sessions 4` and `16` | **`live_tick_seconds{phase="process"}` p95 at or under 20 ms at 1 and 4 sessions, one mode only.** Two modes here falsify H1: go to 6.4 |
| 2. Nemotron + batch ASR only, + batch diarization, + g5 | `timeout 1500 $BIN/ot-engine-bench live-capacity --profile rtx3080ti-12g --operator-file $T/op.toml --mix <mix> --vram nvml:1 --engine-bin $T/ot-engine.sh --cell-arg=--mint --cell-arg=local --cell-arg=--key --cell-arg=$T/key --engines nvidia-streaming --max-sessions 1 --seconds 300 --runs 1 --out $T/ns-<mix>` with `<mix>` = `load_mix_g5.json` and a copy with `"diarize": false` | records which batch stage causes the slow mode; batch throughput over 0 in every cell |
| 3. Event-driven tick, lookahead 6 and 1 | step 1's command at `--sessions 1,4,16`, operator keys `[live.streaming] lookahead = 6` then `1`, `batch_window_ms = 40`; score with `python3 $W/scripts/bench/score_live_latency.py --run ... --out ... --hyp-dir ... --ref $R/benchmark/parity_refs/ami` and `score_asr_parity.py --hyp ... --ref $R/benchmark/parity_refs/ami --normalizer whisper` | first display (reference-anchored) p50 at or under 600 ms at lookahead 6 and 300 ms at lookahead 1, alone; WER recorded for both lookaheads and for `precision = "fp32"` at 1 session |
| 4. Parakeet and Whisper alone | same, `--engines parakeet` (`compare` exact then folded) and `--engines whisper` (frame threshold 25, 15; hop 1000, 500) | tables of first display, final, word-change rate, WER; no pass line, these choose defaults |
| 5. Capacity under g5, all three engines | `live-capacity` as in step 2 with `--engines nvidia-streaming,parakeet,whisper --max-sessions 64 --seconds 180 --runs 3 --write-tune $T/cap/live-capacity.toml` | a kept count of at least 1 for each engine with batch at or over 50 % of alone; the tune file written |
| 6. Long stream | one session, 60 minutes, VAD held in speech (concatenate AMI speech with pauses removed) | `phase="answer"` p95 in the last 10 minutes within 2x of the first 10; VRAM flat; 0 committed-word changes |
| 7. T15 with the product path | `.claude/tmp/m4/t15run.sh LB static` pattern on the integration stack (`./opentr.sh start dev --fresh <name> --gpu-device 1 ...`), 2 sessions + 60 batch files | compare with M-4: first word p95, batch share of alone |

Steps 5 and 7 are repeated after lane G merges; that second pass is the acceptance run. Proposed
acceptance lines for the 3080 Ti beside the g5 mix (owner to confirm; they replace the lookahead-1
figures now in the thresholds file):

| Row | Bound |
|---|---|
| streaming `process` p95 / p99 | 60 / 150 ms |
| streaming first display p50 / p95, lookahead 6 | 600 / 900 ms |
| streaming first display p50 / p95, lookahead 1 | 300 / 500 ms |
| Whisper AlignAtt first display p50, final p50 / p95 | 700 ms, 1.1 / 1.6 s |
| Parakeet final p50 / p95 | 1.7 / 3.0 s |
| live diar tick p95 | 100 ms |
| batch throughput | at least 50 % of alone |
| committed-word changes | 0 |

A6000 window, if given: steps 1, 3 and 5 with `--profile a6000-48g --vram nvml:<its index>`.

Results go to `.claude/work/` as one dated results file like the M-series; `$T` is deleted after.

### 6.9 Upstream or engine

| Change | Where | Why there |
|---|---|---|
| `Options::stream_priority` | cudakit (upstream) | every consumer opens its stream through it |
| `StreamingConfig::priority`; incremental token read (`Stream` tokens since n); chunked stream API for offline Parakeet | scriptrs (upstream) | model runtime and private stream state |
| Step hook in whole-file diarization; priority for a runtime | speakrs (upstream) | the pipeline loop is private |
| Parity tests at batch 9 / 17 / 32 and at FP16 on harder audio | scriptrs (upstream), with our NeMo dumps | proves their claim more widely |
| Event-driven tick, turn gate, pre-load, deadlines, metrics, word-end rule | engine | serving policy, not model code |
| Scorer, sim, capacity judge, thresholds | engine repo | ours |

Upstream patches follow the existing ledger (`engine/upstream/UPSTREAM_PRS.md`, `pins.toml`, held
until our end-to-end build passes).

---

## 7. Prior art

| System | What to borrow | Source |
|---|---|---|
| NeMo cache-aware streaming | batch of streams per step; per-lookahead chunk geometry; one model trained for several lookaheads | [doc] `examples/asr/asr_cache_aware_streaming/speech_to_text_cache_aware_streaming_infer.py`; Noroozi et al., arXiv 2312.17279 (abstract only read) |
| NeMo streaming for offline Parakeet | left / chunk / right context with carried decoder state; defaults 10 / 2 / 2 s | [doc] `examples/asr/asr_chunked_inference/rnnt/speech_to_text_streaming_infer_rnnt.py`; parakeet-tdt-0.6b-v3 card |
| Riva / Speech NIM | separate low-latency (chunk 0.16 s) and high-throughput (0.96 s) builds rather than one default; early and final end-of-utterance | [doc] NIM speech pipeline-configuration page; Riva ASR overview |
| Triton | `max_queue_delay` batching window; priority levels inside one model's queue; the rate limiter gives scheduling chances across models, never preemption | [doc] Triton batcher and model-configuration pages. The sequence batcher's Direct / Oldest text could not be fetched: do not cite it from here |
| sherpa-onnx | process a stream as soon as `IsReady`; stack ready streams' states into one encoder call (`DecodeStreams`); endpoint rules 2.4 s / 1.2 s / 20 s | [doc] `online-recognizer-transducer-impl.h`, `endpoint.h` |
| whisper_streaming | LocalAgreement-2, 1 s minimum chunk, 15 s segment trim, about 3.3 s latency reported | [doc] arXiv 2307.14743, `whisper_online.py` |
| SimulStreaming / AlignAtt | frame threshold 25 (0.5 s), early stop on the device, 30 s buffer | [doc] `simulstreaming_whisper.py`, README; arXiv 2305.11408 |
| WhisperLive, WhisperLiveKit | hard client cap (default 4); optional batching of client sessions into one GPU call; WhisperLiveKit defaults to AlignAtt | [doc] READMEs |
| Kyutai `moshi-server` (Rust, candle) | the one Rust streaming ASR server on GPU found: fixed batch slots, one model step for all streams per frame; 64 streams on an L40S, "400 streams" claimed on an H100 | [doc] `kyutai-labs/delayed-streams-modeling` README (claims, no benchmark detail) |

---

## 8. Standards that apply and how they are checked

| Rule | Applies to | Check |
|---|---|---|
| Rust: no `unwrap` outside tests, bounded channels, blocking work off tokio workers, timeouts | lanes S, G, W | `engine-clippy` hook; S4 and S5 are these rules |
| Never hand-roll what a library does | quantiles use `hdrhistogram`; batching window follows Triton's semantics | review question at merge |
| One implementation per job | P2 deletes re-decode for Parakeet if it replaces it; M3 deletes unfed gate rows | review |
| Tests that can fail | every lane step lists its red-first test; M5 has numeric regression targets | watched failing before the fix |
| Python: ruff, mypy, pytest in the venv | M5 | `scripts/dev/safe-precommit.sh run --files scripts/bench/score_live_latency.py <test>` |
| Upstream ledger | G1, G2, P2 | `cargo xtask upstream check --offline --local` |
| One GPU wave, not per lane | 6.8 | coordinator |

## 9. Open points

1. The 5.6 s attention context is in encoder frames (70 x 80 ms); whether live accuracy at a stream
   restart suffers on AMI is unmeasured (3.2).
2. Whether live diarization can be switched off per session for step 1 was not found in the
   protocol; if not, step 1 compares against the diar tick histogram instead.
3. Kernel counts per chunk are estimates from the source.
4. `cudaFree` stalls during open sessions (section 2) are documented behaviour but unmeasured here.
5. The acceptance bounds in 6.8 are proposals.
6. Scratch written by this review: `.claude/tmp/live-review/` in the main checkout (three small
   analysis scripts; `flips.py` holds one invalid statistic, its "changed or withdrawn" line, which
   is not used above). Delete the folder once M5 reproduces the numbers.
