# 03 Dependencies and supply chain

- Status: in progress. Phase 1 done: DEP-1 (`inventory/dependencies.md`), verified by XL-3.
  DEP-5 (phase 0): `inventory/advisory-gates.md`
- Requirements: R1, R2, R7, R13, R14, R15, R18 ([list](00-requirements.md))
- Depends on: 04, 11
- Work items: DEP-1, DEP-2, DEP-3, DEP-4, DEP-5, DEP-6

Issue #1399. Decisions: [D6 item 8](00-structural-decisions.md). Contract:
[C12](README.md#upgrade-and-compatibility) (image names do not change).

Sources: PEP 735 dependency groups (<https://peps.python.org/pep-0735/>); pip hash-checking mode
(<https://pip.pypa.io/en/stable/topics/secure-installs/>); OpenSSF Scorecard checks
(<https://github.com/ossf/scorecard/blob/main/docs/checks.md>): Pinned-Dependencies,
Dependency-Update-Tool, Vulnerabilities, Token-Permissions, Binary-Artifacts, SBOM,
Signed-Releases; the OpenSSF Best Practices criteria (<https://www.bestpractices.dev/en/criteria/0>); Trivy on severity filtering and VEX
(<https://trivy.dev/latest/docs/configuration/filtering/>,
<https://trivy.dev/latest/docs/supply-chain/vex/>); Docker, "Pin base image versions" and
`ADD --checksum` (<https://docs.docker.com/build/building/best-practices/#pin-base-image-versions>,
<https://docs.docker.com/reference/dockerfile/#add---checksum>).

## Goal

Ship only the packages the app uses, each with a known licence and a pinned, scanned version, and
credit the projects the app is built on from that same data.

## Measured

| What | State |
|---|---|
| Python requirements | 7 files, 967 lines; no lock file with hashes |
| Unused-package guards | `guard-deptry` (Python), `guard-knip` (npm, baseline empty), `engine-shear` (Rust) all exist |
| Licence gates | npm: `license-gate-npm` hook. Rust: `engine-deny` and a generated `engine/THIRD_PARTY_LICENSES.md`. Python: a classifier and CSV report exist (`scripts/check-licenses.py`), not a commit gate |
| Scans | CodeQL, dependency review, OSV, Scorecard and a scheduled security scan workflow exist; SBOM report script exists |
| Advisory gate (merged 2026-12-13) | `scripts/dependency-audit.py`: npm at high and above for `frontend`, `docs-site` and the root; pip-audit for six requirements files; cargo-deny for every Rust workspace. It runs on every pull request (`.github/workflows/dependency-audit.yml`), in the weekly scan, and in the release `verify` stage (criterion `dependency-audit-clean`). Exceptions: `security/dependency-audit-allowlist.yaml` (0 entries), each with a reason and an expiry |
| Dependabot | 26 entries: cargo 7, Docker 6, GitHub Actions 5, pip 4, npm 3, Compose 1; every group applies to version and to security updates |
| Image scan gate | `scripts/security-scan.sh` (Trivy, Grype, Dockle) blocks on critical findings and reports from medium; exceptions are OpenVEX statements in `security/vex/` |
| External base images | 5 of 11 pinned by digest; in the base compose file, 3 of 4 third-party images are tag-only |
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
     unless every consumer changes in the same commit. `requirements-ci.txt` is a 120-line hand
     copy of `requirements.txt` that already lacks 9 of its pins (`argon2-cffi-bindings`,
     `click`, `humanize`, `markdown-it-py`, `packaging`, `pyyaml`, `tqdm`,
     `typing-inspection`, `xmlsec`): delete it; the workflows install
     `-r requirements.txt -r requirements-test.txt` (`pre-commit.yml`, `release-validate.yml`),
     and the four CI-only tools (`coverage`, `pytest-cov`, `pytest-split`, `import-linter`)
     move to `requirements-test.txt`. `matplotlib` stays: two tests import it.
  4. Red first: the consumer test of the guard below fails on today's tree for a CI file that
     is not a subset of `requirements.txt` plus `requirements-test.txt`.
- **Checks:** `guard-deptry`; the requirements-resolve check. The advisory audit
  (`python3 scripts/dependency-audit.py --only pip`), which proves a consolidation did not undo
  a security pin, needs the network: the work item lists it as pending and the coordinator
  runs it before the merge. The image build is pending the full test run.
- **Guard:** a test that every requirements file has a consumer, and that no CI install list
  repeats a pin of `requirements.txt` by hand.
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
- **Guard:** hook `acknowledgements-current` (generator `--check`). It hands the coordinator the
  hook stanza and one sidebar line for the page; `docs-site/sidebars.ts` is not edited here.
- **Done:** one list feeds the About view, the docs page and `NOTICE`; changing a model's licence
  in the manifest without updating the list fails the hook.

### DEP-5 Advisory gates: verify what merged (R13)

The security change merged on 2026-12-13 (the tip this plan was re-checked against). It fixed
the open advisories and added the gate. Read from the tree:

| Line | State | Where |
|---|---|---|
| pip-audit blocks | Done. pip-audit reports no severity, so every known vulnerability blocks | `scripts/dependency-audit.py` |
| `npm audit` at high and above, frontend and docs site | Done, and the repo root too | same |
| cargo-deny advisories block | Done, for every Rust workspace | same; each `deny.toml` |
| One allowlist with advisory id, reason and expiry; an expired entry fails | Done for npm and pip. Rust ignores stay in each `deny.toml`, where they carry the same three things. Accepted as the design | `security/dependency-audit-allowlist.yaml` |
| The release refuses a tree with a known advisory | Done, in the `verify` stage, not `preflight`. "Could not run" also stops the release | `scripts/release/release-criteria.yaml`, `scripts/release/30-verify.sh` |
| Dependabot covers every ecosystem with grouped security updates | Done: 26 entries | `.github/dependabot.yml`, `test_dependabot_yml_validity.py` |
| Scans run on release images | Done; the gate level is DEP-6 | `scripts/security-scan.sh` |
| Secret scanning and push protection | On. The extended patterns are not available to this repository and stay off | Recorded on the standards page (XL-5) |

- **Owns:** a note, `inventory/advisory-gates.md`; nothing else unless a proof fails.
- **Steps:**
  1. Prove each "Done" row once on the merged tree: a fixture pin with a known advisory fails
     the audit; an expired allowlist entry fails; an entry that matches nothing is reported.
     `test_dependency_audit.py` and `test_release_dependency_audit_gate.py` hold most of this;
     run them and add only a missing case.
  2. Check each `deny.toml` ignore has a reason, a date and what retires it.
  3. Record the Scorecard result before the work starts, per check, from the last run of the
     Scorecard workflow (`gh run list --workflow scorecard.yml`, read-only; the file name is the
     one under `.github/workflows/`). The page lists 20 checks
     (<https://github.com/ossf/scorecard/blob/main/docs/checks.md>). For each check below 10,
     write the work item that raises it or the reason it stays. Expected rows:
     Pinned-Dependencies (CTR-3), Binary-Artifacts (the engine's fixtures stay in git by
     D7 item 8: stated), Branch-Protection and Code-Review (repository settings, the
     maintainer's), CII-Best-Practices (next step).
  4. Walk the OpenSSF Best Practices "passing" criteria
     (<https://www.bestpractices.dev/en/criteria/0>), which R14 names. Each criterion gets
     `met` with the file that shows it, or a row in RED-1's `known-red.tsv` format with the
     work item that closes it, or `not pursued` with the reason. Nothing is registered on the
     badge site from a work item.
  5. The audit is not a pre-commit hook: it needs the network. It is a line of every phase
     exit ([plan 15](15-cleanup-to-zero-and-gates.md#phase-exit-gates-r16-r18)).
- **Red, then green:** only for a case step 1 finds missing: write the test, see it fail
  against a fixture that should be refused, then make it pass.
- **Checks:** `backend/venv/bin/python -m pytest backend/tests/unit/test_dependency_audit.py
  backend/tests/unit/test_release_dependency_audit_gate.py
  backend/tests/unit/test_dependabot_yml_validity.py -n 0`; `scripts/safe-precommit.sh run
  --files <touched>` (runs `actionlint` and `zizmor` if a workflow changed). It does not run
  `scripts/dependency-audit.py`: that needs the network and belongs to the phase exit.
- **Guard:** the gate itself, in CI and the release `verify` stage.
- **Done:** every row has its proof in the note; the Dependabot `directory:` entries are on
  ROOT-3's list for the Dockerfile moves.

### DEP-6 Image scan gate at high and critical (R13, R18)

Phase 4, after CTR-3 has pinned and rebuilt the images.

- **Owns:** `scripts/security-scan.sh`, `scripts/lib/scan-*.sh`,
  `.github/actions/trivy-report-gate/action.yml`, `.github/workflows/security-scan.yml`,
  `security/vex/`, the `scan` criteria in `scripts/release/release-criteria.yaml`,
  `scripts/release/50-scan.sh`, their unit tests.
- **Steps:**
  1. Read the Trivy pages on severity filtering and VEX for the pinned version.
  2. Measure: the high and critical findings in each image's last report. CTR-1 already listed
     the findings of the last reports and CTR-3 fixed them. A finding that appears only after
     the rebuild goes back to one work item in the fix round, never into an exception to make
     the gate pass.
  3. A finding in a prebuilt binary that an image copies in is fixed at its source: bump the
     binary, or rebuild it from a source archive checked with `ADD --checksum`, on a pinned
     toolchain. A prebuilt Go binary carries the standard library it was built with, so its
     findings do not go away with a base bump. CTR-1 lists the prebuilt binaries per image.
  4. Make the gate fail on high and critical, in the script, the CI action and the release
     criterion alike. An accepted finding is an OpenVEX statement with a status and a written
     justification; a statement with no justification is rejected.
  5. Keep the three outcomes apart, as today: clean, findings, could not scan.
  6. Pin the scanners themselves: Dockle by version and digest (it runs as
     `goodwithtech/dockle:latest` today, `scripts/lib/scan-dockle.sh`); Trivy, Grype and Syft
     by a released version with a checksum or a cosign signature, or run each tool's image by
     digest (`scripts/security-scan.sh` `install_trivy`, `install_grype`, `install_syft` pipe an
     installer from the `main` branch into a shell); hadolint by a released version (it looks
     up the latest release today). A scan whose tool changed under it is not evidence.
  7. The CI scan (`.github/workflows/security-scan.yml`) builds and scans only backend and
     frontend. Drive its matrix from `list-platforms`, so lite, docs and the six engine legs
     are scanned too. Its `pip-audit ... || echo` step only warns: delete it (the blocking
     gate is `dependency-audit.yml`) or make it the same call.
- **Checks:** a planted high finding fails the gate; a VEX statement with no justification
  fails; the scan unit tests (`test_grype_vex.py` and its siblings).
- **Guard:** the gate, in the release `scan` stage and CI; `scan-not-a-pass`.
- **Done:** no image has an unaccepted high or critical finding; every exception has a reason.

## Depends on

DEP-2 after phase 2 (paths). DEP-4 after DEP-3 (it reads the reports). Plan 11 owns Dockerfile
content; DEP-2 changes only the install lines. DEP-6 after CTR-3.
