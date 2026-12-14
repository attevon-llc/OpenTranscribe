# 03 Dependencies and supply chain

- Status: planned
- Requirements: R1, R2, R7, R13, R14 ([list](00-requirements.md))
- Depends on: 04, 11
- Work items: DEP-1, DEP-2, DEP-3, DEP-4, DEP-5

Issue #1399. Decisions: [D6 item 8](00-structural-decisions.md). Contract:
[C12](README.md#upgrade-and-compatibility) (image names do not change).

Sources: PEP 735 dependency groups (<https://peps.python.org/pep-0735/>); pip hash-checking mode
(<https://pip.pypa.io/en/stable/topics/secure-installs/>); OpenSSF Scorecard checks
(<https://github.com/ossf/scorecard/blob/main/docs/checks.md>): Pinned-Dependencies,
Dependency-Update-Tool, Vulnerabilities, Token-Permissions.

## Goal

Ship only the packages the app uses, each with a known licence and a pinned, scanned version, and
credit the projects the app is built on from that same data.

## Measured

| What | State |
|---|---|
| Python requirements | 7 files, 963 lines (`requirements.txt` 285); no lock file with hashes |
| Unused-package guards | `guard-deptry` (Python), `guard-knip` (npm, baseline empty), `engine-shear` (Rust) all exist |
| Licence gates | npm: `license-gate-npm` hook. Rust: `engine-deny` and a generated `engine/THIRD_PARTY_LICENSES.md`. Python: a classifier and CSV report exist (`scripts/check-licenses.py`), not a commit gate |
| Scans | CodeQL, dependency review, OSV, Scorecard and a scheduled security scan workflow exist; SBOM report script exists |
| Credits | `NOTICE` (240 lines, by hand); the About view's credits are links written in `AboutModal.svelte`; models and their licences are in `engine/models/manifest.toml` |
| Old-engine leftovers | `requirements-test.txt` pins a scoring library from the old stack; legitimate if the scoring tests still use it |

## Work items

### DEP-1 What is installed and why (R1)

- **Owns:** `inventory/dependencies.md`.
- **Steps:**
  1. Run the three unused-package guards and record their state.
  2. For each of the 7 requirements files: who installs it (Dockerfile, CI, docs) and which
     packages appear in more than one with different pins.
  3. Packages that served only the removed Python engine: import search over `backend/app`.
  4. The three licence paths: what each covers and what it misses.
- **Done:** a removal list and a target file set, each row with its consumer.

### DEP-2 Fewer manifests (R1, R2)

- **Owns:** `backend/requirements*.txt`, `backend/pyproject.toml` dependency tables, the
  Dockerfile lines and CI steps that install them.
- **Steps:**
  1. Read the Python packaging guide on dependency groups (PEP 735) and the pip docs on hash
     checking. Cite the pages.
  2. Remove the packages on DEP-1's list.
  3. Collapse to the target set from DEP-1. Runtime files the images install keep their names
     unless every consumer changes in the same commit.
- **Checks:** `guard-deptry`; the requirements-resolve check, which also runs the advisory audits
  so a consolidation cannot undo a security pin; image build is pending the full test run.
- **Guard:** a test that every requirements file has a consumer.
- **Done:** fewer files, no unused package, image sizes recorded before and after.

### DEP-3 One licence gate per ecosystem, SBOM per image (R1, R7)

- **Owns:** `scripts/check-licenses.py`, `scripts/lib/license_*.py`, the hook entries for them,
  the SBOM step of the release scripts.
- **Steps:**
  1. Make the Python licence check a commit gate on requirements changes, with the same policy
     file as the npm gate.
  2. Regenerate the licence report from the gate, never by hand.
  3. Attach an SBOM to each release image in the existing scan stage.
- **Checks:** plant a package with a denied licence in a fixture; the gate fails.
- **Guard:** the three gates; a test that the report's version equals `VERSION`.
- **Done:** a denied licence cannot be committed in any of the three ecosystems.

### DEP-4 Acknowledgements from real data (R7)

- **Owns:** new `frontend/src/lib/data/credits.json`, the credits section of
  `frontend/src/components/AboutModal.svelte`, new `scripts/build/generate-acknowledgements.py`,
  `docs-site/docs/legal/acknowledgements.md`, `NOTICE`, the hook entry.
- **Steps:**
  1. Move the About view's credits into `credits.json`: name, URL, role (model, engine crate,
     media, storage, search, framework), licence id, and where the licence is proven (`pip`,
     `npm`, `cargo`, `model`, `image`, `vendored`).
  2. Add the main projects it lacks: the ASR and diarization models, the Rust crates and CUDA
     tooling, the vendored upstream crates, the media toolkit, the search, object and database
     services, the cache, the API, job and UI frameworks.
  3. The generator checks each entry's licence against its proof: the licence reports, the
     engine's generated licence file, `engine/models/manifest.toml`, and that `NOTICE` names it.
     It writes the docs page. `--check` fails on any difference.
  4. The About view renders from the file. Names are not translated; headings use existing keys
     or new keys in all 12 locales.
- **Checks:** `npm run check`; vitest for the About view; the generator's tests.
- **Guard:** hook `acknowledgements-current` (generator `--check`).
- **Done:** one list feeds the About view, the docs page and `NOTICE`; changing a model's licence
  in the manifest without updating the list fails the hook.

### DEP-5 Blocking advisory gates (R13)

The open advisories and four gates are being fixed in a security change that lands before
phase 0. This work item verifies that change and fills only what it left. The advisory baselines
are taken after it merges.

- **Owns:** what the checklist finds missing, in `.github/workflows/security-scan.yml`,
  `.github/dependabot.yml`, the allowlist file, the `preflight` stage of the release scripts.
- **Steps:** confirm each line, on the merged tree, by planting a defect:
  - [ ] pip-audit blocks on high and critical;
  - [ ] `npm audit --audit-level=high` blocks for the frontend **and** the docs site;
  - [ ] cargo-deny advisories block (already true);
  - [ ] one ignore allowlist holds every ignore with advisory id, reason and expiry; the
        per-tool ignore lists are generated from it or checked against it; an expired entry fails;
  - [ ] the release preflight refuses a tree with a known high or critical advisory, overridable
        only with a recorded reason;
  - [ ] Dependabot covers every ecosystem with grouped security updates, including cargo for the
        engine and the engine's Docker directory;
  - [ ] Trivy runs on release images (already true);
  - [ ] secret scanning and push protection are on for the public repo (already true).

  Then implement whatever is unticked, and nothing else.
- **Checks:** a fixture with a known-vulnerable pin fails each audit; an expired allowlist entry
  fails; `actionlint`; `zizmor`.
- **Guard:** the gates themselves, in pre-commit or CI and the release preflight;
  `test_precommit_stage_ci_parity.py`.
- **Done:** every box is ticked with its proof; the Scorecard result is recorded before and after.

## Depends on

DEP-2 after phase 2 (paths). DEP-4 after DEP-3 (it reads the reports). Plan 11 owns Dockerfile
content; DEP-2 changes only the install lines.
