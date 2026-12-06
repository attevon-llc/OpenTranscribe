# v0.8.0: native Whisper as a registry model, and batch-invariant decoding

Status: **plan, not implemented** (2026-12-06, branch `v080/whisper-loader-design`, cut from
`release/v0.8.0` at `ae7067a40`). Two open tracker items in `docs/design/v080_tracker.md`
(the WN row: "encoder graphs per batch class, determinism across group counts"; and the
`defaults.toml` note "loading on first use and eviction are LN-C5's"). The plan has two lanes
with no file overlap, so they can run in parallel: **WL-A**, the loader, and **WL-B**, batch
invariance. A fresh lane executes its section (§6 or §7) plus §1, §2 and §9 to §12.

## 0. Decisions in one screen

| # | Decision | Section |
|---|---|---|
| D1 | Whisper becomes a `ModelLoader` through a **long-lived per-card device thread that owns every CUDA object** (actor pattern). The registry and the runner talk to it over a `Send + Sync` command link. ot-whisper's borrowed-frame types stay as they are. The other option, making the state `Send + Sync`, is rejected (§3). | §3, §6 |
| D2 | Whisper's registry lease covers **everything that stays resident**: the weights, both lanes, the encoder scratch and the device log-mel scratch. The lanes are sub-leased inside it, so eviction makes room for the whole model, not only its weights. `workspace_bytes() = 0`. | §6.4 |
| D3 | **Contract BI-1.** On one card, one engine build, one cuBLASLt library and one tune file, a window's result is a pure function of (audio, options, model). The result means its tokens, scores, segments, word times and LID probabilities. Its batch neighbours, batch size, lane span, group slot, refill order, arena or host featurisation, and the number and class of concurrent jobs do not change it. This is checked **bit for bit**. Across cards, library versions and tune files, only the existing tolerance gates apply. | §4 |
| D4 | Mechanism: **one cuBLASLt algorithm per product key** `(site, n, k, operands, output)`, used for every row count `m` the site can present. A fixed algorithm fixes the tile, the stages and the split-K count, and with them each output element's summation order whatever `m` is. The kernels the repo writes itself are probed, and only the ones a probe shows to vary are changed. | §7 |
| D5 | Fallback ladder if D4 fails its probe or its cost budget: wider candidate search; then cuBLASLt's experimental `CUBLASLT_MATMUL_DESC_BATCH_INVARIANCE_FLAGS` through a cudakit patch; then our own skinny GEMM for the decoder rows; then the owner. | §7.6 |

**Needs the owner (OD-1 only):** the cost ceiling for D3/D4. The proposal is that bit-identity
is always on, with no "fast, non-invariant" mode, as long as it costs **≤ 3 %** of throughput
(§11). Above that, the owner chooses: accept the cost, or ship invariance as a mode (vLLM and
SGLang ship it as a flag). Nothing else here needs the owner.

## 1. Read first (with intent)

- `engine/crates/ot-engine-gpu/src/registry.rs` covers the `LoadedModel` trait (`:66`, `Send + Sync + 'static`), the `ModelLoader` trait (`:85`) and `acquire`. `acquire` drops the lock before `loader.load` (`:496-498`). `registry/policy.rs:2,229-238`: **`loader.unload` runs with the registry lock held.**
- `engine/crates/ot-engine-gpu/src/runner.rs`: `spawn_continuous`, the `Continuous` trait and `run_continuous`. The runner's state lock is dropped before every `admit` and `step`.
- `engine/crates/ot-engine-asr/src/whisper/native/{mod.rs,device.rs,exec.rs,engine.rs,feed.rs}` is today's backend. Its runner thread builds the frame (`device.rs:352` `run_cuda_in`) and leases the weights straight from the governor (`device.rs:304-325`), outside the registry.
- These are the registry loaders to copy: `engine/crates/ot-engine-asr/src/parakeet/{backend.rs:52,exec.rs:190-240}` and `engine/crates/ot-engine-text/src/native/encoder.rs:146-180,450-465`. The test models are `engine/crates/ot-engine-gpu/tests/registry.rs` and `engine/crates/ot-whisper/tests/residency.rs:236-330`, which already models Whisper as a registry loader with fakes.
- `engine/crates/ot-whisper/src/{cuda/model.rs:21-22,cuda/lane.rs:59-61,cuda/tune.rs:58-85,cuda/gemm.rs,tune.rs,mel/device.rs:60,94,224,encoder.rs,kernels/dec/cross.rs:20-21}`.
- `docs/design/v080_opt_wn_native_whisper_plan.md` §3.2 (the determinism rows), §5.10 (LN-C5) and WN-9 (persisted algorithms). Also `docs/design/v080_opt_wave2_plan.md` §3.2 (registry rules) and §5.3 (runner).
- The evidence: `benchmark/results/v080/baseline3/ln-d-engine-630d0065f-r2/identity.json` (main checkout, not tracked). Solo and concurrent results differ on all three files: Karpathy text differs (6,072 of 14,968 words moved, up to 3.02 s), and AMI ES2004a and IS1009a have identical text but 8 and 1 words moved by 40 ms.

**External sources (cite these in commit bodies and module docs):**

- CUDA Runtime API, "Graph object thread safety" (<https://docs.nvidia.com/cuda/cuda-runtime-api/graphs-thread-safety.html>). Graph objects are not internally synchronised, every call on one graph must be serialised externally, and that includes calls that look read-only.
- CUDA Programming Guide §4.2 "CUDA Graphs" (<https://docs.nvidia.com/cuda/cuda-programming-guide/04-special-topics/cuda-graphs.html>). Graph launches queue on a stream and can be relaunched repeatedly.
- cudakit 0.3.0 `src/graph.rs:19-26`: `Graph` is `Send` but not `Sync`, because "CUDA forbids using one executable graph from two threads at once". `src/matmul.rs:1-10`: "a fixed algorithm also fixes the numerics, since split-K and tile choices change the summation order".
- tokio `spawn_blocking` (<https://docs.rs/tokio/latest/tokio/task/fn.spawn_blocking.html>). It is for "bounded blocking work". Work that runs "indefinitely or for extended periods (for example, background workers or persistent processing loops)" should "prefer a dedicated thread created with `thread::spawn`".
- Thinking Machines, "Defeating Nondeterminism in LLM Inference" (<https://thinkingmachines.ai/blog/defeating-nondeterminism-in-llm-inference/>). Batch invariance is the root cause; the fixes are reductions kept per row, "one kernel configuration for all shapes" for matmul (split-K, stream-K, tile and instruction choice all change the order), and a fixed split *size* for split-KV attention. Their batch-invariant matmul runs at about 20 % below cuBLAS, and vLLM end to end took 26 s by default, 55 s invariant and 42 s with a better attention kernel. Library: <https://github.com/thinking-machines-lab/batch_invariant_ops>.
- vLLM batch invariance (<https://docs.vllm.ai/en/latest/features/batch_invariance.html>): `VLLM_BATCH_INVARIANT=1`, beta, compute capability ≥ 8.0, keeps CUDA graphs.
- SGLang deterministic inference (<https://lmsys.org/blog/2025-09-22-sglang-deterministic/>): `--enable-deterministic-inference`, fixed split-KV size per attention backend, CUDA graphs kept, about 34 % average slowdown, mostly from attention.
- cuBLAS §2.1.4 "Results reproducibility" and §2.1.10 "GEMM algorithms numerical behavior" (<https://docs.nvidia.com/cuda/cublas/index.html>). A given toolkit version is bit-reproducible run to run on one architecture and SM count, but not across versions. Split-K partial sums are "summed deterministically". The cuBLASLt chapter has "Experimental: Batch Invariance" (`cublasLtMatmulBatchInvarianceFlags_t`, descriptor attribute `CUBLASLT_MATMUL_DESC_BATCH_INVARIANCE_FLAGS`, process-wide `CUBLAS_BATCH_INVARIANCE_FLAGS`). It disables split-K and restricts the algorithms, at some cost in speed. The pinned `cudakit-cudarc-0.19.10` already binds the enum (`src/cublaslt/sys/mod.rs:396-403`, attribute 41), but cudakit 0.3.0 does not set it.
- Corroboration that invariance must be **probed, not assumed**: vLLM issue #55131 (<https://github.com/vllm-project/vllm/issues/55131>) reports that the batch-invariant matmul was not batch-invariant on SM90.

## 2. What is true today (verified in code)

1. **Every other model is in the registry. Whisper is not.** `NativeWhisper::start` (`mod.rs:184`) spawns one continuous runner whose setup closure builds the CUDA runtime, the `DeviceModel<'r>` and two `CudaLane<'m,'r>` in its own stack frame. It drives them until shutdown. The weights lease comes straight from the governor (`device.rs:309`) and the lane parts from `GovernorLeases` (`engine.rs:89`). As a result Whisper never shows as `ModelState::Ready` in the registry, is never evicted, ignores `registry.load_order` and the eviction class, and `residency = "lazy"` changes nothing: it always loads at start (`defaults.toml` says so).
2. **The real obstacle is lifetime and `Sync`, not `Send`.** cudakit's `Graph` *is* `Send`, and the cudarc driver objects are `Send + Sync`. What cannot go behind `Arc<dyn LoadedModel: Send + Sync + 'static>` is:
   - (a) the borrowed frame: `DeviceModel<'r>` holds `&'r WhisperRuntime` (`cuda/model.rs:22`) and `CudaLane<'m,'r>` holds `&'m DeviceModel` (`cuda/lane.rs:64`), so nothing is `'static`;
   - (b) `Graph: !Sync`, together with the CUDA rule that one graph is used by one thread at a time;
   - (c) the graph safety contract: every buffer a graph touched stays allocated at its address while the graph lives, and is used only on its stream.
3. **The registry already supports a blocking loader on any thread except the one that loads.** `load` runs on the caller of `acquire` with the lock released. `unload` runs on whichever thread evicts (another model's runner, the text reaper's `evict_idle`, a startup thread) **with the lock held**, and only when `work == 0`.
4. **Continuous refill and class priority already exist.** `BatcherCore` over `ClassQueue` orders by class (live, interactive, bulk, backfill), backfill share and fairness. `run_continuous` admits into freed rows at check boundaries. `Gate::live_open` caps batches. WL-A must keep all of this, not rebuild it.
5. **Batch variance sources** (§7.1 has the audit): every cuBLASLt product picks its plan per full `Matmul` spec, *including the row count* (`cuda/tune.rs:58-85`; `mel/device.rs:224` per batch, heuristic first). The kernels the repo writes itself reduce per row, per window or with a fixed chunk size (`kernels/dec/cross.rs:21` `CHUNK = 64`), so they are expected to be invariant, but no probe has checked them.

## 3. D1: actor thread, compared with the alternatives

| | A. Device thread owns the frame (chosen) | B. Make the resident state `Send + Sync + 'static` | C. Two-phase load in the registry |
|---|---|---|---|
| Shape | One long-lived OS thread per card per Whisper model (`ot-whisper-device`). It builds and drops the frame on `Load`/`Unload` commands and runs `Admit`/`Step` for the runner. The registry and runner hold a `Send + Sync` `DeviceLink` (std `mpsc`). | Refactor `DeviceModel`/`CudaLane`/`DeviceMel`/`CudaFeatures` to own `Arc`s (no lifetimes), wrap the resident in `Mutex`, and `load` builds it on the runner thread. This is the precedent `ot-encoder::device::CudaEncoder` set (`Mutex<GraphSlots<Graph>>`). | Split `acquire` into `begin_load → LoadTicket::{ready, fail}` so the runner thread can build in its own frame. |
| ot-whisper churn | **none** | large: every CUDA type, GPU test and bench touched in the crate that just reached parity (WER 0.1003) | none |
| Thread affinity | every CUDA call, capture, free and graph destroy happens on one thread, by construction | frees and graph destroys run on whichever thread evicts. cudarc's `CudaSlice::drop` only records errors (`record_err`), so a missing current context leaks silently | same as A |
| Registry change | none (`ModelLoader` as is) | none | a second load protocol, plus a `ModelLoader::load` that is a lie for one model |
| Hot-path cost | one RPC per `admit`/`step`: two futex hand-offs, tens of µs, against a `step` of `steps_per_check` (8) decode steps plus a host check, which is milliseconds | one uncontended mutex per step | none |

**Why A:** the CUDA Runtime API requires external serialisation of graph objects, and the cleanest way to serialise is to have a single owner. A also keeps the graph safety contract (fixed buffers outlive their graphs) as a stack-frame fact rather than a documented invariant. Tokio's docs send persistent loops to a dedicated `thread::spawn`, not to the blocking pool. B is a sound pattern for the stateless-per-call text encoder. Whisper is different: its lane holds in-flight decode state across thousands of calls, and B would put a numerics-neutral but large refactor on the critical WN path for a few µs per step. C adds a second load protocol to the shared registry for one model. A is measured against a budget (§11). If the RPC overhead ever matters, B stays open as a later optimisation behind the same `ModelLoader` adapter.

## 4. D3: what must be identical

| Level | Requirement | Gate |
|---|---|---|
| Window (tokens, scores, per-token probs, segment bounds, word starts and ends, LID scores) | bit-identical whatever the batch neighbours, encoder batch size, mel batch, lane span (1, 2, 4, 8 groups), group slot, refill order, arena or host featurisation, and concurrent job count and class | GPU probes (§7.4) and `ot-whisper-bench determinism --device cuda` (100 %) |
| File (`JobResult` transcript part) | byte-identical between solo and concurrent on baseline-3 (Karpathy full, AMI ES2004a, IS1009a) | `engine_baseline3.py` identity gate (all three `identical: true`) |
| Run to run | bit-identical with the same tune file | existing `wn.determinism.run_to_run_identity = 1.0` |
| Across cards (3080 Ti / A6000), cuBLASLt versions, tune-file regeneration, host versus CUDA | **not** bit-identical: different SM counts and libraries offer different algorithms (cuBLAS §2.1.4) | the existing tolerance gates: `wn.*` WER ≤ fw + 0.3 pp, token identity, word timing |

Diarization and the rest of the pipeline are outside this plan. Language detection is inside it: it runs on the same model and products.

## 5. Lanes

| Lane | Branch / worktree | Crates touched | Agent | Depends on |
|---|---|---|---|---|
| **WL-A** loader | `v080/wl-a-whisper-registry` at `.claude/worktrees/wl-a` | `ot-engine-gpu` (one helper), `ot-engine-asr` (native whisper), `ot-engine-text` and `ot-engine-asr/parakeet` (migrating to the helper), `ot-engine-server` (wiring), `engine/config/defaults.toml` | sonnet / high (the tracker policy names the engine scheduler as opus / high; the coordinator decides) | — |
| **WL-B** batch invariance | `v080/wl-b-batch-invariance` at `.claude/worktrees/wl-b` | `ot-whisper` (tune, cuda, mel, tests), `ot-whisper-bench`, `scripts/wn_oracle/engine_baseline3.py`, `backend/tests/unit/test_wn_engine_baseline3.py`, `docs/benchmark-corpus/parity_thresholds.json` | sonnet / high; any kernel fix (B3) opus / high | — (its GPU legs are run by the coordinator) |

The lanes share no file. Merge either one first: WL-B does not touch `ot-engine-asr`, and WL-A does not touch numerics.

## 6. WL-A: Whisper as a registry `ModelLoader`

### 6.1 Threads and ownership

```text
 tokio workers ──submit()──► Feed / RunnerHandle (never blocks; per-job WorkGuard taken here)
                                   │
              R: ot-model-whisper  ▼  (ModelRunner::spawn_continuous, unchanged runner)
                 Proxy: Continuous ──acquire_waiting()──► ModelRegistry ──load()──┐
                    │  admit/step RPC                                             │
                    ▼                                                             ▼
              D: ot-whisper-device  ◄──────── DeviceLink (Send+Sync) ◄── WhisperLoader
                 owns: WhisperRuntime, DeviceModel, CudaLane×2, DeviceMel, Exec
 evictor (another runner / text reaper, registry lock held) ──unload()──► DeviceLink ─► D
```

- **R** (runner thread) owns the batcher loop (unchanged `run_continuous`) and the `Proxy`. It is the only thread that calls `acquire` for Whisper after start-up, and it holds a `ModelHandle` while work is in flight.
- **D** (device thread) is spawned once in `NativeWhisper::start` and joined in `shutdown`. It runs commands one at a time in arrival order. **D never takes a WorkGuard or a ModelHandle and never calls the registry.** It only *drops* `Work`/`JobPlan` values, whose guards keep `work > 0` for as long as they live.
- **Deadlock freedom.** `unload` holds the registry lock and waits for D. D could block on that lock only by dropping a `WorkGuard`. While any guard is alive, `work > 0`, and the registry never unloads a model with work (`policy.rs` `is_idle_lazy`). So no cycle exists. R never holds the runner state lock during an RPC (`run_continuous` drops `st` before `admit`/`step`), and D's `feed.pump()` takes only that lock. This argument goes into `resident.rs` module docs, and test 6 in §6.6 exercises it.

### 6.2 Types and signatures (exact)

New file `engine/crates/ot-engine-asr/src/whisper/native/resident.rs` (≤ 300 lines):

```rust
/// What D runs. Each carries its own one-shot reply channel (`sync_channel(1)`).
pub(crate) enum Command {
    Load { budget: u64, reply: SyncSender<Result<(), LoadError>> },
    Admit { batch: Batch<Work, Kind>, reply: SyncSender<Result<Reply, LinkError>> },
    Step { reply: SyncSender<Result<Reply, LinkError>> },
    Unload { reply: SyncSender<()> },
    Stop,
}

/// D's answer to Admit and Step.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Reply { pub busy: bool, pub room: u32 }

#[derive(Debug, Clone, thiserror::Error)]
pub(crate) enum LinkError {
    #[error("the Whisper device thread did not answer within {0:?}")] Timeout(Duration),
    #[error("the Whisper device thread is gone")] Gone,
    #[error("the model is not resident")] NotResident,
    #[error("the Whisper device is broken: {0}")] Broken(String),
}

/// The Send + Sync handle on D (std mpsc `SyncSender` is `Sync`).
pub(crate) struct DeviceLink { tx: SyncSender<Command> }
impl DeviceLink {
    pub(crate) fn spawn(setup: Setup) -> std::io::Result<(Arc<Self>, JoinHandle<()>)>;
    pub(crate) fn load(&self, budget: u64, timeout: Duration) -> Result<(), LoadError>;
    pub(crate) fn admit(&self, batch: Batch<Work, Kind>, timeout: Duration) -> Result<Reply, LinkError>;
    pub(crate) fn step(&self, timeout: Duration) -> Result<Reply, LinkError>;
    pub(crate) fn unload(&self, timeout: Duration) -> Result<(), LinkError>;
    pub(crate) fn stop(&self);
}

/// The registry's adapter.
pub(crate) struct WhisperLoader { link: Arc<DeviceLink>, resident_bytes: u64, generation: AtomicU64 }
impl ModelLoader for WhisperLoader {
    fn weights_bytes(&self) -> u64 { self.resident_bytes }          // D2: everything resident
    fn workspace_bytes(&self, _class: u32) -> u64 { 0 }             // lanes are sub-leased (6.4)
    fn load(&self, weights: &Lease) -> Result<Arc<dyn LoadedModel>, LoadError>; // link.load(weights.bytes(), LOAD_TIMEOUT)
    fn unload(&self, model: Arc<dyn LoadedModel>);                  // link.unload(UNLOAD_TIMEOUT); on error: on_fault + error log
}

/// The registry's token for one residency.
pub(crate) struct LoadedWhisper { pub generation: u64 }
impl LoadedModel for LoadedWhisper { fn as_any(&self) -> &dyn Any { self } }
```

New file `engine/crates/ot-engine-asr/src/whisper/native/proxy.rs` (≤ 250 lines):

```rust
pub(crate) enum Residence {
    /// The card's registry decides when the model is on the card.
    Registry { registry: ModelRegistry, id: ModelId },
    /// Loaded once at start, until shutdown: the host lane, or no card.
    Fixed,
}
pub(crate) struct Proxy {
    residence: Residence,
    link: Arc<DeviceLink>,
    handle: Option<ModelHandle>,   // held while anything is in flight (Registry only)
    room: u32,                     // last Reply.room; `groups` while absent
    groups: u32,
    on_fault: Arc<dyn Fn(&str) + Send + Sync>,
}
impl Continuous<Work, Kind> for Proxy {
    fn room(&self) -> u32;          // groups when absent so a batch forms and triggers the load
    fn admit(&mut self, batch: Batch<Work, Kind>);  // ensure_resident(oldest queued) else exec::reject(batch, err); then link.admit
    fn step(&mut self) -> bool;     // link.step; on !busy drop `handle` (work count falls; eviction possible)
}
```

Changes to existing files:

- **`ot-engine-gpu/src/registry.rs`, commit A0.** Add `pub fn acquire_waiting(&self, id: &ModelId, waiting_since: Instant, poll_cap: Duration) -> Result<ModelHandle, RegistryError>`. It retries `Wait` after `retry_after.min(poll_cap)` until it gets `Ok` or another error (`ResourceExhausted` ends it). In the same commit, replace the two existing copies of this loop: `parakeet/exec.rs` `Executor::acquire` and `ot-engine-text/src/native/encoder.rs:455-465`. Whisper is the third caller, so a third copy is not allowed.
- **`exec.rs`.** Add `pub(crate) fn reject(batch: Batch<Work, Kind>, error: &AsrError)`, which fails each `Work` without a device (transcribe: the job sink's failure outcome; detect: `reply.send(Err)`). Reuse the existing failure helpers. `JobPlan` gains `_work: Option<WorkGuard>` (`None` for `Residence::Fixed`), and `Work::Detect` gains the same. Guards are taken in `NativeWhisper::queue`/`queue_job` on the submitting thread, which never blocks: `registry.work()` is a short lock.
- **`device.rs`.** `run`/`run_cuda`/`run_cuda_in`/`run_host`/`drive` become D's `serve_resident(setup, rx, budget) -> Exit` and its helpers. It builds the frame exactly as today, minus the weights lease and the `ready` channel, replies `Load` OK, then serves `Admit` (`exec.admit`, reply `{busy: !lane idle, room: exec.room()}`) and `Step` (`exec.step()`, reply), wrapping each in `catch_unwind` (a panic replies `Broken` and calls `on_fault`). On `Unload`/`Stop` it runs `model.save_tuning()`, returns, drops the frame, and only *then* replies `Unloaded`. `Budget.governor` is **deleted**, and `Setup.ready` is deleted.
- **`engine.rs`.** Delete `GovernorLeases`. Add `CoveredLeases { left: Mutex<u64> }`, which implements `ot_whisper::residency::Leases` with `Lease = Covered`, a token that returns its bytes on drop. It grants parts out of the registry's resident lease and refuses past it. That refusal triggers the existing half-`G` retry of `lease_lane`. `Unbudgeted` stays for `Residence::Fixed`.
- **`mod.rs`.** `NativeConfig` gains `pub residence: NativeResidence`:
  ```rust
  pub enum NativeResidence {
      /// Register with the card's registry. Pinned loads now; lazy loads on the first batch.
      Registry { registry: ModelRegistry, residency: Residency, class: Class },
      /// Load now and keep until shutdown (host lane, or an engine without a card).
      Fixed,
  }
  ```
  `start` spawns D, then registers `ModelSpec { id, residency, loader: WhisperLoader }` with `register_as(spec, class)`, then spawns R with `setup = move |driver| driver.drive(&mut proxy)`. Pinned or Fixed: load now through `registry.acquire_waiting` (Registry) or `link.load` (Fixed), bounded by `LOAD_TIMEOUT`. A lazy model is registered `Absent`, and `start` returns once the files have verified (`ModelWeights::open`, as today). `shutdown`: runner shutdown (drains), then `link.stop()`, then join D bounded by the same timeout. A timeout is reported, never killed.
- **`resident_bytes`.** In `ot_whisper::residency`, add `pub fn resident_bytes(dims: &Dims, decode: &LaneShape, detect: &LaneShape, device_input: bool, mel_batch: usize) -> u64` = `weights_bytes(dims)` + both `LaneFootprint::of(...).total()` + the device log-mel scratch. This is the one `ot-whisper` addition WL-A makes. It is pure, unit-tested on the turbo dims beside the existing `residency.rs` tests, and touches no numerics. If `DeviceMel` has no byte count, add `DeviceMel::scratch_bytes(n_mels, batch)`.
- **`ot-engine-server/src/asr/load.rs`.** Delete `Budget.governor`. On CUDA pass `NativeResidence::Registry { registry: card.registry.clone(), residency: residency(m.residency), class: Class::Interactive }`; on the CPU device, `Fixed`. Whisper serves the interactive and bulk paths and is evicted after backfill and bulk models (`policy.rs` `eviction_rank`). Check whether `load_from_config` runs on a tokio worker. If it does, wrap the pinned load in `tokio::task::spawn_blocking` (bounded, finishes). If it runs on the start-up thread, leave it.
- **`engine/config/defaults.toml`.** Replace the comment "The native backend loads at start either way (loading on first use and eviction are LN-C5's)" with the new behaviour: lazy loads on first use and can be evicted (including by `text.idle_evict_s`, since the reaper calls `registry.evict_idle`). No new key.

Timeouts are constants in `resident.rs`: `LOAD_TIMEOUT` (moved from `mod.rs`, 600 s), `STEP_TIMEOUT = 120 s`, `UNLOAD_TIMEOUT = 60 s`, `ADMIT_TIMEOUT = 120 s`, `LOAD_POLL = 250 ms`. Every wait is bounded. A timeout trips `on_fault` (the engine's fault latch), so it is never silently ignored.

### 6.3 Lifecycle

| Event | R | D | Registry |
|---|---|---|---|
| start, pinned | — | `Load`: build, capture, reply OK | `Ready`, resident lease held |
| start, lazy | — | idle | `Absent` |
| first batch (lazy) | `acquire_waiting(waiting_since = oldest item)` → `load()` → `link.load` | builds frame | `Loading`, then `Ready`; `load_time` measured around the whole build |
| busy | holds `ModelHandle`; RPC `admit`/`step` | runs `Exec` | `work ≥ 1` |
| idle | `step` → `busy=false` → drop handle | idle | `work = 0` once queued jobs finish |
| another model needs room / `evict_idle` | — | `Unload`: save tuning, drop frame, reply | `unload` returns, leases dropped, `Absent` |
| next job | `acquire_waiting` → reload (new generation) | builds again | `Ready` |
| shutdown | runner drains | `Stop`: drop frame, exit | entry left `Ready` at process end (documented; the registry has no deregister) |

Class priority (live > interactive / bulk > backfill) comes from the runner's `ClassQueue`, unchanged. Continuous refill comes from `Exec`/`WhisperLane`, unchanged and running on D. The async runtime is never blocked: `submit` only queues and takes a guard, and every blocking call is on R, D, an evictor runner thread or `spawn_blocking` (LID, as today in `ot-engine-server/src/asr/recognise.rs:39`).

### 6.4 Memory accounting (D2)

The registry's lease of `resident_bytes` makes `weights_with_room` evict other lazy models for the **whole** resident footprint before the build starts. Inside the build, `lease_lane(&CoveredLeases)` takes the lane parts out of that lease. A real allocation OOM still retries once at half `G` (the existing `lease_lane` rule). `run_unit` is not used, because the lanes are not elastic: their buffers are fixed for as long as their captured graphs live (cudakit `Gpu::capture` safety contract). The DevicePcm arena stays separate (`gpu.pcm_arena_mb`, already reserved in `VramBudget`).

### 6.5 WL-A commits (in order; each one compiles, passes hooks on its touched files and runs its targeted tests)

1. **A0** `refactor(engine): add a waiting acquire to the model registry`. Covers the helper, its test in `ot-engine-gpu/tests/registry.rs`, and the Parakeet and text-encoder migrations.
2. **A1** `refactor(engine): run native Whisper on a device thread behind a command link`. Adds `resident.rs` (DeviceLink, Command; no loader yet), `proxy.rs` with `Residence::Fixed` only, and the `device.rs` restructure. **No behaviour change**: everything still loads at start.
3. **A2** `feat(engine): load native Whisper through the card's model registry`. Adds WhisperLoader, LoadedWhisper, `Residence::Registry`, the guards, `CoveredLeases`, `resident_bytes`, the deletion of `GovernorLeases` and `Budget.governor`, the server wiring, the `defaults.toml` comment, and the tests of §6.6.

### 6.6 WL-A tests (CPU, host lane, fake governor; red first)

New `engine/crates/ot-engine-asr/tests/native_registry.rs` uses the synthetic Whisper of `tests/native_host.rs`, `ot-engine-gpu` `test-support` (`FakeProbe`, `ManualClock`, `EvictingGovernor`) and a second fake loader as a diarization stand-in, as `ot-whisper/tests/residency.rs` does:

1. **Lazy load once, shared.** After `start` with lazy residency, `registry.state(&id) == Some(Absent)`. Two jobs submitted together end with exactly one load (loader generation 1), `Ready`, and each job's results equal its solo results.
2. **Evicted when idle and needed.** After the jobs finish and the clock passes `min_residency`, an acquire of the stand-in that needs the room evicts Whisper. The test checks `Absent`, that the governor snapshot holds no Whisper lease, and that D's frame drop counter is 1. A new job reloads (generation 2) and equals solo.
3. **Never evicted with work.** With a job queued, or with windows in flight, the stand-in's acquire gets `Wait`, then `ResourceExhausted`, and Whisper stays `Ready`.
4. **Eviction order by class.** With Whisper `Interactive` and an idle backfill-class stand-in, the backfill model goes first.
5. **Load failure leaves nothing.** A model dir corrupted after register (or an injected D build failure) produces `LoadError`. The test checks that the governor holds no lease, the job's windows fail `ModelMissing` with no hang, and the next attempt loads normally.
6. **No deadlock under churn.** For 200 rounds, jobs submit and finish while a second thread loops `acquire_waiting` and `evict_idle(0)` on the stand-in under pressure. Every wait is bounded by `recv_timeout`, and any timeout fails the test.
7. **Busy, not hang.** Room that is never freed produces windows failing `AsrError::Busy { retry_after_ms }` after `admission.load_wait_s`.
8. **The async runtime is not blocked.** On a `current_thread` runtime, `submit` returns within 50 ms while a load is in progress (the loader is gated by a test barrier).
9. **Class priority survives the proxy.** With the lane full of backfill windows and one interactive window queued behind more backfill windows, the interactive window is admitted at the next freed row.
10. `resident.rs` unit tests: commands run in order; `Timeout` is returned and `on_fault` called when D stalls (test hook); a panic inside a command replies `Broken` and later commands get `Broken`; `stop` ends D within the bound.

**Red proof.** Run tests 1 to 4 against the A1 tree. They fail there, because `registry.state(&id)` is `None` (Whisper is not registered). Record the failing output in the A2 commit body. Rewrite `tests/native_leases.rs` for `CoveredLeases` (grant until covered, refuse past, return on drop), and watch it fail against a stub that never refuses.

Commands, from the lane's worktree:
```bash
cargo test --locked --manifest-path engine/Cargo.toml -p ot-engine-gpu --test registry
cargo test --locked --manifest-path engine/Cargo.toml -p ot-engine-asr --features native \
  --test native_registry --test native_host --test native_leases --test parakeet_backend
cargo test --locked --manifest-path engine/Cargo.toml -p ot-engine-text native
cargo test --locked --manifest-path engine/Cargo.toml -p ot-engine-server --features native-whisper asr
PRE_COMMIT_HOME=$PWD/.claude/tmp/pc-home scripts/safe-precommit.sh run --files <touched paths>
```

**Pending wave legs (coordinator, GPU 1):** A-1 and A-2 (§9).

## 7. WL-B: batch-invariant decoding

### 7.1 Audit: where the per-row result can depend on the batch

| Op (where) | Reduction | Batch-dependent? | Action |
|---|---|---|---|
| Device log-mel DFT, FP32 cuBLASLt (`mel/device.rs:224`, `rows = batch × frames`) | cuBLASLt algorithm chosen per row count (own `MatmulCache`, heuristic first) | **yes** | site `Mel` in §7.2 |
| Encoder conv1, conv2, qkv, out, fc1, fc2, xkv (`cuda/gemm.rs` `linear`, `rows = windows × 1500/3000`) | algorithm per full spec incl. rows (`cuda/tune.rs:58-85`) | **yes** | site `Encoder` |
| Decoder qkv, out, xq, xout, fc1, fc2 (`cuda/decoder.rs:253-298`, `rows = span rows`) | same | **yes** | site `Decoder` |
| Logits FP32 (`cuda/decoder.rs:307` `linear_f32`) | same | **yes** | site `Logits` |
| `wenc_layernorm`, `wenc_add_layernorm` (`kernels/enc.rs:32,286-344`) | one 128-thread block per row | no, by construction | probe only |
| `wattn_enc_flash_f16` (`kernels/attn.rs:114-139`) | per window, head and query tile; keys in fixed tiles | expected no | probe |
| `wdec_self_attn` (`kernels/dec/attn.rs:66`) | per row | expected no | probe |
| `wdec_cross_*` (`kernels/dec/cross.rs:20-21,234,348`) | fixed **chunk size** of 64 frames, combine per row (Thinking Machines' fixed split-size rule) | no, by construction | probe only |
| search, `wsearch_token_prob`, `walign_*` | per group or row | expected no | probe |
| im2col, GELU, add_pos, embed, kv_write | element-wise | no | — |
| Featurisation: arena PCM pages versus host upload (`native/device.rs:177-210`, which falls back to the host when the arena has no room, more likely under concurrency) | different input path | **unknown** | probe; fix if it differs |
| `wdec_gemv_*` | not on the CUDA decode path (only the kernel leg) | n/a | — |

### 7.2 Mechanism (D4)

- **Product key.** In `ot-whisper/src/tune.rs`, add
  ```rust
  #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
  pub enum Site { Mel, Encoder, Decoder, Logits }
  #[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
  pub struct ProductKey { pub site: Site, pub outputs: usize, pub inputs: usize, pub operands: String, pub output: String }
  ```
  The key never holds the row count. The operand and output types are stored as cudakit's `Debug` names, or as a small mirror enum if cudakit's types do not derive serde.
- **Tune file v2.** `SCHEMA = "ot-whisper-tune/v2"`. Entries are `ProductKey → MatmulAlgo`. A v1 file is ignored as a schema mismatch and rewritten (`Origin` already has the "ignored and replaced" case). No compatibility shim: v1 entries are keyed per row count and cannot express D4.
- **`TunedPlans::plan(&self, gpu, site: Site, spec: Matmul)`** (`cuda/tune.rs`). The algorithm for `key(site, spec)` is resolved once, then `gpu.matmul_plan_with(spec, algo)` is called for each new row count and kept in the `MatmulCache`. If cuBLASLt rejects the algorithm at a row count, that is a **hard `DeviceError`**. Never fall back to another algorithm, because a fallback would silently break BI-1.
- **Resolution.** If the stored algorithm is accepted at every row count in the site's set, use it. Otherwise select one with a pure function in `tune.rs`, testable on the CPU:
  ```rust
  pub fn choose_invariant(per_rows: &[(usize, Vec<Option<f32>>)], ranks: &[MatmulAlgo], dominant: usize, margin: f32) -> Option<usize>
  ```
  - Candidates are the union of `gpu.matmul_candidates(spec_at(m), Tuning.candidates)` for the site's smallest and largest row counts.
  - A candidate survives only if `matmul_plan_with` accepts it at **every** row count in the set.
  - The default is the first survivor in heuristic order at the **dominant** row count.
  - With tuning on, a survivor replaces it only if it is ≥ `margin` (1.05) faster at the dominant row count. Timings come from `gpu.tune_matmul(spec_at(dominant), tuning)` → `TuneReport.timings`.
  - No survivor means a load error naming the key.
  - The dominant row count is the encoder at `lane.groups` windows, the decoder and logits at the full lane (`groups × width` rows plus replay rows), and the mel at `lane.groups` windows.
- **Row sets.** Add `pub fn row_sets(dims, decode: &LaneShape, detect: &LaneShape, max_encode_batch: usize) -> RowSets` in a new `ot-whisper/src/cuda/rows.rs`. It enumerates every row count each site can present: every encoder and mel batch 1..=max, every decoder span of both lanes (the LID lane is a call site of the same keys). `DeviceModel::with_options` takes the `RowSets`. A row count outside the set still gets the same algorithm (the key ignores rows), so invariance holds anyway. The set only bounds what selection validates.
- **Call sites.** `DeviceModel::linear(site, rows, …)` and `linear_f32(Site::Logits, …)`. The `Encoder`/`Decoder` choice is made where the encoder and decoder call them. `DeviceMel` drops its own `MatmulCache` and plans through the model's `TunedPlans` (`Arc<TunedPlans>` shared with `DeviceModel`), site `Mel`, so the mel product is persisted and invariant too.
- **Split-K is allowed** when it is part of the one fixed algorithm. A fixed split count is the same partition of `k` for every row, and cuBLAS §2.1.10 says split partials are summed deterministically. The probe (§7.4) is the arbiter, not this argument.

### 7.3 Our own kernels

Change a kernel **only if** probe BI-0 shows it varying. The fix rule is Thinking Machines': keep each row's reduction inside one block, and use a fixed split size, never a fixed split count. Kernel sources live in `engine/kernels/ot-whisper-kernels`. Artifacts are built **only** through `scripts/kernel-builder.sh build --project whisper <areas>` (and `check --project whisper --rebuild`) by the coordinator. Lanes commit no PTX or cubins.

### 7.4 Probes and tests (red first)

- **B1 GPU probe**, `engine/crates/ot-whisper/tests/batch_invariance_gpu.rs` (`required-features = ["kernels"]`, behind the `tests/gpu` guard `OT_WHISPER_REQUIRE_GPU=1`, never GPU 0). It uses the synthetic model fixture where possible and the real turbo export for the product shapes. All inputs are seeded. "Equal" means `assert_eq!` on raw bits.
  1. Products: for every site and every row count in its `RowSets`, row `r` of a batch with random neighbours equals row `r` computed at the smallest row count.
  2. Encoder pass: a window alone equals the same window in batches of 2, 4, 8 and 16 with random neighbours, at every position, comparing cross K/V bits.
  3. Mel: a window alone equals the same window inside every batch size, through the arena path and the host-upload path.
  4. Lane: one window decoded alone (span 1) equals the same window among 7 neighbours, at every span, in 3 refill orders and in both lanes. The comparison covers tokens, scores, token probabilities and the alignment matrix.
  5. Kernels: layer norm, encoder attention, self attention, cross attention, search and alignment readback; row results compared across batch compositions.
- **B2 CPU unit tests** (`tune_tests.rs`, `cuda/rows.rs` tests), red against stubs:
  - a v1 file is ignored, and v2 round-trips;
  - the key ignores rows (two specs that differ only in `m` map to one entry);
  - `choose_invariant` drops a candidate missing at any row count, keeps the heuristic order at ties, replaces only beyond the margin, and returns `None` on an empty set;
  - `row_sets` of the turbo lane lists spans {1, 2, 4, 8} × 5 plus replay rows, encoder 1..=8 and LID rows.
- **B4 bench.** `ot-whisper-bench determinism --device cuda` (today host only; `determinism.rs:5-7` names the gap) runs G ∈ {1, 2, 4, 8}, 3 refill orders and a forced arena-full fallback. Output: `ot-wn-determinism/v1` with `g1_vs_g8_identity`, `refill_identity` and `fallback_identity`.
- **B2 cost bench.** `ot-whisper-bench products --model <dir> --report <json>` prints, per site and row count, the invariant algorithm's time against the per-row heuristic-best time (cudakit `tune_matmul` report). This is the cost table of §11.
- **B5 gate.** In `scripts/wn_oracle/engine_baseline3.py`, a new pure function `identity_failures(identity: dict) -> list[str]` decides; `table` writes it into `summary.json` and exits 1 when it is non-empty. In `backend/tests/unit/test_wn_engine_baseline3.py`, add a test fed the recorded r2 identity (three `identical: false`), which must report three failures; a test fed all-true reports none. Thresholds in `docs/benchmark-corpus/parity_thresholds.json`: `wn.determinism.g1_vs_g8_identity` 0.99 → **1.0** (with a `why`), and add `wn.determinism.solo_vs_concurrent_identity` = 1.0 and `wn.determinism.refill_identity` = 1.0.

**Red proof.**
- B1 is committed before B2. The coordinator runs leg **BI-0** at the B1 commit and records which sites fail in `docs/benchmark-results/v080/wn/BI-0.json`. At least one product site is expected red, given the r2 evidence.
- If **every** probe is green at B1 and baseline-3 is still not identical, the variance is outside the audited ops. The lane then stops and reports, rather than shipping D4 blind.
- B5's red is the recorded r2 file.

### 7.5 WL-B commits

1. **B1** `test(engine): probe Whisper products and kernels for batch invariance`.
2. **B2** `feat(engine): plan one cuBLASLt algorithm per Whisper product for every row count`. Covers tune v2, `Site`, `RowSets`, the call sites, mel through `TunedPlans`, the CPU tests and the `products` bench.
3. **B3** (conditional, only for a kernel BI-0 shows varying) `fix(engine): reduce <kernel> independently of its batch`.
4. **B4** `feat(engine): run the Whisper determinism leg on the CUDA lane`, with the threshold updates.
5. **B5** `test(parity): gate engine baseline-3 on identical solo and concurrent results`.

Commands:
```bash
cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper tune rows
cargo test --locked --manifest-path engine/Cargo.toml -p ot-whisper-bench
backend/venv/bin/python -m pytest -v backend/tests/unit/test_wn_engine_baseline3.py
PRE_COMMIT_HOME=$PWD/.claude/tmp/pc-home scripts/safe-precommit.sh run --files <touched paths>
```

### 7.6 Fallback ladder (D5): take each step only when the previous one is measured insufficient

1. Raise `Tuning.candidates` for selection (8 → 32). Invariance is unchanged; the choice is better.
2. cuBLASLt's experimental `CUBLASLT_MATMUL_DESC_BATCH_INVARIANCE_FLAGS`. It needs a cudakit patch: a `Matmul::with_batch_invariance(flags)` that sets descriptor attribute 41. The patch goes through `engine/upstream/pins.toml` plus a `v080_upstream_proposals.md` entry (no push or PR, owner rule of 2026-12-05). First a spike checks that the shipped `libcublasLt.so.13` (`engine/docker/Dockerfile` wheel) accepts the attribute on sm_86. Do not use the process-wide `CUBLAS_BATCH_INVARIANCE_FLAGS` environment variable: it would change speakrs and the text encoders as well.
3. A batch-invariant skinny GEMM for the decoder rows only (≤ 40 rows; `wdec_gemv_*` is the starting point). Opus lane, kernel builder.
4. Owner (OD-1).

## 8. Repo standards that apply, and how they are checked

| Standard | Check |
|---|---|
| Rust gates: fmt, clippy `-D warnings` with the workspace lints (`unwrap_used`, `expect_used`, `panic` and `allow_attributes` are deny; `#[expect(..., reason)]` only), docs, deny | `engine-fmt` and `engine-clippy` hooks at commit, `engine-test`/`doc`/`deny` at push (`scripts/engine-cargo-hook.sh`); lanes use `--files` only |
| No dead code, no second path | `GovernorLeases`, `Budget.governor`, `Setup.ready`, tune v1 types and `DeviceMel`'s own `MatmulCache` are **deleted**, not left beside the new code. The three acquire loops become one (A0) |
| Thin seams and clear interfaces | the registry is unchanged except A0. The device thread is private to `whisper/native` |
| File size and cohesion | new files ≤ 300 lines; `device.rs` loses the runner-thread code it hands to `resident.rs` |
| Every wait bounded; never kill | link timeouts trip the fault latch; shutdown joins with a timeout and reports. No `pkill` or SIGKILL anywhere |
| GPU discipline | GPU tests and legs run on **GPU 1 only**: `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1` (without `PCI_BUS_ID`, index 1 is the A6000). Never GPU 0. Lanes run no GPU, compose or DB work |
| Kernels | only through `scripts/kernel-builder.sh` by the coordinator; artifacts are committed once per leg |
| Tests that can fail | each new test is watched red first (§6.6, §7.4); no assertion inside a loop over a possibly empty list (`scripts/audit-tests.py` runs in the wave) |
| Official docs before code | each module doc cites the pages of §1 it relies on |

## 9. Coordinator legs (GPU 1, measurement sessions, not lane work)

Preconditions: the WN pipeline-leg preconditions (`v080_opt_wn_native_whisper_plan.md` §3.4) and the host coordination protocol: `heavy.lock` exclusive for timing rows. Every command is under `timeout`, and the output goes to `docs/benchmark-results/v080/wn/`.

| Leg | When | Command | Pass |
|---|---|---|---|
| **BI-0** | at WL-B's B1 commit | `CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_WHISPER_REQUIRE_GPU=1 cargo test --release -p ot-whisper --features kernels --test batch_invariance_gpu -- --nocapture` | **expected red**: the failing sites are recorded in `BI-0.json` |
| **BI-1** | after B2 (and B3) merge | same, plus `ot-whisper-bench determinism --device cuda --groups 1,2,4,8 --beam 1,5 --set O200` and `ot-whisper-bench products` | all probes green; identities 1.0; cost table within §11 |
| **A-1** | after WL-A merges | `scripts/wn_oracle/run-baseline3-engine.sh --gpu 1 ...` (three runs) | solo transcripts byte-identical to the pre-merge solo run with the same tune file (WL-A changes no numerics); solo walls and `asr` stage within §11; peak VRAM not above the pre-merge run |
| **A-2** | after WL-A merges | new `ot-engine-asr/tests/native_registry_gpu.rs` (required-features `native`, GPU guard): 50 lazy load/evict cycles on the real turbo export | NVML process memory back at the floor ± 64 MiB after 50 cycles (WN N3 criterion 5); every reload's first job equals the first run's |
| **GN-BI** | both merged | `run-baseline3-engine.sh --gpu 1` | `identity_failures == []` on all three files; WER and word-timing gates unchanged (`wn.*`: ≤ fw + 0.3 pp; floors) |

Reds go back to **one** lane as code work, with the leg JSON attached.

## 10. Parity gates (the bar)

- **New, bit for bit:** `wn.determinism.solo_vs_concurrent_identity = 1.0` (baseline-3), `wn.determinism.g1_vs_g8_identity = 1.0` (from 0.99), `wn.determinism.refill_identity = 1.0`, and run to run stays 1.0.
- **Unchanged, tolerance:** every existing `wn.*` row (WER on baseline-3 and AMI test-16 ≤ fw + 0.3 pp; token identity; word start and end; alignment on identical tokens). D4 changes which algorithm runs some products, so these are re-measured at GN-BI and must still pass.
- **Tune files:** the v2 schema re-tunes once per card. The A6000 and 3080 Ti files differ, and so do their bits (§4).

## 11. Cost budget (measured, not assumed)

| What | Budget | Measured by |
|---|---|---|
| WL-A RPC hop | median proxy overhead per `step` ≤ 1 % of the median `step` device time; baseline-3 solo `asr` stage ≤ +2 % (mean of 3 runs) | A-1 (`model_compute_seconds{op=decode}` versus the walls) |
| WL-A lazy first use | first-job load latency recorded (build + tune-file read + capture); no budget, but it goes in the leg report and the tracker | A-2 |
| WL-B invariant algorithms | **≤ 3 %**: Karpathy solo RTF and baseline-3 concurrent aggregate throughput at `G = 8`, beam 5, against the pre-WL-B tree on the same card and tune state; per-site product time ≤ 10 % over per-row best at the dominant row count | BI-1 `products` and GN-BI walls |
| Exceeds | apply §7.6 in order; past step 3, **OD-1** | — |

Prior art sets the ceiling of what to expect. Thinking Machines measured their matmul at about 20 % below cuBLAS and vLLM at 26 → 42 s; SGLang saw about 34 %, mostly attention. This plan keeps cuBLASLt's own kernels and only stops the choice from varying with `m`. Attention is already fixed-chunk, and CUDA graphs stay. So the expected cost is small for the encoder (large `m`) and concentrated in the decoder's 5 to 40 row products, where split-K choice matters most.

## 12. Risks

| Risk | Mitigation |
|---|---|
| A cuBLASLt algorithm config is not the whole kernel (an internal dispatch differs by `m`) | probes BI-0 and BI-1 are the arbiter; then §7.6 step 2 |
| No single algorithm is valid at both 5 and 40 decoder rows, or at 1 and 16 encoder windows | the selection error names the key; split the site only by a **lane-static** property (e.g. the LID lane against the decode lane: a window's rows never move between them), never by `m` |
| Eviction under the registry adds cold-load latency (the text reaper's `evict_idle` after 900 s idle also unloads lazy Whisper) | `residency = "pinned"` once S7 shows Whisper fits beside the rest; load latency reported in A-2 |
| An `unload` stall holds the registry lock | `UNLOAD_TIMEOUT` plus fault latch; D's `Unload` work is bounded (save tune file, drop) |
| The arena-full host fallback differs in bits | probe 3; if it differs, make the host path feed the identical device input, or refuse the window to the queue until arena room frees |
| `resident_bytes` under-counts | the `lease_lane` half-`G` retry on a real OOM and the governor's `vram_overrun` metric; A-2 floor check |
| WL-A and WL-B merge order | no shared files; both orders are fine; GN-BI runs on the merged tree |

## 13. Done

- WL-A merged: Whisper is `Absent`/`Ready`/evicted through the registry, A-1 and A-2 green, and `GovernorLeases` is gone.
- WL-B merged: BI-1 and GN-BI green, the determinism thresholds raised, cost within §11 (or OD-1 answered), and the tracker WN row's "determinism across group counts" closed.
- Each lane closes with the cleanup pass: worktree removed after the coordinator's merge, nothing outside the repo.
