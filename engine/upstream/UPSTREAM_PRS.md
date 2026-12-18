# Upstream patches to avencera's crates: the ledger

Every change OpenTranscribe offers to `avencera/scriptrs`, `avencera/speakrs` or
`avencera/cudakit` is listed here, one row per patch. The patches are **Apache-2.0**, the licence
of the crates they change (`LICENSE` in this directory), so upstream can take
them as they are.

- **Why each patch exists, and the PR or issue text:** `docs/design/v080_upstream_proposals.md`.
- **Machine check:** `engine/upstream/pins.toml` and `cargo xtask upstream check`. The
  values it needs for each patch are in the "pins.toml values" section below.
- **Who opens them:** a maintainer, once the hold below is lifted. The URL column is filled when
  one is opened.
- **Held (project rule of 2026-12-05).** No PR, issue or push goes to avencera until our own engine
  has been built and tested end to end on the patched code, so upstream never gets early or wrong
  code. Every PR text in the proposals document is marked "held until our end-to-end build passes".
- **Where the patched source lives.** Each crate is a proper clone (`origin` = avencera's GitHub,
  never pushed), by default `../<crate>` beside this repository (the `local_clone` of `pins.toml`,
  relative to `$OT_UPSTREAM_CLONES`), with one local branch per topic named `ot/v080-<topic>`.
  The crate's own fmt, clippy and tests run there, with `CARGO_TARGET_DIR` outside the clone and
  `CARGO_INCREMENTAL=0`. Our engine and
  the spikes consume the branch through a Cargo `[patch]` (below). The patch file here is the
  durable copy: the branch can always be rebuilt from it.
- **cudakit is shared with OpenProcessor** (owner decision of 2026-12-09). Its `local_branch` is
  `shared/v080`, in the worktree `cudakit/.claude/worktrees/op-shared-v080` of the clone: cudakit
  master (`v0.3.0`) with `ot/v080-int8-operands` (U14) and `ot/v080-stream-priority` (U21) merged
  in, which both projects build against. `cargo xtask upstream check --local` accepts such a
  branch when its non-merge commits are exactly the listed patches, in order, and its tree equals
  the tag plus the patches (a merge that carries a change of its own fails). `cudakit-build` is
  unchanged on that branch, so it stays the crates.io `0.3.0` package without a patch.
- **Fork rule:** a patch not merged upstream by its "fork by" date is carried in a
  pinned fork under the ledger check. Its row then gets the fork repository and revision.

## Ledger

| ID | Crate | Base tag (commit) | Patch file | sha256 | Test that fails without it | Upstream PR / issue | Status | Fork by |
|---|---|---|---|---|---|---|---|---|
| U1 | scriptrs | `v0.5.1` (`859cea0ec49e8de73c8acf69007b2c39645c477a`) | `patches/scriptrs/0001-explicit-cache-budget.patch` (commit `fdc42fde99fd5b5b33845818c4888c78cd906a68`, branch `ot/v080-explicit-cache-budget`) | `2f77a8de0f8e61e7fa2bc0c75d24600af54ed9981463071b83eb77eda2117daf` | host: `models::tests::default_cache_budget_is_half_of_free_memory`, `cuda::model::tests::the_kept_shape_survives_its_own_eviction` (and 8 more, below); GPU: `cuda::model::tests::gpu_caches_keep_a_byte_budget` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U2a | scriptrs | `v0.5.1` | `patches/scriptrs/0002-device-ordinal.patch` | — | — | — | not written; opens at G0 | release of v0.8.0 |
| U2a | speakrs | `v0.8.1` | `patches/speakrs/0001-device-ordinal.patch` | — | — | — | not written; opens at G0 | release of v0.8.0 |
| U2b | scriptrs, speakrs | — | `patches/draft/` | — | — | — | design issue drafted; opens at G0 | release of v0.8.0 |
| U3 | speakrs | `v0.8.1` | `patches/draft/` | — | — | — | design issue drafted; opens at G0 | release of v0.8.0 |
| U4 | scriptrs | `v0.5.1` | `patches/draft/` | — | — | — | design issue drafted; opens at G0 | release of v0.8.0 |
| U14 | cudakit | `v0.3.0` (`ba44686394c7a030f617b11e79a186a6844ff865`) | `patches/cudakit/0001-int8-operands.patch` (commit `7d99658961d9838df0b70a1451f01a357840f3c3`, branch `ot/v080-int8-operands`; `package_dir = "crates/cudakit"`) | `c04d1e92f02289c733fa4aba375ad06007da8c86a7cc61e43e1b51dfaa9508b2` | host: `matmul::tests::int8_specs_follow_the_cublaslt_imma_rules`; GPU (`CUDAKIT_REQUIRE_GPU=1`): `int8_products_are_exact_for_every_candidate`, `int8_products_accumulate_and_refuse_other_scales` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U15 | scriptrs | `v0.5.1` (`859cea0ec49e8de73c8acf69007b2c39645c477a`), after U1 | `patches/scriptrs/0003-tdt-ctc-110m-deployment.patch` (commit `c49bcc2ecda2790b1407f745408b1e68764154b5`, branch `ot/v080-parakeet-110m`, on top of U1's) | `b823b02243568e48614c7c73e08c8f5f98f4be9e8418d1b9d4d91653f303e4e8` | host: `deployment::tests::deployment_loads_0_6b_and_110m_layouts`, `native::spec::tests::exported_110m_config_loads_for_the_110m_deployment_only`; `cuda::encoder::tests::the_folded_norm_absorbs_the_bias_of_the_convolution_before_it`; GPU: `cuda::encoder::tests::gpu_add_bias_adds_the_scaled_bias_to_every_row`; with the converted weights (`SCRIPTRS_NATIVE_MODELS`): `native::weights::tests::exported_110m_weights_hold_every_tensor_a_biased_encoder_reads` | — | patch ready; **held** until our end-to-end build passes | start of Wave 3 |
| U17 | scriptrs | `v0.5.1` (`859cea0ec49e8de73c8acf69007b2c39645c477a`), after U15 | `patches/scriptrs/0004-tdt-ctc-110m-nemo-parity.patch` (commit `c1063eb628b9ea7b14c57afdd04870dbc54b622b`, branch `ot/v080-parakeet-110m`, on top of U15's) | `a555ef4a263a6f0a78bdee099da98590cb91685f77bfcc423eba43ad08ac8e37` | GPU, with the NeMo references (`SCRIPTRS_NEMO_REF`) and the converted weights (`SCRIPTRS_NATIVE_MODELS`): `cuda::encoder::tests::gpu_110m_encoder_matches_nemo_layer_by_layer` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U16 | speakrs | `v0.8.1` (`f359ab16a9c5f6fe4af423801c9f9a5bfd09c691`) | `patches/speakrs/0001-real-frame-cmn.patch` (commit `6d7106e5216578264d66c8f6bbd737ccea02dc7c`, branch `ot/v080-real-frame-cmn`) | `15258068199465d089a7c66982f8963083490ac7e470b045869d37bb07006d26` | host: `inference::cpu::fbank::tests::a_short_row_normalizes_over_its_real_frames_and_zeroes_its_padding`, `inference::cpu::fbank::tests::full_partial_short_waveforms_match_independent_f64_recipe`; GPU (`SPEAKRS_REQUIRE_GPU=1`): `inference::cuda::tests::fbank::fbank_input_paths_agree`; engine: `ot-engine-diar` `a_short_file_embeds_like_the_same_voice_in_a_long_one` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U18 | scriptrs | `v0.5.1` (`859cea0ec49e8de73c8acf69007b2c39645c477a`), after U1, U15 and U17 | `patches/scriptrs/0005-urgent-requests.patch` (commit `fc598357424a38a7ebb98bdc36a70a3c7dd10e37`, branch `ot/v080-parakeet-110m` in the local scriptrs clone, on top of U17's) | `b0835cb335dda2b76d564afcdd19b44052b4b727eea011ea0b0bcee86c427542` | host: `scheduler::tests::an_urgent_window_starts_alone_ahead_of_older_full_batches`, `scheduler::tests::nothing_else_starts_while_an_urgent_window_waits_for_a_row_or_decodes`; engine: `ot-engine-asr` `a_live_window_is_submitted_urgent_and_a_batch_slice_is_not` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U19 | scriptrs | `v0.5.1` (`859cea0ec49e8de73c8acf69007b2c39645c477a`), after U1, U15, U17 and U18 | `patches/scriptrs/0006-join-scheduler-threads.patch` (commit `4264cc01b7bb09c40c350b4d704a89e46c4af11f`, branch `ot/v080-parakeet-110m` in the local scriptrs clone, on top of U18's; the patch file's own header names the commit `a4cecf45` it was cut from before the stack was rebased) | `440c1fe0f3b54849c85d766dd1bda145e8fbe6b5385bccb08e6eac8f2da37d53` | host: `scheduler::tests::closing_waits_for_the_scheduler_threads`, `scheduler::tests::a_scheduler_thread_closing_it_does_not_wait_for_itself`; GPU: `asr_file` (Parakeet v2, IS1008d, RTX 3080 Ti) exits 139 in 12 of 100 runs before, 0 of 100 after | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U20 | scriptrs | `v0.5.1` (`859cea0ec49e8de73c8acf69007b2c39645c477a`), after U1, U15, U17, U18 and U19 | `patches/scriptrs/0007-backlog-batch-limit.patch` (commit `5a817b6902cdb92e3fba257275a6a201b4ce17d7`, branch `ot/v080-parakeet-110m`, on top of U19's) | `247c25e77c239e6f7e92f912613d61523c124effe960c2c85dd0eb24afdd0b04` | host: `scheduler::tests::a_backlog_cap_bounds_the_windows_one_backlog_batch_starts`, `scheduler::tests::urgent_windows_are_not_capped_and_still_go_first`, `scheduler::tests::with_no_cap_every_choice_is_the_one_made_before_the_cap_existed`; engine: `ot-engine-asr` `batch_launches_are_capped_while_a_session_is_open_and_never_otherwise` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U21 | cudakit | `v0.3.0` (`ba44686394c7a030f617b11e79a186a6844ff865`), after U14 | `patches/cudakit/0002-stream-priority.patch` (commit `2607c4d`, branch `ot/v080-stream-priority`, on top of U14's) | `672f39f26ad40dfb60d90dd49e0a7dc13d553d0ecd6deb13e363b3b9a887c5d9` | host: `gpu::tests::the_greatest_priority_is_the_numerically_smallest_end_of_the_range`; GPU (`CUDAKIT_REQUIRE_GPU=1`): `a_greatest_priority_runtime_runs_on_the_greatest_priority_stream` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U21 | scriptrs | `v0.5.1` (`859cea0ec49e8de73c8acf69007b2c39645c477a`), after U1, U15, U17, U18, U19 and U20; needs cudakit's U21 | `patches/scriptrs/0008-streaming-priority.patch` (commit `e7e731e`, branch `ot/v080-streaming-priority`, on top of U20's) | `ea95445f89162ed2b489a7ccf0e95b5546f0f1c8255a6fcf328ab4ac305ee017` | GPU: `cuda::streaming::tests::gpu_streaming_runs_on_the_greatest_priority_stream`; measured: `ot-engine-bench live-capacity --engines nvidia-streaming` on the RTX 3080 Ti, `live.streaming.chunk_ms` p95 400 ms at one session before (M-4) | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |
| U22 | speakrs | `v0.8.1` (`f359ab16a9c5f6fe4af423801c9f9a5bfd09c691`), after U16; needs cudakit's U21 | `patches/speakrs/0002-stream-priority.patch` (commit `8452883`, branch `ot/v080-stream-priority`, on top of U16's) | `e82ced7e1efcc3f327eb49f42e87e27381091090a165cd52ccbd00b61105b344` | host: `inference::cuda::runtime::priority_tests` (3, among them `priority_maps_to_the_same_cudakit_priority`); GPU: `gpu_greatest_priority_runtime_uses_the_greatest_priority_stream`; engine: `ot-engine-server` `only_the_live_copy_asks_for_the_greatest_stream_priority` | — | patch ready; **held** until our end-to-end build passes | release of v0.8.0 |

U22 gives speakrs' segmentation and embedding runtimes the same stream priority U21 gave scriptrs'
streaming model: `CudaStreamPriority` and `RuntimeConfig::cuda_stream_priority`, so the engine's
second (live) copy of the models runs at the device's greatest priority, and `clone_shared` keeps it.
Checked on the patched tree against cudakit's U21 branch (a command-line `[patch]`), no GPU:
`cargo fmt --check`; `cargo clippy -p speakrs --all-targets --no-default-features -- -D warnings`
with features `cpu`, `online cuda` and `online cuda-rtx30 cpu`; `cargo test -p speakrs --features
cpu --lib` (197 passed, 2 ignored); `cargo test -p speakrs --no-default-features --features
cuda-rtx30 --lib priority_tests` (3 passed, 1 ignored); `cargo doc` for `cuda-rtx30` with
`-D warnings`; and `cargo clippy` of the library alone for `cuda-rtx30` (no dead code: a
`Default` runtime opens through `CudaRuntime::new` as before). Red first: with `Greatest` mapped to cudakit's `Default`,
`priority_maps_to_the_same_cudakit_priority` fails; correct mapping, it passes. What only a GPU
proves is the stream's priority (the ignored test) and the latency itself.

U16 changes the voiceprint space of every short row, so the engine reports a new speaker-model
identity with it (`ot-engine-diar` `VOICEPRINT_RECIPE`) and existing voiceprints are re-embedded
by the voiceprint upgrade. Checked on the patched tree, no GPU: `cargo fmt --check`; `cargo clippy
-p speakrs --all-targets --no-default-features -- -D warnings` with features `cpu`, `online cuda`
and `online cuda-rtx30 cpu`; `cargo test -p speakrs --features cpu --lib` with the model fixtures
(197 passed, 2 ignored). Red first: with `v0.8.1`'s `CpuFbank::fill`, both host tests above fail.
What only a GPU proves is the CUDA renormalization (`fbank_input_paths_agree`).

U15 carries the Parakeet TDT-CTC 110M deployment and the CUDA encoder's support for `use_bias`
checkpoints. It is stacked on U1 in one local branch (`ot/v080-parakeet-110m` holds U1 then U15),
so `pins.toml` names that branch for the crate. Checked as U1 was, on the patched tree, no GPU:
`cargo fmt --check` (also `crates/scriptrs-python`), `cargo clippy --locked --all --all-targets
--all-features -- -D warnings`, `cargo test --locked --all-features` (141 passed, 46 ignored),
`cargo doc` with `-D warnings`. Red first: with the mel width of the 110M deployment set to 128, the
layout and config tests fail; with the BatchNorm fold ignoring the convolution bias,
`the_folded_norm_absorbs_the_bias_of_the_convolution_before_it` fails. What only a GPU proves is
the encoder against NeMo for this model, which U17 adds.

U17 gives the 110M its NeMo parity: `dev-tools/nemo/dump_ref.py --version tdt-ctc-110m` writes the
`b1` and `b8` reference sets (fully captured layers are now the model's first and last, so the
0.6B sets keep layers 0 and 23), and `gpu_110m_encoder_matches_nemo_layer_by_layer` holds the
biased FP32 encoder against them at the 0.6B bound (relative L2 below 1e-4). The 0.6B test's
per-version body moved into a shared `encoder_parity` helper; its sets and bound are unchanged.
Checked on the patched tree, no GPU: `cargo fmt --check`, `cargo clippy --locked --all
--all-targets --all-features -- -D warnings`. The references are made in a container by
`scripts/engine/nemo-parity-refs.sh` (its header says how); only a GPU run proves the
parity itself.

U5–U11 and U13 (scriptrs: per-request config on `submit`, a language in the result, a cancel
handle) are proposals with no patch yet. Each opens only on the trigger named in the proposals
document.

## U1: how it was checked

Upstream's own gates, run on the patched tree as its CI runs them (`justfile`, `.github/workflows/ci.yml`
at `v0.5.1`), with no GPU:

| Gate | Command | Result |
|---|---|---|
| format | `cargo fmt --check`, also for `crates/scriptrs-python` | clean |
| clippy | `cargo clippy --locked --all --all-targets --all-features -- -D warnings`, and the same for `crates/scriptrs-python` | clean |
| docs | `DOCS_RS=1 RUSTDOCFLAGS="-D warnings" cargo doc --no-deps --locked --all-features` | clean |
| tests | `cargo test --locked --all-features` | 135 passed, 45 ignored (GPU), doc tests pass |
| tests, default features | `cargo test --locked --lib` | 57 passed, 2 ignored |
| no ONNX Runtime | `cargo tree --all-features --target all -e normal,build` has no `ort` | clean |
| cargo-deny | `cargo deny --all-features check` | bans, licences and sources pass. Advisories fail on a yanked `pin-project-lite 0.2.17` in upstream's own `Cargo.lock`, which the patch does not touch; the same failure occurs on unpatched `v0.5.1` |
| applies | `git apply --check` on a clean checkout of `v0.5.1` | applies. `master` equals `v0.5.1` (checked 2026-12-05), so it also applies to `master` |

Default-feature clippy over `--all-targets` fails at `v0.5.1` itself (an example's fields are
unused without `cuda`). Upstream's CI does not run that combination, and the patch does not
change it.

**Red first.** The host tests were watched failing against a broken implementation:

- with the `HALF_OF_FREE` divisor set to 3, `default_cache_budget_is_half_of_free_memory` failed;
- with the eviction helper allowed to evict the shape being added,
  `the_kept_shape_survives_its_own_eviction` failed;
- both were green again with the patch restored.

Against plain `v0.5.1` the new tests do not compile, because `CacheBudget` does not exist yet.

**What only the GPU test proves.** That the budget reaches both caches: the model's shape cache
from `ModelBundle::with_cache_budget`, and the scheduler's encoder cache by inheritance or through
`SchedulerConfig::cache_budget`. That test is `#[ignore]`. It runs in M0's S7 leg (below).

### The host tests the patch adds

- `models::tests::default_cache_budget_is_half_of_free_memory`
- `models::tests::cache_budget_shares_free_memory_by_its_divisor`
- `models::tests::byte_cache_budget_ignores_free_memory`
- `models::tests::native_bundle_keeps_its_cache_budget`
- `models::tests::coreml_bundle_ignores_a_cache_budget`
- `scheduler::tests::scheduler_takes_the_model_cache_budget_by_default`
- `cuda::model::tests::a_byte_budget_evicts_the_least_recently_used_shapes`
- `cuda::model::tests::the_kept_shape_survives_its_own_eviction`
- `cuda::model::tests::eviction_without_a_kept_shape_may_empty_the_cache`
- `cuda::model::tests::a_cache_under_budget_keeps_every_shape`

## U1: how M0's S7 leg uses the patched branch

S7's third load order runs against U1 (`spike-residency`). It builds against the local branch in
the scriptrs clone. If that clone does not exist yet, it is rebuilt from the patch file:

```bash
REPO=$(git rev-parse --show-toplevel)
U1=${OT_UPSTREAM_CLONES:-$REPO/..}/scriptrs
export CARGO_TARGET_DIR=$REPO/.claude/tmp/cargo-target/<session> CARGO_INCREMENTAL=0
[ -d "$U1" ] || git clone https://github.com/avencera/scriptrs "$U1"
git -C "$U1" switch -c ot/v080-explicit-cache-budget v0.5.1   # skip if the branch exists
git -C "$U1" am "$REPO/engine/upstream/patches/scriptrs/0001-explicit-cache-budget.patch"

# 1. The patch's own GPU test, on GPU 1 (CUDA_VISIBLE_DEVICES remaps it to ordinal 0;
#    GPU 0 is never used). The index is nvidia-smi's only under CUDA_DEVICE_ORDER=PCI_BUS_ID:
#    CUDA's default FASTEST_FIRST may number the cards differently.
#    SCRIPTRS_NATIVE_MODELS is the Parakeet native-weights directory S2 uses.
(cd "$U1" && CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 \
  SCRIPTRS_NATIVE_MODELS=<native weights dir> \
  cargo test --release --features cuda,long-form --lib gpu_caches_keep_a_byte_budget \
  -- --ignored --nocapture)

# 2. The spike, built against the patched crate. A command-line [patch] leaves the spike's
#    Cargo.toml alone. The crate version stays 0.5.1, so the `=0.5.1` pin still matches.
#    Without --locked: the patch changes the lock file's source for scriptrs.
(cd "$REPO/tools/engine-spikes" && \
  cargo build --release -p spike-asr --bin spike-residency \
  --features cuda,ct2,speakrs,scriptrs-cache-budget \
  --config "patch.crates-io.scriptrs.path=\"$U1\"")
```

The command-line `[patch]` was checked on 2026-12-05 against a copy of `tools/engine-spikes`:
`cargo tree --all-features -i scriptrs` resolved scriptrs to the local path for `spike-asr`,
`spike-coresidency` and `spike-transfer`.

**What the spike still needs (before S7's third order).**
`spike-residency` (`crates/spike-asr/src/bin/spike_residency.rs`) today records "cache-budget
patch order: not run, needs the U1 branch". It needs:

- a `scriptrs-cache-budget` feature on `spike-asr`;
- with that feature, the Parakeet load calls
  `ModelBundle::with_cache_budget(CacheBudget::Bytes(cache_budget_mb << 20))`, and
  `SchedulerConfig::cache_budget` stays `None`, so the encoder cache inherits the same budget.

Without the feature, the spike builds against crates.io `0.5.1`. That covers load orders 1 and 2.

That feature compiles **only** against the patched crate, so `--all-features` on the spike
workspace against crates.io would fail. Its hooks must leave it out (for example, list features
explicitly instead of `--all-features`), or build it only with the `[patch]` above.
`cache_budget_mb` comes from the provisional `rtx3080ti-12g` profile. Until that
profile exists, S7 passes it on the command line and records the value.

**What S7 records for the PR.** For each load order, VRAM after each load and the peak in the
30-minute mixed run. For the third order, also the two budgets the GPU test asserts. These fill
the evidence table of the U1 PR text.

## The pin ledger and its checker

`engine/upstream/pins.toml` is the machine-readable form of the ledger above: per crate, the
upstream tag and commit, the local clone and branch, and the patches in apply order, each with its
sha256 and the proposal id whose held PR text is in `docs/design/v080_upstream_proposals.md`.
`fork_repo` and `fork_rev` are reserved for a possible later fork; the checker rejects them while
no published fork is allowed. If a patch is regenerated, update its sha256 in the same commit.

```bash
cd engine
cargo xtask upstream check --offline   # ledger only: files, sha256, order, no unlisted patch,
                                       # held PR text, deny.toml allows no git source
cargo xtask upstream check --local     # + the clone at local_clone: clean, branch checked out,
                                       # tag resolves to upstream_commit, branch = tag + exactly
                                       # the listed patches (commit count, patch-id, tree hash)
cargo xtask upstream check --online    # + each patch applies, in order, to a fresh clone of the
                                       # upstream tag (needs network)
```

Local runs use `--offline --local`. CI (`.github/workflows/engine.yml`) has no local
clones, so it runs `--offline` and `--online`; the second needs network access
to github.com, which GitHub-hosted runners have. `--local` checks the working tree too, because
Docker takes the clone as a build context: the branch must be checked out and clean.

## Open items

1. **How CI and other machines get the patched code.** **Decided: local repos + build contexts,
   2026-12-05; the image changed to the committed patch files, 2026-12-06.** The engine image
   applies the patch files in `patches/` to the crates.io package itself (`cargo xtask upstream
   vendor`, in `engine/docker/Dockerfile`), so `docker build`, `scripts/engine/engine-image-build.sh` and
   compose build it on any machine with no host path. A local clone of the crate
   is only for developing a patch: `ENGINE_PATCH_<CRATE>=<clone>` passes it as a named build
   context instead, and the image label records its branch and commit. No fork is published and
   nothing is pushed. CI builds against crates.io and skips anything that needs a patched API;
   the checker's `--online` mode proves in CI that the patch files alone reproduce the branch
   from `upstream_commit`. How: `engine/README.md`, "Patched upstream crates". The fork rule
   above still applies if a patch is unmerged by its "fork by" date.
2. **The clone location.** Resolved: `pins.toml` names each clone relative to the clones
   directory (`$OT_UPSTREAM_CLONES`, default: the directory holding this repository); the
   scriptrs clone's U1 branch is `ot/v080-explicit-cache-budget`, commit `fdc42fd`, the same commit and so the same patch sha256.
   The clone must have that branch checked out for `cargo xtask upstream check --local` (and for
   an image built from it with `ENGINE_PATCH_SCRIPTRS`).
