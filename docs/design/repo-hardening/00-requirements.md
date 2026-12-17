# Repo hardening: requirements (owner, 2026-12-13; R15-R18 added 2026-12-17)

This is the single list every plan, work item and review checks against. A requirement changes only when the owner changes it.

## R1. Scope: a whole-repo review and organisation
A thorough review, setup, processing and organisation of the whole repo:
- docs, scripts and code: the Python backend, the Svelte frontend, and the Rust engine crates inside the repo;
- containers: Dockerfiles and compose;
- the repo setup itself.

The repo must work as a professional application for:
- **new users and homelab users:** install, get transcripts, update, back up;
- **developers:** find their way around and contribute;
- **advanced users and small businesses:** deploy properly with auth/SSO, PKI, scaling, multi-GPU, Kubernetes, backups and compliance.

## R2. Drift fixed in every language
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
  - nothing cloud-specific (cloud-provider-specific deployment is out of scope for this repository);
  - values mapped onto the deployment footprints.
- **Verification is REQUIRED, end to end:**
  1. static: helm lint, kubeconform, ct lint;
  2. a CPU install on local k3d/kind, then an e2e smoke: upload one short file from the licensed public test corpus, it reaches COMPLETED with segments and speakers, search finds it, uninstall;
  3. a GPU install on k3d with the NVIDIA runtime and device plugin, on one GPU that the test reserves by UUID, never a GPU another workload is using. Run the same e2e and prove the engine used the GPU.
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
- The plans are thorough enough that each phase can be implemented without another planning pass. A small, bounded deep-dive is allowed only when it names what to measure and what decides it.
- Every work item has:
  - owned files (no two work items write the same file);
  - ordered steps;
  - checks;
  - a guard;
  - done-when.
- Nothing ships that does not work. Each phase has real, falsifiable tests.

## R12. Process and standards
- **Order and merging:**
  - phase order with handoffs;
  - no file moved twice;
  - parallel work items only on disjoint files;
  - one full test run per merged batch;
  - an independent review after each phase.
- **Owner holds:**
  - UX/frontend items wait for the owner's UX audit;
  - work starts only on the owner's go.
- **Standing standards, applied and checked:** the maintainers' coding standards (database, API, Python, Rust, Svelte, shell, Docker), applied through the root and nested `CLAUDE.md` files and the hooks.
  - SQL only in the repository layer; thin handlers; long work in the job queue.
  - Fix findings, never silence them.
  - No compat shims for internal code (user-facing contracts follow R10).
  - Delete the old path when replacing one.
  - Stack only through `./opentr.sh`; never kill processes; worktrees in `.claude/worktrees/`.
  - Conventional commits with one scope; never `--no-verify`.
  - Docs and established libraries before hand-rolling, with cites.
- Branch: everything lands on `release/v0.7.0` through merge commits (`--no-ff`). Release and rehearsal run once, after all hardening and UX changes are in.

## R13. Quality and security gates
- **Gates run in pre-commit, the test scripts and CI alike.** Each one is proven by watching it fail on a planted defect.
- **Most gates already exist:** Rust workspace lints with `allow_attributes_without_reason = "deny"`, clippy with warnings denied, cargo-shear, cargo-deny, knip, vulture, ESLint and Prettier, ruff and mypy, the duplicates ratchet, `noUnusedLocals`/`noUnusedParameters` in the TypeScript ratchet config.
- **Close the gaps:**
  - knip in `--production` mode (exports only tests use);
  - a ratcheted check for unused Rust `pub` items (narrow to `pub(crate)` so rustc's `dead_code` fires);
  - a check that every backend endpoint and Celery task has a caller and a test;
  - Rust and shell in the duplicates ratchet.
- **Cleanup rules:** split cleanups by area; no `_unused` renames or blanket ignores; delete, or keep with a written reason; a bug found while cleaning is fixed with a test.
- **Security:**
  - dependency audits block on critical and high: pip-audit, `npm audit --audit-level=high` for the frontend and the docs site, cargo-deny;
  - any ignore lives in one allowlist with the advisory id, a reason and an expiry;
  - the release preflight refuses a tree with a known critical or high advisory;
  - Dependabot covers every ecosystem with grouped security updates;
  - Trivy on release images;
  - secret scanning on for the public repo.
- **Open advisories are fixed first,** before the phases begin.

## R14. Follow established guidelines, cited
Every structural decision and work item follows a recognised published guideline, book or official doc, and cites it, rather than inventing a convention. Examples:
- the Compose, Docker, Cargo and Helm official docs;
- Helm best practices;
- Diátaxis for docs;
- the Twelve-Factor App for configuration;
- Keep a Changelog and Semantic Versioning;
- OpenSSF Scorecard and Best Practices for repo security posture;
- Google's engineering-practices code review guide;
- each language's style guide.

Where guidelines disagree, the plan says which one it follows and why.

## R15. Full clean-up, not frozen debt
- Every ratchet baseline under `scripts/guards/baselines/` reaches zero entries by the end of this work, and every baseline a new guard adds does too.
- Each phase burns the baselines of the area it touches. The plan names, per baseline file, the work item that empties it and the phase ([plan 15](15-cleanup-to-zero-and-gates.md)).
- The only survivors are allowlist entries with a written reason that a phase review accepted.
- Existing suppressions are audited in every language (`noqa`, `type: ignore`, `nosec`, `eslint-disable`, `stylelint-disable`, `#[allow]` and `#[expect]`, `shellcheck disable`, and the rest): each is removed by fixing the code, or kept with a coded reason.
- A finding is never silenced to empty a baseline.

## R16. Hooks pass on all the code
- The pre-commit hooks for formatting, linting, type checks, dead code, duplication, complexity and the other industry-standard checks pass on the **whole repo**, in both tiers:
  - `scripts/safe-precommit.sh run --all-files`;
  - `scripts/safe-precommit.sh run --all-files --hook-stage pre-push`.
- That run is the exit gate of every phase, on the integration branch. A work item still runs hooks on the files it touched only.
- Every language in the repo has a formatter, a linter, a dead-code check and a duplication check: Python, TypeScript and Svelte, Rust, shell, Dockerfiles, Compose and YAML, SQL and migrations, Markdown. A gap is filled with an established tool, citing its official docs.

## R17. Organisation
- Files, folders, code and scripts are fully organised.
- The backend, the frontend and `scripts/` each have a written layout standard: folders by concern, naming, and where a new file goes ([layout standards](00-layout-standards.md)). A layout guard enforces each one.
- The move ledger covers each of those trees completely: every tracked path has a row (keep, move or delete), not a sample.

## R18. Fix what is broken today, and prove the app works
- **Inventory first.** Phase 0 lists every known red or broken thing: failing and skipped tests, findings frozen in baselines, open `TODO` and `FIXME` markers, and known-broken paths (the 0.6.x updater among them). Each row names the work item that **fixes** it; a guard alone does not close a row.
- **Every phase exit proves the app works.** Beside the whole-repo hooks (R16), each phase exit runs a functional proof on a stack started from a clean checkout: upload, transcript, speakers, search, export, the admin and sign-in paths, and the browser smoke. The plan names the suite that proves each one, per phase.
- **The work ends with one gated test round, in this order:**
  1. G0: hooks on all files, the release checks, the image build with its scan, the database tier;
  2. the full round: installs, the upgrade from the last release, GPU, browser;
  3. one fix round;
  4. the final build and install.
- Nothing is tagged until the owner has driven the app.
