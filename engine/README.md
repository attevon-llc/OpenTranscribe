# OpenTranscribe engine

The Rust media pipeline of v0.8.0: a Cargo workspace (crate map and layering:
`docs/design/v080_opt_wave1_plan.md` section 2.1). Gates: `scripts/engine-cargo-hook.sh
fmt|clippy|test|doc|deny`, run by the `engine-*` pre-commit hooks and by
`.github/workflows/engine.yml`. Build output goes outside the tree, for example
`CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<lane>`, and `cargo clean` removes it.

## Which GPU the engine opens

On this host CUDA's device order differs from nvidia-smi's: CUDA defaults to
`CUDA_DEVICE_ORDER=FASTEST_FIRST`, nvidia-smi, NVML and Docker `device_ids` use PCI bus order,
so `CUDA_VISIBLE_DEVICES=1` with the order unset is the A6000 at 84:00 (nvidia-smi 2), not the
3080 Ti at 04:00 (nvidia-smi 1). Set `CUDA_DEVICE_ORDER=PCI_BUS_ID` beside every host-side
`CUDA_VISIBLE_DEVICES` (`backend/tests/unit/test_cuda_device_order_guard.py` holds the scripts to
it). The engine does not rely on that: `ot_engine_gpu::DeviceSelection` reads the ordinal's PCI bus
id and UUID from the driver (no context), finds the same card in NVML by PCI bus id, and refuses
it when it is the forbidden card (host card 0 by default; a PCI bus id or UUID also works) or not
the card the configuration or `CUDA_VISIBLE_DEVICES` names, with an error that names both. Inside
a container NVML numbers only the cards it was given, so there the forbidden and intended cards
must be named by PCI bus id or UUID; a host index fails closed. Check a mapping without opening a
device with `python3 scripts/gpu-device-order-probe.py`.

The config keys are `[gpu] declared` (the card this engine must run on; empty declares none) and
`[gpu] forbidden` (a list of cards that must never be opened; default `["0"]`). Both take a host
index, a PCI bus id (`00000000:04:00.0`) or a `GPU-` UUID, and a malformed entry is rejected when
the configuration loads (`config check`, `serve`). `ot_engine_server::card_rules::CardRules`
parses them with the guard's own `CardRef` and runs `DeviceSelection::resolve` once per forbidden
card, so declared and forbidden are matched by the one matcher in `ot-engine-gpu`. The compose
overlay exports `OT_ENGINE__GPU__DECLARED` and `OT_ENGINE__GPU__FORBIDDEN` as PCI bus ids read from
nvidia-smi for `ENGINE_GPU_DEVICE_ID` and `OT_FORBIDDEN_GPUS`, so `--gpu-device N` moves both.

## The VAD and ONNX Runtime

`ot-engine-vad` runs Silero v6 on the CPU through ONNX Runtime (feature `vad-ort`, on with `cpu`,
`cuda-rtx30` and `cuda`). The `ort` crate is built with `load-dynamic`: the build neither
downloads nor links ONNX Runtime, and the engine opens `libonnxruntime.so` (1.17 or newer) at run
time from `SileroOptions::ort_library`, else `ORT_DYLIB_PATH`, else the loader path. An image that
serves ASR must therefore ship the library and set `ORT_DYLIB_PATH`. The model is faster-whisper
1.2.1's `silero_vad_v6.onnx`, checked against its sha256 at load; it lives in the model volume and
is never committed. The decision and why no Silero crate is used: the crate docs of
`ot-engine-vad`.

## Patched upstream crates

Where a patch to `scriptrs`, `speakrs` or `cudakit` is ready but not merged upstream, the engine
builds against a local clone, never a published fork and never a push (owner decision
2026-12-05; the ledger is `upstream/UPSTREAM_PRS.md`). `engine/Cargo.toml` never names a host
path: the clone is handed to Cargo as a `[patch.crates-io]` override at build time.

- **Local builds.** Create the git-ignored `engine/.cargo/patches.local.toml` (the committed
  `engine/.cargo/config.toml` includes it when present):

  ```toml
  [patch.crates-io]
  scriptrs = { path = "/mnt/nvm/repos/scriptrs" }
  ```

  Or pass it once: `cargo build --config 'patch.crates-io.scriptrs.path="/mnt/nvm/repos/scriptrs"'`.
  A path patch changes that crate's source in `Cargo.lock`, so do not use `--locked` while
  patched, and do not commit the lock file change. `cargo tree -i scriptrs` shows which source
  was used.
- **The image.** `scripts/engine-image-build.sh` passes each clone as a named build context
  (`--build-context scriptrs-src=<path>`; docker docs: "Named contexts", buildx
  `--build-context`). One variable per crate chooses the path: `ENGINE_PATCH_SCRIPTRS`,
  `ENGINE_PATCH_SPEAKRS`, defaulting to `/mnt/nvm/repos/<crate>` when that directory exists; set
  a variable to the empty string to build that crate from crates.io. The Dockerfile mounts the
  context read-only and uses a command-line `--config 'patch.crates-io.<crate>.path=...'`. The
  image label `org.opentranscribe.engine.patched-crates` records each crate's branch and commit
  (`-dirty` if the clone had uncommitted changes); it is empty for a crates.io build.
- **Compose** (L1-F's service): give the same contexts under the service's build section:

  ```yaml
  build:
    context: .
    dockerfile: engine/docker/Dockerfile
    additional_contexts:
      scriptrs-src: ${ENGINE_PATCH_SCRIPTRS:-/mnt/nvm/repos/scriptrs}
    args:
      ENGINE_PATCHED_CRATES: ${ENGINE_PATCHED_CRATES:-}
  ```

  Compose cannot compute the commit for the label; build through the script when the label
  matters. A context path that does not exist is an error in compose, so a host without the
  clone leaves the `additional_contexts` entry out.
- **CI** cannot see local clones. `engine.yml` builds and tests against crates.io and skips
  anything that needs a patched API; a feature that depends on a patch is exercised only in the
  local and wave runs.
