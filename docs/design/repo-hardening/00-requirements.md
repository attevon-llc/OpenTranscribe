# Repo hardening: requirements (owner, 2026-12-13)

This is the single list the planner, the validator, every execution lane and every review checks against. A requirement changes only when the owner changes it.

## R1. Scope: a whole-repo review and organisation
A thorough review, setup, processing and organisation of the whole repo:
- docs, scripts and code: the Python backend, the Svelte frontend, and the Rust engine crates inside the repo;
- containers: Dockerfiles and compose;
- the repo setup itself.

The repo must work as a professional application for:
- **new users and homelab users:** install, get transcripts, update, back up;
- **developers:** find their way around and contribute;
- **advanced users and small businesses:** deploy properly with auth/SSO, PKI, scaling, multi-GPU, Kubernetes, backups and compliance.

## R2. Agent drift fixed in every language
Find and fix outdated, repeated and duplicated code, and functions that should be properly abstracted, in Python, Rust, TypeScript/Svelte and shell. Each fix ships with a guard (a ratchet, hook or test) so the drift cannot return.

## R3. Root README
- A short, inviting landing page:
  - what OpenTranscribe is;
  - a neutral screenshot or GIF;
  - its key strengths;
  - a quickstart of three steps or fewer;
  - links to the docs site.
- It has a line budget, about 60–80 lines, enforced by a guard.
- The offline/air-gapped README moves to the docs site, with a pointer.
- Every other README in the repo is concise and to the point.

## R4. Compose files and repo root
- At most one compose file at the repo root, or none.
- The rest are organised (for example under `deploy/`), using Compose profiles and `include:`.
- The repo root is short and readable, held to a root-entry allowlist that a guard enforces.

## R5. A small `.env`
- If a setting lives in the backend as a DB-backed admin setting with a coded default, it is not in `.env`.
- `.env` keeps only what is needed before the database and app start: secrets, DB/storage bootstrap, ports, data paths, GPU selection.
- Every setting that can be done in the UI is done in the UI: admin settings pages, with i18n in all 12 locales.
- Dead and shadowed variables are deleted.
- Advanced/ops variables go to a documented reference page, not the user's file.
- The shipped `.env.example` is short, with a target line count enforced by a guard.

## R6. Docs site
- Lean, accurate, concise: each page gives the clear information its section needs, with screenshots wherever a UI is involved. Public images are neutral: no real names, people or personal data.
- The structure is derived from the content that exists, not limited to a fixed list. It includes at least:
  - homelab;
  - developers;
  - advanced (with Kubernetes/Helm, multi-GPU, scaling, deployment footprints, observability, offline);
  - small business;
  - authentication.

  Add more sections where the content calls for them, for example: end users of the app, org admins vs platform admins, integrations/API, troubleshooting/FAQ, privacy/legal/compliance, and reference.
- A page-by-page triage list: keep / merge / split / cut / move.
- Density standards: one task per page, a page budget, tables over prose. Guards check page length, links and paths.
- Every doc matches the shipped app. No removed component is named except under an archive heading.

## R7. Acknowledgements
A docs-site page, plus a short README pointer, credits the main projects and repositories OpenTranscribe is built on, with their licences. It is generated or checked from real data (the licence/SBOM reports, `NOTICE`, the engine model manifest, the in-app About/credits source), not a second hand-kept list.

## R8. Kubernetes / Helm
- A basic, vendor-neutral Helm chart for advanced users:
  - generic Kubernetes only (storage class, ingress, secrets, NVIDIA GPU requests);
  - nothing cloud-specific (the managed cloud deployment lives in a separate repo);
  - values mapped onto the deployment footprints.
- **Verification is REQUIRED, end to end:**
  1. static: helm lint, kubeconform, ct lint;
  2. a CPU install on local k3d/kind, then an e2e smoke: upload an AMI file, it reaches COMPLETED with segments and speakers, search finds it, uninstall;
  3. a GPU install on k3d with the NVIDIA runtime and device plugin, on GPU 1 only. Run the same e2e and prove the engine used the GPU.
- Teardown on every exit.
- The tests are wired into the existing test matrix and release stages, not a parallel harness.
- CI runs the static checks, and the CPU install where the runners allow it.

## R9. Deployment footprints
Homelab footprints with merged workers and few containers, using every CPU core and the GPU on one machine, up to a scale-out footprint with one container per queue. The installer suggests a footprint, and each footprint is proven by a rehearsal scenario with a measured row in the docs.

## R10. Existing users keep working
- **Inventory every user-facing contract:**
  - `opentranscribe.sh` / `setup-opentranscribe.sh` commands and flags;
  - compose paths;
  - `.env` names;
  - volumes and data paths;
  - image names, ports and docs links.
- **Per contract, in this order of preference:**
  1. keep it stable;
  2. migrate it automatically in the update path (backup first, idempotent);
  3. deprecation warning plus a dated removal;
  4. breaking change in the release notes with manual steps (last resort).
- A value an existing user set in `.env` for a setting that moves is honoured on upgrade.
- The upgrade from v0.6.1 is proven by extending the existing release-rehearsal upgrade scenarios.

## R11. Execution-ready plans
- The plans are thorough enough that Sonnet or Opus lanes implement each phase without another planning pass. A small, bounded deep-dive is allowed only when it names what to measure and what decides it.
- Every lane has:
  - owned files (no two lanes write the same file);
  - ordered steps;
  - checks;
  - a guard;
  - done-when.
- Nothing ships that does not work. Each phase has real, falsifiable tests.

## R12. Process and standards
- **Order and merging:**
  - phase order with handoffs;
  - no file moved twice;
  - parallel lanes only on disjoint files;
  - one test wave per merged batch;
  - an Opus review after each phase.
- **Owner holds:**
  - UX/frontend items wait for the owner's UX audit;
  - work starts only on the owner's go.
- **Standing standards, applied and checked:** `~/.claude/CLAUDE.md` "Code standards", `~/.claude/rules/*.md`, the root and nested `CLAUDE.md` files.
  - SQL only in the repository layer; thin handlers; long work in the job queue.
  - Fix findings, never silence them.
  - No compat shims for internal code (user-facing contracts follow R10).
  - Delete the old path when replacing one.
  - Stack only through `./opentr.sh`; never kill processes; worktrees in `.claude/worktrees/`.
  - Conventional commits with one scope; never `--no-verify`.
  - Docs and established libraries before hand-rolling, with cites.
- Branch: everything lands on `release/v0.7.0` through lanes merged `--no-ff`. Release and rehearsal run once, after all hardening and UX changes are in.
