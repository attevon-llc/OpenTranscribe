# backend — OpenTranscribe FastAPI service

Orientation for the API + worker side. Repo-wide rules live in the root `CLAUDE.md`; this file
is backend-specific. Package-level `CLAUDE.md` files add detail where you're working.

## Layout

`app/api` (routers/endpoints) · `app/auth` (auth methods, see its CLAUDE.md) ·
`app/core` (config, constants, celery) · `app/db` (session + migration runner) ·
`app/models` (SQLAlchemy) · `app/schemas` (Pydantic) · `app/services` (business logic) ·
`app/tasks` (Celery tasks — the processing pipeline) · `app/transcription` (ASR/diarization
engine) · `app/utils` (shared helpers) · `app/middleware`.

New middleware must be pure ASGI (`__call__(scope, receive, send)`), never `BaseHTTPMiddleware`: under load it was 21% of GIL samples (scale_foundations_plan.md 3.4).

## Commands

Prefer running inside the container (`./opentr.sh shell backend`). The host venv at
`backend/venv/` exists for pre-commit, mypy, ruff, bandit, and pytest outside Docker.

### Setting up the venv (new developer, ~5 minutes)

```bash
cd backend
python3.13 -m venv venv || python3.12 -m venv venv   # 3.13 preferred — see the note below
source venv/bin/activate
pip install -r requirements.txt                   # the app, fully pinned
pip install --no-deps -r requirements-nodeps.txt  # see that file's header for why
pip install -r requirements-dev.txt               # pytest, ruff, mypy, bandit, pre-commit
```

That is the **same** `requirements.txt` `Dockerfile.prod` installs, so the venv and the image
resolve to the same versions. There is no separate lock file and no Dockerfile-only install
step: if a package is only ever installed inside the image, it belongs in one of these files.

**There is no separate dev image.** `docker-compose.override.yml` builds every backend and Celery
service from `Dockerfile.prod`, bind-mounts `./backend:/app` over it, and runs
`uvicorn --reload`. So dev and prod share one dependency set — pinning `requirements.txt` aligns
the dev containers, the prod containers and the venv in a single move. (Only the *frontend* has a
`Dockerfile.dev`, for Vite HMR.) `Dockerfile.blackwell` installs the same
`requirements.txt` too; `Dockerfile.lite` installs `requirements-lite.txt` (table below).

⚠️ **Interpreter parity is NOT guaranteed, only package parity.** `Dockerfile.prod` is
`python:3.13-slim-trixie`; this host ships 3.11 and 3.12, so `backend/venv` currently runs
**3.12.3** against a **3.13.12** image. The pins install cleanly on both and every resolved
version matches, so the gate compares the same package versions — but a dependency with a
`python_version` marker, or a bug that only reproduces on one minor, can still slip between them.
Install 3.13 on the host when you want that closed; it is not required to work here.

Verify parity at any time — this is the check that would have caught the drift #492 describes:

```bash
./scripts/check-dependency-parity.sh      # also phase 3b of run-integration-tests.sh
```

It diffs `pip freeze` in `backend/venv` against the **running** backend container, ignoring
`pip`/`setuptools`/`wheel` (build tooling, different by construction). Image-only packages are a
real gap: the gate cannot exercise them.

⚠️ **Venv-only packages are NOT unconditionally fine, and this check does not look at them.**
`requirements-dev.txt` being venv-only is intended; an *undeclared* venv-only package is a
different animal, because an extra importable package can change what the app does. Measured
2026-08-28: `speechbrain==1.0.3` sat in `backend/venv` declared by no requirements file and
required by nothing. `pyannote.audio` probes for it with `try: import speechbrain ... except
ImportError`, and speechbrain 1.0.3 calls `torchaudio.list_audio_backends()` at *module import
time* — an API torchaudio 2.11 removed — so the probe raised `AttributeError`, which that
`except ImportError` does not catch. Result: `import pyannote.audio.pipelines` failed in the
venv and worked in the image, from an identical requirements file. That is the whole of issue
#577's "venv torchaudio drift" theory: not a pin problem, an orphan-package problem, and the
parity check reported `shared=255 mismatched=0 image-only=0 PASS` throughout.
`backend/venv/bin/pip list --not-required` lists the leaves to eyeball; 33 of them are currently
undeclared, so this is not yet something the gate can fail on.

Measured 2026-08-18 after this pinning landed: **281 packages shared, 0 image-only, 2 differing
(`pip`, `setuptools`)** — from 120 apart, 18 at a major version. ⚠️ It compares against the
container as **currently running**, so after changing a pin you must
`./opentr.sh rebuild-backend` before the check means anything.

**Optional, faster:** [`uv`](https://docs.astral.sh/uv/) is a drop-in installer that resolves
and downloads in parallel — noticeably quicker on this tree, most of which is CUDA wheels.
Nothing requires it; plain `pip` produces the same environment.

```bash
pip install uv
uv pip install --index-strategy unsafe-best-match -r requirements.txt
```

⚠️ `--index-strategy unsafe-best-match` is needed because the cu128 extra index carries an old
`requests`, and uv's safer first-index-wins default refuses to look at PyPI for a newer one.
pip does cross-index matching by default, which is why it needs no flag.

### Every spec is PINNED, and that is load-bearing (issue #492)

`requirements.txt` was **62 floors against 5 exact pins**, and a floor is a version number but
not a pin: `nltk>=3.9.4` permits 3.9.4 *or* 3.10.3. Two installs done at different times
legitimately resolved differently, and did — the venv and the image drifted **120 packages
apart, 18 at a MAJOR version** (starlette 0.48 vs 1.6, openai 2.44 vs 3.2, pandas 2.2 vs 3.0).

That is how the NLTK `pathsec` breakage reached production unseen: the venv got 3.9.4 and the
image 3.10.3, and 3.10 refuses multiply-linked files, so `split_sentences_nltk` raised on every
call in the backend and both transcription workers **while the host suite passed**. The gate was
structurally incapable of seeing it.

⚠️ **A branch name is a revision and still not a pin.** `pyannote.audio` is our own fork and was
installed from `@gpu-optimizations` — which *looks* specific, and is worse than a `>=` floor for
exactly that reason: two builds a week apart ship different diarization code from an identical
requirements file. It is pinned to a commit SHA in `requirements.txt` **and** in
`Dockerfile.blackwell`, which installs the same fork separately. Update both together.

To change a dependency: edit the `==` version, rebuild, run the suite. To refresh the whole tree,
resolve it with `pip-compile` (pip-tools) in a container matching the image's Python and copy the
versions back — do it deliberately, in its own commit, so a dependency bump is visible in a PR
diff instead of invisible in a rebuild. ⚠️ **Versions move forward only**: never downgrade a pin
to reproduce a result, because that reintroduces the divergence this closes.

One file per environment, all fully pinned:

| File | Installed by |
|---|---|
| `requirements.txt` | `Dockerfile.prod`, `Dockerfile.blackwell`, the dev venv |
| `requirements-nodeps.txt` | the same, as a second `--no-deps` step |
| `requirements-lite.txt` | `Dockerfile.lite` (CPU-only image) |
| `requirements-ci.txt` | GitHub Actions (CPU-only) |
| `requirements-test.txt` | `Dockerfile.test` (GPU test image) **and** `requirements-dev.txt` |
| `requirements-dev.txt` | the venv — `requirements-test.txt` plus linters, pre-commit; the gate image (`Dockerfile.test --target gate`) installs only its `pytest-cov`, `import-linter`, `identify` pins |

`requirements.txt` is also a lock: it pins transitive packages on purpose (issue #492), so
"declared but never imported" is expected for many lines. `guard-deptry` (push stage; config
and a reason per ignore in `backend/deptry.toml`) enforces the useful rest: anything app code
imports must be a direct pin in `requirements.txt` (not only transitive, not only in
`requirements-dev.txt`), and a new package that nothing imports must be added to the config's
`DEP002` list with a reason or not added. Run it by hand: `cd backend && venv/bin/deptry app alembic --config deptry.toml`.

⚠️ **`requirements-dev.txt`'s `mypy` pin and `types-*` stubs are mirrored in the mypy pre-commit hook**
(`.pre-commit-config.yaml`: `rev` plus exact-pinned `additional_dependencies`). The hook runs in an
isolated environment, so a `py.typed` package missing from it is `Any` there and the hook passes code
this venv's mypy rejects (#1271). Change a pin in `requirements*.txt` and in the hook in the same
commit; `tests/unit/test_precommit_mypy_env_parity.py` fails when they disagree, and when a newly
imported typed package is neither a hook dependency nor in its `EXEMPT` table. Do not add a
`types-X` stub for a package that ships inline types (it wins under PEP 561): the test rejects that
too. `requirements-dev.txt` also pins a few packages backend code imports directly that would
otherwise only be transitive (`aiohttp`, `pillow`, `playwright`, ...), so the hook has a source of
truth to copy.

`requirements-test.txt` holds pytest and the plugins `pyproject`'s `addopts` makes mandatory,
and nothing else. It exists so a container can be made test-capable (`backend/Dockerfile.test`,
issue #577) without also acquiring ruff/mypy/mutmut/Playwright; `requirements-dev.txt` includes
it, so the pins cannot drift between the venv and that image.

⚠️ **A model or dataset the app cannot run without belongs in a requirements file, not in a
`RUN` line.** `en_core_web_sm` — the spaCy pipeline Presidio tokenizes with — was installed by
`RUN python -m spacy download` in `Dockerfile.prod` alone. That resolved a version at BUILD time
(unpinned), and `Dockerfile.blackwell` had no such step at all, so that image shipped PII
redaction with no pipeline to tokenize with. It was then pinned by release URL in
`requirements.txt` (spaCy models are not published to PyPI). Since v0.8.0 (RF-R1) the backend
has no spaCy at all: the engine reads the same `en_core_web_sm` 3.8.0 wheel through its own
model manifest (`engine/models/manifest.toml`).

`alembic upgrade head` is **production-only** — dev applies migrations automatically on
backend startup via `app/db/migrations.py`.

## Conventions / patterns

- Keep files under ~300 lines; Google-style docstrings. Split oversized modules rather than
  growing them — see `docs/` and the per-package CLAUDE.md files for the existing splits.
- **Fat backend, thin frontend**: business logic, aggregation, and domain formatting belong
  here. The API sends pre-formatted display fields (`formatted_duration`, `display_status`,
  `resolved_speaker_name`, …) so the SPA renders rather than recomputes.
- **No mocking in production code paths** — mocks belong in test fixtures only.
- Tests that need Redis/Postgres/OpenSearch run against the real service or document the
  dependency; don't silently skip.
- **Vendor-clean core.** There is deliberately no managed-edition code in this repo (no
  `app/services/cloud` directory — the commercial repo injects its own at build time). Core
  code must never name the edition's vendors: CI's seam-guard greps `backend/app` (and
  `frontend/src`) for `clerk|stripe` and fails the build on a match.

## Gotchas

- Settings that look like `.env` vars are often **DB-backed** (`SystemSettings`) with coded
  defaults in `core/constants.py`, editable in the admin UI with no restart. Check there before
  adding an env var — several subsystems (redaction, watch sources, engine/boundary config)
  deliberately have **no** required `.env` entries.
- The GPU worker, CPU worker, and `celery-redaction` worker load different models. Don't import
  a model-loading module into a task that runs on the wrong queue.
- **FFmpeg is not a Debian package in these images.** `docker/ffmpeg.sh` builds the signed
  upstream release into `/opt/ffmpeg` for the three backend Dockerfiles (profile `backend`)
  and the engine image (profile `engine`: no network, file/pipe only, no OpenSSL) and holds the
  version, sha256s, configure flags and package lists; PyAV is compiled against it. **Only the
  encoders, muxers, filters and protocols on its `REQUIRED_*` lists are built** (every decoder,
  demuxer, parser and bitstream filter stays). Naming a new one in code (`-c:a x`, `-f x`,
  `.filter("x")`, a new output or upload extension) fails
  `tests/unit/test_ffmpeg_required_components.py` until it is added there, and `ffmpeg.sh verify`
  fails the image build if the binary lacks a listed one. To bump: change `FFMPEG_VERSION`, run
  `backend/docker/ffmpeg.sh check-signature` (needs gpg and git), pin the sha256 it prints. A
  new external library goes in `COMMON_FLAGS` and its packages in the `COMMON_*_PACKAGES` lists.
  NVENC (`h264_nvenc`) is built into every image; it needs an NVIDIA driver >= 570 and the
  container capability `video` at run time.
