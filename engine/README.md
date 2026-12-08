# OpenTranscribe engine

The Rust media pipeline of v0.8.0: a Cargo workspace (crate map and layering:
`crates/ot-engine-server/tests/layering.rs`). Gates: `scripts/engine-cargo-hook.sh
fmt|clippy|test|doc|deny`, run by the `engine-*` pre-commit hooks and by
`.github/workflows/engine.yml`. Build output goes outside the tree, for example
`CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<name>`, and `cargo clean` removes it.

## The FFmpeg the tests run against

The media tests make their fixtures with `-f lavfi`, which the image's FFmpeg (the `engine`
profile of `backend/docker/ffmpeg.sh`) does not have. They run against its `test` profile: the
same pinned release and configure flags plus the lavfi device and the few encoders, muxers and
filters the fixtures name (never shipped). `scripts/engine-test-ffmpeg.sh` builds it through the
image's own FFmpeg stage, once per version of `ffmpeg.sh`, and prints its path;
`scripts/engine-cargo-hook.sh test` and CI export that as `OT_ENGINE_TEST_FFMPEG`. Running a
single test by hand: `OT_ENGINE_TEST_FFMPEG="$(scripts/engine-test-ffmpeg.sh)" cargo test ...`. A host FFmpeg (even a 9.1 snapshot build such as `n9.1-12-g...`) is not the pin: the engine
refuses any version string but the exact release, and the real-ingest tests stop with a message naming this script.
The host's own ffmpeg is never used.

## Which GPU the engine opens

On a machine with mixed cards CUDA's device order can differ from nvidia-smi's: CUDA defaults to
`CUDA_DEVICE_ORDER=FASTEST_FIRST`, nvidia-smi, NVML and Docker `device_ids` use PCI bus order,
so `CUDA_VISIBLE_DEVICES=1` with the order unset can open a faster card in another slot rather
than nvidia-smi's card 1. Set `CUDA_DEVICE_ORDER=PCI_BUS_ID` beside every host-side
`CUDA_VISIBLE_DEVICES` (`backend/tests/unit/test_cuda_device_order_guard.py` holds the scripts to
it). The engine does not rely on that: `ot_engine_gpu::DeviceSelection` reads the ordinal's PCI bus
id and UUID from the driver (no context), finds the same card in NVML by PCI bus id, and refuses
it when it is a forbidden card (none by default; a host index, PCI bus id or UUID) or not the
card the configuration or `CUDA_VISIBLE_DEVICES` names, with an error that names both. Inside
a container NVML numbers only the cards it was given, so there the forbidden and intended cards
must be named by PCI bus id or UUID; a host index fails closed. Check a mapping without opening a
device with `python3 scripts/gpu-device-order-probe.py`.

The config keys are `[gpu] declared` (the card this engine must run on; empty declares none) and
`[gpu] forbidden` (a list of cards that must never be opened; default none: which cards a host
keeps for other work is that host's rule, not the product's). Both take a host index, a PCI bus id
(`00000000:04:00.0`) or a `GPU-` UUID, and a malformed entry is rejected when the configuration
loads (`config check`, `serve`). `ot_engine_server::card_rules::CardRules` parses them with the
guard's own `CardRef` and runs `DeviceSelection::resolve_refusing`, so declared and forbidden are
matched by the one matcher in `ot-engine-gpu`. The compose overlay exports
`OT_ENGINE__GPU__DECLARED` and `OT_ENGINE__GPU__FORBIDDEN` as PCI bus ids read from nvidia-smi for
`ENGINE_GPU_DEVICE_ID` and `OT_FORBIDDEN_GPUS`, so `--gpu-device N` moves both.

The engine's GPU tests (`real_device`, the `ot-whisper`, `ot-encoder`, `ot-engine-text` and
`ot-engine-playback` GPU legs, `ot-whisper-bench`) refuse the cards `OT_FORBIDDEN_GPUS` names
(`nvidia-smi` indices, `ot_engine_core::gpu_guard`); unset, they forbid none, so a host with one
card runs them as they are. A host that keeps a card for other work sets it, with
`CUDA_DEVICE_ORDER=PCI_BUS_ID`, and the repository's scripts that run these tests pass it.

## The VAD

`ot-engine-vad` runs Silero v6 natively on the CPU: a port of scriptrs' Silero (Apache-2.0, named in
`NOTICE`), in safe Rust, with no ONNX Runtime and no runtime library to ship. The weights are read
from the model file faster-whisper 1.2.1 ships (`silero_vad_v6.onnx`) by decoding its protobuf, so
the probabilities are v0.7.0's; the file is checked against its sha256 at load, lives in the model
volume and is never committed (`ot-engine models pull --set vad` fetches it at the pinned commit). The other published v6 weights (`silero-vad` 6.2.x) differ in every
layer and are not used. The crate docs of `ot-engine-vad` give the decision; the parity target is
`scripts/model_parity/run-model-parity.sh --model silero-vad`.

## Patched upstream crates

Where a patch to `scriptrs`, `speakrs` or `cudakit` is ready but not merged upstream, the engine
builds against the crates.io package plus the patch files committed under `upstream/patches/`,
never a published fork (project decision of 2026-12-05; the ledger is
`upstream/UPSTREAM_PRS.md`, the machine-readable pins `upstream/pins.toml`). `engine/Cargo.toml`
never names a path: the patched source is handed to Cargo as a `[patch.crates-io]` override at
build time.

- **The patched source** comes from `cargo xtask upstream vendor --registry-src <cargo registry
  src> --out <dir>`: for every ledger crate with patches it copies the crates.io package Cargo
  already fetched (at the version and checksum `Cargo.lock` pins; run `cargo fetch --locked`
  first) to `<dir>/<crate>`, checks each patch file against its `pins.toml` sha256, refuses an
  unlisted one, and applies them in ledger order with `git apply`. No clone and no host path.
  A crate that sits in a subdirectory of its repository (`package_dir`, such as cudakit's
  `crates/cudakit`) gets only the changes under that directory; the rest of the patch (a
  changelog, a guide) is upstream's and is not in the crates.io package.
  A crate at the repository root whose package leaves out other parts of the repository (the
  Python bindings and developer tools of scriptrs) lists them as `outside_package`; `vendor`
  skips the changes under them, and a patch that touches a path the package lacks and the ledger
  does not name still fails the vendor.
- **The image** (`engine/docker/Dockerfile`) does exactly that in its build stage, so a plain
  `docker build`, `scripts/engine-image-build.sh` and compose's `build:` (`./opentr.sh start dev
  --with-engine`) all build the patched crates reproducibly. A patched build runs `--offline`
  instead of `--locked` (a path patch drops the crate's registry source from `Cargo.lock`) and
  fails if any other lock entry moved.
- **Developing a patch.** A local clone (by default `../<crate>` beside this repository, the
  `local_clone` of `upstream/pins.toml` under `$OT_UPSTREAM_CLONES`; branch `ot/v080-<topic>`)
  replaces the committed patches for one image build:
  `ENGINE_PATCH_SCRIPTRS=../scriptrs scripts/engine-image-build.sh` passes it as the
  named build context `scriptrs-src` (docker docs: "Named contexts", buildx `--build-context`),
  and the image label `org.opentranscribe.engine.patched-crates` records its branch and commit
  (`-dirty` with uncommitted changes); the label is empty for a build of the committed patches.
  Regenerate the patch file and its `pins.toml` sha256 before committing.
- **Local cargo builds** of a feature that needs a patched API (`parakeet`, so `cuda-rtx30` and
  `cuda`) vendor once and point the git-ignored `engine/.cargo/patches.local.toml` (included by
  `engine/.cargo/config.toml`) at the result:

  ```bash
  cargo fetch --locked
  cargo xtask upstream vendor --registry-src ~/.cargo/registry/src --out ../.claude/tmp/patched
  ```

  ```toml
  [patch.crates-io]
  scriptrs = { path = "<absolute path of the repository>/.claude/tmp/patched/scriptrs" }
  ```

  A path patch changes that crate's source in `Cargo.lock`, so do not use `--locked` while
  patched, and do not commit the lock file change. `cargo tree -i scriptrs` shows which source
  was used.
- **Loading the speakrs models** needs the patched speakrs too: U16 changes how a short
  window is embedded, and `ot-engine-diar` refuses a speakrs without it at load
  (`src/recipe.rs`), so the engine never reports the new voiceprint identity for vectors of the
  old space. The model tests and the bank producer therefore run through
  `scripts/lib/engine-patched-cargo.sh <engine dir> <scratch dir> <cargo args...>`, which
  vendors the patches, passes them as command-line `[patch]`es and restores `Cargo.lock`.
- **CI** builds and tests against crates.io with `--locked` and skips the features that need a
  patched API; the checker's `--online` mode proves that the patch files alone reproduce the
  branch from `upstream_commit`, and the image build proves they apply to the crates.io package.
