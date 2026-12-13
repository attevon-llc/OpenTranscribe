# 04 Repo root, scripts and configuration

## Goal
A first-time visitor sees a short, readable repo root. A homelab user installs with one command,
sets a handful of settings, and has a `doctor` command when something is wrong.

## Evidence
- The root has 82 tracked entries: 62 files, 37 of them `docker-compose*.yml`, plus two management scripts
  (`opentr.sh` at 3,770 lines for developers, `opentranscribe.sh` at 2,342 lines for users) and `setup-opentranscribe.sh`.
- `scripts/` has 215 top-level entries.
- `.env.example` has 294 settings. Many are already DB-backed admin settings, or always shadowed (#566, #1206).
- The install was broken for 22 days earlier this year (#683). That shows how fragile the surface is.

## Scope
The root layout, the compose files, the management CLIs, `scripts/`, `.env` and the install path.
Sizes and profiles are plan 05; this plan gives them a home.

## Approach
1. **Compose.**
   - Move the overlays to `deploy/compose/`.
   - Fold the test and optional ones into Compose **profiles**, and use the `include:` top-level element where a file only adds services.
   - Docs to read first: the Compose `profiles`, `include`, merge and `extends` pages.
   - Target: the root keeps one `compose.yaml` (or none, with the CLI pointing at `deploy/`).
2. **Two CLIs, one core.**
   - The dev (`opentr.sh`) and user (`opentranscribe.sh`) scripts share one library, and each command lives once.
   - Consider a typed CLI (Python Typer or Rust clap) with `--help`, tests and shell completion, instead of 6K lines of bash.
   - Decide in the detail plan, with the cost.
3. **`scripts/` by purpose:** `scripts/{dev,test,release,ops,bench,data}/`, with a README index. Delete scripts no CI job, hook or doc calls (a script can list them).
4. **Settings in tiers.**
   - `.env` keeps only what must exist before the app starts: about 20 basic settings, such as ports, data paths, GPU and secrets.
   - Everything else is an admin setting with a coded default (finish #566 and #1206), or an "advanced" file that is generated and documented.
5. **Install and doctor.**
   - One installer path.
   - A `doctor` command that checks Docker, the GPU and driver, disk, ports, model cache and engine health, and prints fixes.
6. **Guard:** a root-entry allowlist test, a settings-count ratchet, and a test that every documented command exists.

## Lanes
- ROOT-1: inventory and move map (read-only; lists every path and every reference to it).
- ROOT-2: compose move and profiles.
- ROOT-3: CLI core.
- ROOT-4: `scripts/` reorganisation.
- ROOT-5: settings tiers.
- ROOT-6: installer and doctor.

## Done when
- The root lists at most about 20 entries.
- A fresh install works from the README in one command on a clean machine (rehearsal scenario).
- `.env.example` basic tier is 25 lines or fewer.
- Every moved path is updated in the docs, the hooks and CI, with the guard green.

## Depends on
02, so the moves are covered by fast tests. Plan 05 builds on its layout.
