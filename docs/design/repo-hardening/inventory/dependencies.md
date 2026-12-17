# Dependencies: what is installed and why (DEP-1, R1)

Measured on `fe98b3f40` (branch `hardening/phase-1`), 2026-12-17, read-only. Tools run: `deptry`
(backend venv), `cargo shear` (engine), `npm ls`, `pip list`, import searches with `rg`. Not run:
the advisory audit (needs the network; state in `advisory-gates.md`), `knip` (refuses to run in a
worktree whose `node_modules` is a link; baseline read instead).

## 1. The three unused-package guards

| Guard | Scope | State | verified |
|---|---|---|---|
| `guard-deptry` (`backend/deptry.toml`, push stage) | `backend/app`, `backend/alembic` against `requirements.txt` (main) and `requirements-dev.txt` + `requirements-test.txt` (dev) | `Success! No dependency issues found.` (1813 files). It ignores 64 DEP002 names (transitive pins and runtime-by-name packages, each commented). It does **not** flag unused packages in the dev group, which is how `black` and `ipython` survive. It never reads `requirements-lite/ci/eval*.txt` | corrected: deptry.toml DEP002 list holds 59 names, not 64 (tomllib len); the config reads only requirements.txt (main) and -dev and -test (dev), never lite/ci/eval; 1813 files not re-run |
| `guard-knip` + `guard-knip-production` (frontend only) | `frontend/` | `knip.txt` baseline: 0 lines. `knip_production.txt`: 221 lines (exports and files only tests use). `docs-site` and the root `package.json` have no unused-package guard | confirmed (knip.txt 0 lines, knip\_production.txt 221 lines: wc -l scripts/guards/baselines/knip\*.txt) |
| `engine-shear` (`cargo shear`, `engine/`) | the `engine` workspace | `no issues found`. `tools/engine-spikes` (two manifests) has no shear hook | corrected: tools/engine-spikes HAS shear hooks: engine-spikes-shear (.pre-commit-config.yaml:983) and whisper-native-shear (:1160); engine-shear exists at :1204; shear output not re-run |

## 2. The requirements files

Counts are pinned lines excluding comments and `-r`. 179 distinct packages in all; **0 packages
carry different pins in different files** (the venv-versus-image drift of #492 is held). The only
unpinned lines are the two research packages in `requirements-eval.txt`, which is deliberate
(licence boundary, header of the file).

| File | Pins | Installed by | Notes | verified |
|---|---|---|---|---|
| `requirements.txt` | 116 | `Dockerfile.prod` (`pip install -r`); `requirements-dev.txt` (`-r`); `scripts/check-venv-drift.py`; deptry main group; Dependabot, OSV, pip-audit, licence gate | the root of every set. Doubles as the lock (transitive pins) | confirmed (116 pins; consumers: Dockerfile.prod COPY, dev -r, check-venv-drift.py DEFAULT\_FILES, deptry, dependency-audit.py PIP\_FILES, osv-scanner.yml:36) |
| `requirements-lite.txt` | 97 | `Dockerfile.lite`; pip-audit; OSV; licence gate; dependency-review | strict subset of `requirements.txt`: lacks 19 (msal, smbprotocol, pyspnego, pyjwt, brotli, pycryptodomex, prometheus-client, python-json-logger, watchdog, global-gender-predictor, pyyaml, xmlsec, ...). Every pin is a hand copy | confirmed (97 pins at this HEAD and lacks the 19 named; fixed on phase-0 by 84bd2646c, lite now 116 pins with 0 missing) |
| `requirements-ci.txt` | 120 | `pre-commit.yml` (backend-tests, two legs, with `-r requirements-test.txt`), `release-validate.yml`; pip-audit; OSV | `requirements.txt` plus test tooling (pytest*, coverage, pytest-split, pytest-cov, meeteval, pandas, cython, import-linter, pypdf) minus 9 (argon2-cffi-bindings, click, humanize, markdown-it-py, packaging, pyyaml, tqdm, typing-inspection, xmlsec). Hand copy of `requirements.txt`; its header says "KEEP IN SYNC" and it asks not to install `-dev` | corrected: 120 pins ok, but pre-commit.yml installs -ci three times: 449 and 601 with -test, 759 alone; release-validate.yml:220; in PIP\_FILES and osv-scanner.yml:38 |
| `requirements-test.txt` | 26 | `Dockerfile.test` (wheel stage and runtime stage); `requirements-dev.txt` (`-r`); `pre-commit.yml` (second install, on top of `-ci`); deptry dev group | 9 packages here are also in `-ci` with the same pins (pytest, pytest-asyncio, pytest-xdist, pytest-timeout, pytest-base-url, pypdf, meeteval, cython, pandas) | confirmed (26 pins; Dockerfile.test:65,85; dev -r at :28; pre-commit.yml 449,601; deptry dev; the 9 shared with -ci recomputed by script) |
| `requirements-dev.txt` | 29 | developer venv (`CLAUDE.md`, `backend/README.md`); `Dockerfile.test` reads it for the gate pins only (`/tmp/gate-pins.txt`); `check-venv-drift.py`; the `mypy` hook mirrors its `types-*` and `mypy` pins | pulls `-r requirements.txt` and `-r requirements-test.txt` | confirmed (29 pins; -r requirements.txt at :5 and -r requirements-test.txt at :28; Dockerfile.test:157-164 gate pins; check-venv-drift.py) |
| `requirements-eval.txt` | 4 | by hand into `backend/venv` (header); no Dockerfile, no workflow | licence boundary: must never join an image. Not in the pip-audit list | confirmed (4 pins, 2 unpinned; no Dockerfile or workflow names it; bench-rag.sh:78 hand install; dependency-audit.py:18 excludes it) |
| `requirements-eval-judge.txt` | 3 | by hand into a separate `backend/venv-eval` (header); used by `backend/tests/eval/harness` | pip-audit covers it, OSV does not | confirmed (3 pins; faithfulness\_judge.py:159 names it; in dependency-audit.py:63; not in osv-scanner.yml) |
| `scripts/perf/load/requirements.txt` (8th file, outside `backend/`) | locust | by hand into a cached venv (its header) | outside the "7 files" count; in no audit, no Dependabot entry was checked | corrected: the file has 37 pinned lines (not just locust), and dependabot.yml:518 HAS a pip entry for /scripts/perf/load; still in no pip-audit or OSV list |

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

| Package or file | Evidence | Fix lane | verified |
|---|---|---|---|
| `black==26.10.1` (`requirements-dev.txt:8`) | no import, no hook, no config: ruff formats (`backend/README.md:210` says "replaces black"); only mentions are a commented-out `alembic.ini` hook and the `click` comment in `deptry.toml`. Installed in `backend/venv`. deptry does not see it (dev group) | DEP-2 | confirmed (black==26.10.1 at dev:8; rg -w black finds only comments and docs; its transitives pathspec, platformdirs, pytokens have no pins, so no orphan pins) |
| `ipython==9.18.1`, `ipdb==0.13.13` (`requirements-dev.txt:73-74`) | zero references in code, scripts, docs, hooks. Interactive conveniences, not part of any gate | DEP-2 | confirmed (dev:73-74; rg -i ipdb or ipython finds only these lines and one old plan doc; their transitives are unpinned or shared) |
| `matplotlib` + `contourpy`, `cycler`, `kiwisolver`, `pyparsing` | only host scripts (section 3); move out of `requirements-test.txt` (the test image) into `-dev` or a paper-bench group | DEP-2 | struck: tests run matplotlib: test\_paper\_bench\_records.py:369 (figures.accuracy\_figure) and test\_paper\_bench\_ladder\_report.py:272 (scatter\_svg); moving it out of -test breaks them in the gate image |
| root `package.json` + `package-lock.json` (`imohash ^1.0.3`) | no JS or TS file imports it; the browser fingerprint (`frontend/src/lib/services/fileFingerprint.ts`) is its own implementation of the same algorithm; no Dockerfile copies the root manifest. It is audited by `dependency-audit.py` (`NPM_DIRS` has `.`) and has a Dependabot npm entry | ROOT-3 owns the root files; DEP-6 owns `dependency-audit.py` and Dependabot | confirmed (root package.json holds only imohash; rg finds no JS/TS import; the Python imohash tests do not use it; deleting also needs the dependabot entry at :303 and NPM\_DIRS) |
| `requirements-eval.txt` pins | `pytrec-eval-terrier>=0.5.11`, `ir-measures>=0.4.3` are unpinned | none: deliberate (licence boundary), recorded here so it is not "found" again | confirmed (requirements-eval.txt: pytrec\_eval\_terrier>=0.5.11 and ir\_measures>=0.4.3; the other two are == pins) |

Packages to keep despite looking unused (checked): `pytest-testmon` (`scripts/run-backend-tests.sh
--affected`), `nodeenv` (pre-commit's Node bootstrap), `identify` (tests import it), `mutmut`
(mutation harness), `pytest-split` (CI sharding), `python-slugify`, `nvidia-ml-py` (paper-bench
sampler test), `pypdf`, `pillow`, `playwright`, `axe-playwright-python`, `grpcio-tools`,
`import-linter`, `vulture`, `sqlfluff`, `yamllint`, `shellcheck-py` (each has a hook or a test).

## 5. Target file set

| File | Target | Consumer | verified |
|---|---|---|---|
| `requirements.txt` | keep name (Dockerfile.prod, venv) | prod image | confirmed (Dockerfile.prod and venv consume requirements.txt) |
| `requirements-lite.txt` | keep name unless `Dockerfile.lite` changes in the same commit | lite image | confirmed (Dockerfile.lite:51,56 consumes it; fixed on phase-0 by 84bd2646c so the set now equals requirements.txt) |
| `requirements-ci.txt` | collapse into `requirements.txt` + `requirements-test.txt` (two `pip install -r` in the workflow, as the second leg already does); removes a 120-line hand copy and its `KEEP IN SYNC` risk. Only `coverage`, `pytest-cov`, `pytest-split` and `import-linter` are CI-only and move to `-test` or a small `-ci-extras` | `pre-commit.yml`, `release-validate.yml` | confirmed (ci-only = coverage, pytest-cov, pytest-split, import-linter by set difference against -test; the 9 pins missing from -ci are drift, not a deliberate difference per its header) |
| `requirements-test.txt` | keep (Dockerfile.test) minus matplotlib group | test image | struck: dropping matplotlib from -test breaks test\_paper\_bench\_records.py:369 and test\_paper\_bench\_ladder\_report.py:272; keep it or mark those tests host\_venv\_only |
| `requirements-dev.txt` | keep minus black, ipython, ipdb | developer venv | confirmed (black, ipython, ipdb unused per rows 69-70) |
| `requirements-eval.txt`, `requirements-eval-judge.txt` | keep separate (licence and dependency-conflict boundary); add both to the Dependabot and OSV coverage or record the exclusion | eval venvs | confirmed (eval files are hand-installed; dependency-audit.py covers only -eval-judge; Dependabot /backend entry not verified for these) |
| `scripts/perf/load/requirements.txt` | keep; add to the guard that every file has a consumer | load tests | confirmed (kept as is; note dependabot.yml:518 already covers it, row 32) |

Result: 7 files fall to 6 (`-ci` goes), about 120 lines fewer, 3 packages removed (black, ipython, ipdb), and 5 plotting packages leave the test image.

## 6. The three licence paths

| Path | Covers | Misses | verified |
|---|---|---|---|
| npm: `license-gate-npm` hook (`check-licenses.py --npm-only`, `frontend/package-lock.json`, production entries only) | frontend production closure, offline, on commit when the lockfile or the policy changes | `docs-site` (10 deps) and the root manifest: `--all-npm` exists but **nothing calls it** (no hook, no workflow). `docs-site` is shipped as an image, so its licences are never checked. Dev dependencies are skipped by design | confirmed (license-gate-npm hook :499 runs --npm-only; --all-npm defined at check-licenses.py:102 and called nowhere; docs-site 10 deps and 4 dev) |
| Python: `dependency-review.yml` `license-gate` job (`check-licenses.py --pip-report-dir`, resolved closure of `requirements.txt` and `requirements-lite.txt`) | the full transitive closure of the two shipped files, fail closed, reasoned allowlist (17 lines) | CI only, no commit gate; `requirements-ci/test/dev/eval*.txt` (not shipped, acceptable); OS packages of base images; the `mutagen` GPL question in `security-reports/.../SBOM-SUMMARY.md` is a standing human decision | confirmed (dependency-review.yml:160 license-gate over requirements.txt and -lite; scripts/licenses-allowlist.txt has 17 lines of which 9 are entries, the 17 counts comments) |
| Rust: `engine-deny` (pre-push, `engine/deny.toml`) and `engine/THIRD_PARTY_LICENSES.md` (generated by `cargo xtask licences`, checked in `engine.yml`) | the `engine` workspace | `tools/engine-spikes` has its own `deny.toml` but no licence page and no hook entry | corrected: tools/engine-spikes DOES have deny hooks (engine-spikes-deny :974, whisper-native-doc-deny :1172); it lacks only a licence page (no THIRD\_PARTY file under tools/engine-spikes) |
| Images: `generate-sbom-report.py`, `security-scan.sh` (Syft) | per-image SBOM at release (`release-assets.sh` names `<component>-<arch>-sbom.json`) | SBOM licences are reported, not gated: 203 base-image GPL OS packages are "expected" in the committed report | confirmed (203 base-image OS packages in the GPL column of SBOM-SUMMARY.md:45; release-assets.sh is scripts/release/release-assets.sh) |

## 7. Findings outside this lane's paths (with the lane that fixes each)

| Path | Evidence | Fix | Lane | verified |
|---|---|---|---|---|
| `backend/deptry.toml:5` | header says "Run: scripts/guards/check_deptry.py"; that file does not exist, the hook runs `deptry` directly | correct the comment | DEP-2 (add to its owned set) | corrected: the "Run: scripts/guards/check\_deptry.py" comment is deptry.toml:4 (line 5 is [tool.deptry]); the file does not exist and the hook runs deptry directly |
| `backend/deptry.toml` | `requirements_files_dev` hides unused dev packages, so `black` survives | also run deptry's DEP002 over dev, or add a test that every dev pin has a consumer | DEP-2 | confirmed (deptry.toml:8 requirements\_files\_dev; black and ipython survive) |
| `.github/workflows/security-scan.yml:384` | `pip-audit ... \|\| echo "::warning::"` only warns, while the blocking gate is `dependency-audit.yml` | confirm it is a report-only duplicate of the gate and delete it, or make it the same call | DEP-6 | confirmed (security-scan.yml:384 pip-audit then echo ::warning:: on failure) |
| `scripts/dependency-audit.py:58-63` | audits six requirements files; `requirements-eval.txt` is excluded on purpose (documented); `scripts/perf/load/requirements.txt` is not mentioned | state the exclusion in the script header or add the file | DEP-6 | confirmed (dependency-audit.py:58-63 six files; header line 18 documents the eval exclusion; perf/load not mentioned) |
| `.github/workflows/osv-scanner.yml:36-38` | scans `requirements`, `-lite`, `-ci` only | add `-test`, `-dev`, `-eval-judge`, or record why not | DEP-6 | confirmed (osv-scanner.yml:36-38 lists requirements, -lite, -ci) |
| `scripts/check-licenses.py` `--all-npm` | never called, so `docs-site` licences are unchecked | wire `--all-npm` in the `license-gate` job | DEP-3 | confirmed (rg -e --all-npm finds only the definition and docstring) |
| `tools/engine-spikes/whisper-native/deny.toml` | ignore for RUSTSEC-2024-0436 has no date and no retirement condition (see `advisory-gates.md`) | add both | RS-1 (owner of `tools/engine-spikes/`) | struck: whisper-native/deny.toml:10-12 carries the date 2026-12-05 and the retirement condition (tokenizer pin moves past 0.22.x or spike removed); advisory-gates.md:36 is wrong the same way |
| root `package.json`, `package-lock.json` | unused `imohash` (section 4) | delete both, drop the `.` entry from `NPM_DIRS` and the Dependabot npm `/` entry in the same commit | ROOT-3 with DEP-6 | confirmed (see row 72; dependabot npm "/" entry at :303) |

## 8. Done check

Removal list: section 4 (3 package groups and 1 file pair). Target file set: section 5. Each row
has its consumer or its absence of one. `black` is included as the coordinator asked.
Pending (not run here): advisory audit (network), `knip` (worktree refuses), image size baseline
(no builds on the shared host).
