# engine/CLAUDE.md

## Purpose

The Rust workspace behind the backend: the `ot-engine` binary and every model it runs. It is the
only processing path of the product. The crate list, each crate's family and its allowed
dependencies are the table in `engine/README.md`; this file holds what the table cannot say.

## Key files

| Path | What it decides |
|---|---|
| `engine/README.md` | The crate map (read by a test), the test FFmpeg, card selection, the upstream patch detail |
| `engine/crates/ot-engine-server/tests/layering.rs` | Which crate may depend on which, and why (one comment per edge) |
| `engine/Cargo.toml` | Members, exact dependency pins, the workspace lints every crate inherits |
| `engine/kernels/manifest.toml` | Every CUDA kernel area, its state and its entry points |
| `engine/upstream/pins.toml`, `engine/upstream/UPSTREAM_PRS.md` | The patched upstream crates: pins and ledger |
| `engine/deny.toml`, `engine/clippy.toml`, `engine/rust-toolchain.toml` | Licence and source policy, lint settings, the pinned compiler |
| `scripts/engine/engine-cargo-hook.sh` | The one entry point of every Rust gate (hooks, CI and by hand) |

## Where a change goes

Three families, plus `xtask` (chores, `cargo xtask <task>`) and `ot-test-support` (leaf, dev-only; shared test helpers):

- **Engine service** (`ot-engine-*`, AGPL): jobs, queues, audio, GPU governance, the wire
  contract, live sessions, playback. A change to how the service schedules, admits, streams or
  reports goes here. Only `ot-engine-server` and `ot-engine-bench` speak the wire contract
  (`ot-engine-proto`); every other engine crate stays transport-agnostic.
- **Model and numeric** (`ot-whisper`, `ot-encoder`, `ot-nn`, `ot-cpu`, `ot-spacy*`, `ot-pii`,
  `ot-cluster`, `ot-diart`, the benches): a model runtime or a port with parity tests. A change
  to what a model computes goes here. These crates name no engine crate (the Whisper bench is
  the one written exception), so they can be measured alone. Keep them leaf and generic.
- **Kernel artefacts** (`ot-*-ptx-sm*`): generated. Never edit one by hand; see the kernel
  workflow below.

## Rules

- **A new crate or a new workspace edge** is three edits in one commit: the member list in
  `engine/Cargo.toml`, a row in `allowed_internal()` with the reason as a comment, and the row in
  the README table. The layering test fails on any one missing.
- **Every member manifest carries `[lints] workspace = true`.** The layering test checks it. A
  lint is fixed, not allowed; a crate never loosens a workspace lint.
- **Dependencies are exact pins** (`=x.y.z`) in `[workspace.dependencies]`; a crate says
  `name.workspace = true`. Name the docs page read in the commit message.
- **Build output stays outside the tree.** Export
  `CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<name>`, one per lane, and delete it with
  `cargo clean --target-dir <dir>` when the work merges. A target dir reaches tens of GB.
- **Use `--locked`** on every cargo command, except while a local path patch is active (below).
- **Features are off by default.** `kernels`, `cuda`, `cuda-rtx30`, `cpu` gate code the default
  build never compiles; the clippy and doc gates run once per image feature set, so check the
  leg your change touches.
- **Media tests use the pinned test FFmpeg**, never the host's:
  `OT_ENGINE_TEST_FFMPEG="$(scripts/engine/engine-test-ffmpeg.sh)" cargo test ...`.

## Kernel workflow

Kernel sources live in `engine/kernels/` (its own workspace, on the pinned cuda-oxide
toolchain). The PTX, cubins, per-area manifests and the `ot-*-ptx-sm*` crates are build output
that is committed.

1. Edit the kernel source and, for a new area, `engine/kernels/manifest.toml`.
2. `cargo xtask kernels embeds` regenerates the embed modules.
3. `cargo xtask kernels build` runs only in the pinned builder image
   (`engine/Dockerfile.kernel-builder`); it writes the artefacts and flips the area to
   `built`. `build-cubins` rebuilds cubins from the committed PTX as the byte-for-byte proof.
4. `cargo xtask kernels check` (no GPU) must pass: hashes, entry points, embeds, and that no
   image turns on the kernels of an area still `source-only`.

The steps, the pins and the cuda-oxide traps: `docs-site/docs/developer-guide/engine-kernels.md`.

## Upstream patch workflow

Patches to `scriptrs`, `speakrs` and `cudakit` that upstream has not merged are files under
`engine/upstream/patches/`, each with its sha256 in `engine/upstream/pins.toml`. No fork is
published and `engine/Cargo.toml` never names a path.

- Apply them with `cargo xtask upstream vendor` (after `cargo fetch --locked`); the image build
  does the same.
- To change a patch: work in a local clone, regenerate the patch file and its sha256, update
  `engine/upstream/UPSTREAM_PRS.md`.
- Tests that load the speakrs models need the patched crate: run them through
  `cargo xtask patched <cargo args...>`, which vendors, patches and restores `Cargo.lock`.
- Never commit a `Cargo.lock` changed by a path patch, and never the git-ignored `engine/.cargo/patches.local.toml`.

## GPU test rules

- GPU tests are `#[ignore]`d or env-gated: a plain `cargo test` passes or skips without a card.
  Run them with `scripts/test/run-diarization-gpu-tests.sh`, not by hand.
- Set `CUDA_DEVICE_ORDER=PCI_BUS_ID` beside every `CUDA_VISIBLE_DEVICES`: CUDA's default order
  is fastest first, which is not nvidia-smi's.
- `OT_FORBIDDEN_GPUS` names the cards the tests must refuse; the repository's scripts pass it.
  On this host GPU 0 is never opened.
- One GPU run at a time, with `--test-threads=1`. Never signal a CUDA process; stop its
  container.
- A lane runs no GPU test: list it as pending the wave run.

## Checks to run

```bash
cd engine && cargo test -p ot-engine-server --test layering --locked   # crate map, layering, lints
scripts/engine/engine-cargo-hook.sh fmt      # also clippy | test | doc | deny | shear | kernels
scripts/dev/lane-check.sh                 # the repository's fast guards
```

`fmt`, `clippy`, `shear` and `kernels` run at commit; `test`, `doc` and `deny` at push.
