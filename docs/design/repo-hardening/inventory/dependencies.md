# Dependencies: what is installed and why (DEP-1, R1)

Measured on `fe98b3f40` (branch `hardening/phase-1`), 2026-12-17, read-only. Tools run: `deptry`
(backend venv), `cargo shear` (engine), `npm ls`, `pip list`, import searches with `rg`. Not run:
the advisory audit (needs the network; state in `advisory-gates.md`), `knip` (refuses to run in a
worktree whose `node_modules` is a link; baseline read instead).

## 1. The three unused-package guards

| Guard | Scope | State |
|---|---|---|
| `guard-deptry` (`backend/deptry.toml`, push stage) | `backend/app`, `backend/alembic` against `requirements.txt` (main) and `requirements-dev.txt` + `requirements-test.txt` (dev) | `Success! No dependency issues found.` (1813 files). It ignores 64 DEP002 names (transitive pins and runtime-by-name packages, each commented). It does **not** flag unused packages in the dev group, which is how `black` and `ipython` survive. It never reads `requirements-lite/ci/eval*.txt` |
| `guard-knip` + `guard-knip-production` (frontend only) | `frontend/` | `knip.txt` baseline: 0 lines. `knip_production.txt`: 221 lines (exports and files only tests use). `docs-site` and the root `package.json` have no unused-package guard |
| `engine-shear` (`cargo shear`, `engine/`) | the `engine` workspace | `no issues found`. `tools/engine-spikes` (two manifests) has no shear hook |

## 2. The requirements files

Counts are pinned lines excluding comments and `-r`. 179 distinct packages in all; **0 packages
carry different pins in different files** (the venv-versus-image drift of #492 is held). The only
unpinned lines are the two research packages in `requirements-eval.txt`, which is deliberate
(licence boundary, header of the file).

| File | Pins | Installed by | Notes |
|---|---|---|---|
| `requirements.txt` | 116 | `Dockerfile.prod` (`pip install -r`); `requirements-dev.txt` (`-r`); `scripts/check-venv-drift.py`; deptry main group; Dependabot, OSV, pip-audit, licence gate | the root of every set. Doubles as the lock (transitive pins) |
| `requirements-lite.txt` | 97 | `Dockerfile.lite`; pip-audit; OSV; licence gate; dependency-review | strict subset of `requirements.txt`: lacks 19 (msal, smbprotocol, pyspnego, pyjwt, brotli, pycryptodomex, prometheus-client, python-json-logger, watchdog, global-gender-predictor, pyyaml, xmlsec, ...). Every pin is a hand copy |
| `requirements-ci.txt` | 120 | `pre-commit.yml` (backend-tests, two legs, with `-r requirements-test.txt`), `release-validate.yml`; pip-audit; OSV | `requirements.txt` plus test tooling (pytest*, coverage, pytest-split, pytest-cov, meeteval, pandas, cython, import-linter, pypdf) minus 9 (argon2-cffi-bindings, click, humanize, markdown-it-py, packaging, pyyaml, tqdm, typing-inspection, xmlsec). Hand copy of `requirements.txt`; its header says "KEEP IN SYNC" and it asks not to install `-dev` |
| `requirements-test.txt` | 26 | `Dockerfile.test` (wheel stage and runtime stage); `requirements-dev.txt` (`-r`); `pre-commit.yml` (second install, on top of `-ci`); deptry dev group | 9 packages here are also in `-ci` with the same pins (pytest, pytest-asyncio, pytest-xdist, pytest-timeout, pytest-base-url, pypdf, meeteval, cython, pandas) |
| `requirements-dev.txt` | 29 | developer venv (`CLAUDE.md`, `backend/README.md`); `Dockerfile.test` reads it for the gate pins only (`/tmp/gate-pins.txt`); `check-venv-drift.py`; the `mypy` hook mirrors its `types-*` and `mypy` pins | pulls `-r requirements.txt` and `-r requirements-test.txt` |
| `requirements-eval.txt` | 4 | by hand into `backend/venv` (header); no Dockerfile, no workflow | licence boundary: must never join an image. Not in the pip-audit list |
| `requirements-eval-judge.txt` | 3 | by hand into a separate `backend/venv-eval` (header); used by `backend/tests/eval/harness` | pip-audit covers it, OSV does not |
| `scripts/perf/load/requirements.txt` (8th file, outside `backend/`) | locust | by hand into a cached venv (its header) | outside the "7 files" count; in no audit, no Dependabot entry was checked |

Packages in more than one file (same pin everywhere): all 116 of `requirements.txt` appear again in
`-ci` (107) and `-lite` (97); the test set overlaps `-ci` by 9. Because each copy is hand-kept, a
bump has to touch up to four files in one commit. `scripts/check-dependency-parity.sh` (venv vs
image) and `backend/tests/unit/test_requirements_pinned.py` hold the pins equal; there is no test
that every file has a consumer (DEP-2's guard).

## 3. Packages that served only the removed Python engine

Import search over `backend/app`, `backend/alembic`, `backend/scripts`, `backend/tests`, `scripts/`:

- Absent from every requirements file: torch, onnxruntime, ctranslate2, faster-whisper, whisperx,
  pyannote.audio, transformers, sentence-transformers (except the eval-judge file, used by
  `tests/eval`), nltk, spacy, presidio, librosa, soundfile, numba. No removal needed.
- `tokenizers`, `huggingface-hub`, `hf-xet`, `typer`, `tqdm`, `fsspec`, `filelock` stay: the app
  imports `tokenizers` and `huggingface_hub` (deptry would flag them otherwise); the rest are
  their pinned transitives.
- `pyannote-metrics`, `pyannote-core`, `pyannote-database`, `scikit-learn`, `scipy`, `meeteval`,
  `safetensors`, `kaldialign`, `cython`, `matplotlib` (+4 plotting transitives), `pandas`: the
  scoring library the plan marks "legitimate if the scoring tests still use it". Verified: they
  are still used, so they stay, with these corrections:
  - `meeteval`, `scipy`: `backend/tests/diarization_scoring.py`. `pyannote.metrics`:
    `backend/scripts/der_metric.py`. `safetensors`: `tests/fixtures/speaker_bank_vectors.py`.
    `pandas`: three unit tests and one integration test. `scikit-learn`: kept for
    `pyannote-metrics`.
  - `matplotlib` (with `contourpy`, `cycler`, `kiwisolver`, `pyparsing`): imported only by
    `scripts/paper_bench/figures.py`, `scripts/paper_bench/ladder_figures.py` and
    `scripts/speaker_stitch/compare.py`, never by a test. It sits in `requirements-test.txt`, so
    `Dockerfile.test` builds a wheel and ships it. It belongs in a host-only group.
  - `cython`, `kaldialign`: no import anywhere; build-time or runtime deps of `meeteval`, kept as
    pinned transitives with the existing comment.

## 4. Removal list (each row with its consumer check and the lane that fixes it)

| Package or file | Evidence | Fix lane |
|---|---|---|
| `black==26.10.1` (`requirements-dev.txt:8`) | no import, no hook, no config: ruff formats (`backend/README.md:210` says "replaces black"); only mentions are a commented-out `alembic.ini` hook and the `click` comment in `deptry.toml`. Installed in `backend/venv`. deptry does not see it (dev group) | DEP-2 |
| `ipython==9.18.1`, `ipdb==0.13.13` (`requirements-dev.txt:73-74`) | zero references in code, scripts, docs, hooks. Interactive conveniences, not part of any gate | DEP-2 |
| `matplotlib` + `contourpy`, `cycler`, `kiwisolver`, `pyparsing` | only host scripts (section 3); move out of `requirements-test.txt` (the test image) into `-dev` or a paper-bench group | DEP-2 |
| root `package.json` + `package-lock.json` (`imohash ^1.0.3`) | no JS or TS file imports it; the browser fingerprint (`frontend/src/lib/services/fileFingerprint.ts`) is its own implementation of the same algorithm; no Dockerfile copies the root manifest. It is audited by `dependency-audit.py` (`NPM_DIRS` has `.`) and has a Dependabot npm entry | ROOT-3 owns the root files; DEP-6 owns `dependency-audit.py` and Dependabot |
| `requirements-eval.txt` pins | `pytrec-eval-terrier>=0.5.11`, `ir-measures>=0.4.3` are unpinned | none: deliberate (licence boundary), recorded here so it is not "found" again |

Packages to keep despite looking unused (checked): `pytest-testmon` (`scripts/run-backend-tests.sh
--affected`), `nodeenv` (pre-commit's Node bootstrap), `identify` (tests import it), `mutmut`
(mutation harness), `pytest-split` (CI sharding), `python-slugify`, `nvidia-ml-py` (paper-bench
sampler test), `pypdf`, `pillow`, `playwright`, `axe-playwright-python`, `grpcio-tools`,
`import-linter`, `vulture`, `sqlfluff`, `yamllint`, `shellcheck-py` (each has a hook or a test).

## 5. Target file set

| File | Target | Consumer |
|---|---|---|
| `requirements.txt` | keep name (Dockerfile.prod, venv) | prod image |
| `requirements-lite.txt` | keep name unless `Dockerfile.lite` changes in the same commit | lite image |
| `requirements-ci.txt` | collapse into `requirements.txt` + `requirements-test.txt` (two `pip install -r` in the workflow, as the second leg already does); removes a 120-line hand copy and its `KEEP IN SYNC` risk. Only `coverage`, `pytest-cov`, `pytest-split` and `import-linter` are CI-only and move to `-test` or a small `-ci-extras` | `pre-commit.yml`, `release-validate.yml` |
| `requirements-test.txt` | keep (Dockerfile.test) minus matplotlib group | test image |
| `requirements-dev.txt` | keep minus black, ipython, ipdb | developer venv |
| `requirements-eval.txt`, `requirements-eval-judge.txt` | keep separate (licence and dependency-conflict boundary); add both to the Dependabot and OSV coverage or record the exclusion | eval venvs |
| `scripts/perf/load/requirements.txt` | keep; add to the guard that every file has a consumer | load tests |

Result: 7 files fall to 6 (`-ci` goes), about 120 lines fewer, 3 packages removed (black, ipython, ipdb), and 5 plotting packages leave the test image.

## 6. The three licence paths

| Path | Covers | Misses |
|---|---|---|
| npm: `license-gate-npm` hook (`check-licenses.py --npm-only`, `frontend/package-lock.json`, production entries only) | frontend production closure, offline, on commit when the lockfile or the policy changes | `docs-site` (10 deps) and the root manifest: `--all-npm` exists but **nothing calls it** (no hook, no workflow). `docs-site` is shipped as an image, so its licences are never checked. Dev dependencies are skipped by design |
| Python: `dependency-review.yml` `license-gate` job (`check-licenses.py --pip-report-dir`, resolved closure of `requirements.txt` and `requirements-lite.txt`) | the full transitive closure of the two shipped files, fail closed, reasoned allowlist (17 lines) | CI only, no commit gate; `requirements-ci/test/dev/eval*.txt` (not shipped, acceptable); OS packages of base images; the `mutagen` GPL question in `security-reports/.../SBOM-SUMMARY.md` is a standing human decision |
| Rust: `engine-deny` (pre-push, `engine/deny.toml`) and `engine/THIRD_PARTY_LICENSES.md` (generated by `cargo xtask licences`, checked in `engine.yml`) | the `engine` workspace | `tools/engine-spikes` has its own `deny.toml` but no licence page and no hook entry |
| Images: `generate-sbom-report.py`, `security-scan.sh` (Syft) | per-image SBOM at release (`release-assets.sh` names `<component>-<arch>-sbom.json`) | SBOM licences are reported, not gated: 203 base-image GPL OS packages are "expected" in the committed report |

## 7. Findings outside this lane's paths (with the lane that fixes each)

| Path | Evidence | Fix | Lane |
|---|---|---|---|
| `backend/deptry.toml:5` | header says "Run: scripts/guards/check_deptry.py"; that file does not exist, the hook runs `deptry` directly | correct the comment | DEP-2 (add to its owned set) |
| `backend/deptry.toml` | `requirements_files_dev` hides unused dev packages, so `black` survives | also run deptry's DEP002 over dev, or add a test that every dev pin has a consumer | DEP-2 |
| `.github/workflows/security-scan.yml:384` | `pip-audit ... \|\| echo "::warning::"` only warns, while the blocking gate is `dependency-audit.yml` | confirm it is a report-only duplicate of the gate and delete it, or make it the same call | DEP-6 |
| `scripts/dependency-audit.py:58-63` | audits six requirements files; `requirements-eval.txt` is excluded on purpose (documented); `scripts/perf/load/requirements.txt` is not mentioned | state the exclusion in the script header or add the file | DEP-6 |
| `.github/workflows/osv-scanner.yml:36-38` | scans `requirements`, `-lite`, `-ci` only | add `-test`, `-dev`, `-eval-judge`, or record why not | DEP-6 |
| `scripts/check-licenses.py` `--all-npm` | never called, so `docs-site` licences are unchecked | wire `--all-npm` in the `license-gate` job | DEP-3 |
| `tools/engine-spikes/whisper-native/deny.toml` | ignore for RUSTSEC-2024-0436 has no date and no retirement condition (see `advisory-gates.md`) | add both | RS-1 (owner of `tools/engine-spikes/`) |
| root `package.json`, `package-lock.json` | unused `imohash` (section 4) | delete both, drop the `.` entry from `NPM_DIRS` and the Dependabot npm `/` entry in the same commit | ROOT-3 with DEP-6 |

## 8. Done check

Removal list: section 4 (3 package groups and 1 file pair). Target file set: section 5. Each row
has its consumer or its absence of one. `black` is included as the coordinator asked.
Pending (not run here): advisory audit (network), `knip` (worktree refuses), image size baseline
(no builds on the shared host).
