# OpenTranscribe engine

The Rust media pipeline of v0.8.0: a Cargo workspace (crate map and layering:
`docs/design/v080_opt_wave1_plan.md` section 2.1). Gates: `scripts/engine-cargo-hook.sh
fmt|clippy|test|doc|deny`, run by the `engine-*` pre-commit hooks and by
`.github/workflows/engine.yml`. Build output goes outside the tree, for example
`CARGO_TARGET_DIR=<repo>/.claude/tmp/cargo-target/<lane>`, and `cargo clean` removes it.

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
