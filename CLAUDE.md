# CLAUDE.md

Guidance for Claude Code working in this repository. This file holds only what applies
**everywhere**. Subsystem detail lives in nested `CLAUDE.md` files that load when you work in
that directory — see the map at the bottom. Long-form docs live in `docs-site/docs/`.

## ⚠️ CRITICAL: Always use `./opentr.sh` for the stack — never bare `docker compose`

**Start, stop, restart, shell, and logs go through `./opentr.sh` (e.g. `./opentr.sh start dev`).** It composes the correct overlay set (base + dev override + GPU/storage/etc.) so containers get the **correct database, MinIO storage, and env**. Bare `docker compose up/restart/exec` skips those overlays and can attach to a differently-configured stack — symptoms: a backend that ran migrations against the wrong DB, "table/relation does not exist" errors, or storage pointing at the wrong volume. If something looks schema-broken, first re-launch with `./opentr.sh start dev` (rebuilds + runs startup migrations against the right DB) before debugging further. Tests run against the **live stack**, so the stack must be up via `./opentr.sh start dev` (not bare compose) for backend integration/E2E tests to hit the correct DB/storage.

**This rule overrides any general "prefer `docker compose exec <service>`" guidance** from user-level or global instructions: in this repo, use `./opentr.sh shell <service>` to get a shell and `./opentr.sh logs <service>` for logs. The documented exceptions are the rebuild command in the next section and read-only cross-service inspection (`docker ps`, `docker compose logs`), which can't attach you to the wrong database.

## ⚠️ CRITICAL: Local code vs Docker Hub images

The prod, nginx and PKI overlays run the pre-built `davidamacey/opentranscribe-*:latest` images: **your local
changes are not in them until you rebuild** (symptom: 404s on new endpoints, missing UI features). The dev
override (Vite hot reload) is not auto-loaded when you pass explicit `-f` flags. Use the script, never a
hand-written `-f` list: `./opentr.sh start prod --build [--with-pki]` (builds backend, frontend **and docs**
from their `Dockerfile.prod`), `./opentr.sh rebuild-backend|rebuild-frontend` (dev, in place), `./opentr.sh build`.
A surgical prod recreate must run the one-shot `migrate` first (`--no-deps` skips it and the prod API does not
migrate itself). Never run `./opentranscribe.sh update` against local builds: it pulls from Docker Hub.

## ⚠️ CRITICAL: Never kill processes or containers to "clean up"

**Do not run `pkill`, `killall`, `kill -9`, or `nvidia-smi --gpu-reset`.** These are blocked by
`permissions.deny` in `.claude/settings.json`; this section is the reason why.

A blanket kill previously took down a **CUDA process mid-transcription and wedged the GPU, requiring
a full machine restart** — twice. A CUDA context that dies under `SIGKILL` does not always release
the device; the driver is left in a state no userspace command can recover. The same class of
cleanup ("kill everything related before starting fresh") has also destroyed running containers and
their state.

Instead:
- Stop the stack with `./opentr.sh stop`, restart one service with `./opentr.sh restart-backend` /
  `restart-frontend`.
- To free a GPU, stop the worker container — never signal the process inside it.
- If a task looks stuck, read `./opentr.sh logs celery-worker` first. A long transcription is
  usually still running.
- **Ask before anything destructive.** GPU 1 (RTX 3080 Ti) is this project's primary card, and
  **one card is the default**: the fresh-install scenario and the chart's GPU test both use one.
  ⛔ GPU 0 genuinely runs unrelated work (`tritonserver`, plus a standalone `b3c` /
  `diar-server:issue1` container) and **must never be touched**. GPU 2 (RTX A6000) generally
  hosts this machine's vLLM and may carry another project's jobs. **Use a second card only when it
  is reserved for the run** (booked in the host-coordination protocol, picked by index or UUID,
  `nvidia-smi` showing it idle). Multi-GPU work (`--gpu-scale`, `-m gpu`,
  `scripts/test/run-diarization-gpu-tests.sh`, the `--with-llm-test` legs) needs that reservation; without one,
  run the single-card legs and report the multi-card ones as pending, not as passed.

## Project Overview

Containerized transcription app. The Rust engine (`ot-engine`, a service in `docker-compose.yml`) does the model work: Whisper and Parakeet transcription (about 99 languages), speaker detection with a Rust reimplementation of the pyannote community-1 pipeline (speakrs), voiceprints, alignment and redaction detectors; the Python backend is the control plane, with optional LLM features. The engine is in every stack and is the only processing path: no `--with-engine` flag, no sidecar, no fallback (a missing or unready engine fails jobs visibly). Its secret file is created by every launcher; page: `docs-site/docs/operations/engine-preview.md`. Service inventory lives in `docker-compose.yml`; footprints in `deploy/footprints.tsv`.

## Development Commands

### `./opentr.sh` — primary script

Run `./opentr.sh` with no arguments for full usage. The ones you'll reach for:

```bash
./opentr.sh start dev                  # start dev environment
./opentr.sh stop | status              # stop all services / service health
./opentr.sh logs|shell [service]       # backend|frontend|postgres|celery-worker
./opentr.sh restart-backend|-frontend  # restart one service
./opentr.sh restart-backend --only celery-nlp-worker[,flower]  # just those containers (unknown name exits 2)
./opentr.sh backup | restore [--fresh <name>] backups/<file>.sql   # --fresh targets that fresh project only
./opentr.sh reset dev                  # ⚠️ DELETES DATA, runs full migration chain
```

### Fresh / isolated deployments (data-safety guardrails)

**Use `--fresh` for any throwaway or experimental stack — never develop against the live NAS data.** `./opentr.sh start dev --fresh <name> [--port-offset N]` runs in its own `otfresh-<name>` compose project (separate containers AND named volumes) and never loads the NAS/bind overlay; `./opentr.sh fresh-list`, `fresh-destroy <name>` (the ONLY destructive fresh op) and `data-paths` (check before deleting anything) round it out. If you see a `.opentranscribe-live-data` marker, you are looking at live data: do not delete. Port offsetting, `--with-*` overlay isolation (issue #347, policed by `backend/tests/unit/tooling/test_opentr_fresh_aux_isolation.py`), the exemptions and the NAS overlay: `scripts/notes/fresh-deployments.md` and `docs-site/docs/operations/fresh-deployments.md`.

### Test overlays (auth IdPs, mock LLM, mock ASR)

`./opentr.sh start dev --with-ldap-test | --with-keycloak-test | --with-authentik-test | --with-mock-llm | --with-mock-asr`, and `start prod --build --with-pki` for PKI/mTLS. Never start `scripts/test/mock-llm-server.py` as a bare host process. Flags, credentials and ports, the Keycloak pre-built-image story (do not raise its `start_period` without re-measuring) and the mock scenario models: `scripts/notes/test-overlays.md`.
### Multi-GPU: one engine per card (optional)

Run with `./opentr.sh start dev --gpu-scale` — **the flag is what enables scaling**. It runs one engine per card in `ENGINE_GPU_DEVICE_IDS` (default `ENGINE_GPU_DEVICE_ID`,`GPU_SCALE_DEVICE_ID` = GPU 1 + GPU 2 on this host once GPU 2 is reserved, never GPU 0; one card until then): `ot-engine` on the first, `ot-engine-b`/`-c`/`-d` from `deploy/compose/docker-compose.engine-scale.yml` on the rest (`scripts/lib/engine-scale.sh`). Every engine advertises itself in the Redis fleet registry; the backend and workers route batch jobs (`backend/app/engine_client/dispatch.py`) and live sessions (`backend/app/services/live/engine_pick.py`) across them, and the admin GPU panel reports each engine's card. `deploy/compose/docker-compose.gpu-scale.yml` is now only the queue worker that feeds them (`GPU_SCALE_WORKERS`, default engines x `OT_ENGINE_MAX_INFLIGHT`); no Python service holds a GPU. Each extra engine reads its own operator file (`engine/config/slots/`, own speakrs tune file). Detail: `backend/app/tasks/CLAUDE.md`.

### Docker build & push (production images)

Skill: `.claude/skills/docker-build-push/SKILL.md`; any build including `linux/arm64` requires `USE_REMOTE_BUILDER=true`, or it runs under QEMU. **Capability lives in the REPOSITORY and is restated in the TAG** (issue #680): `opentranscribe-backend` is CUDA, `opentranscribe-backend-lite` is CPU (the `lite` target of `backend/Dockerfile.prod`), each publishes `vX.Y.Z-<cap>-<arch>` legs assembled into a `vX.Y.Z` index that `:latest` is copied from. **`PLATFORMS` is an explicit override, not a default** (the old both-arch default published a CPU-only arm64 backend under the CUDA tag). Never transcribe the platform set into a doc or script: ask `./scripts/build/docker-build-push.sh list-platforms`. Table and the reserved `cuda-arm64`: `scripts/notes/docker-build-push.md`.

### Cutting a release — `./scripts/release/release.sh`, never by hand

**Do not hand-run git tag / docker push / gh release.** `./scripts/release/release.sh status | explain <stage> | preflight <v> | run <v> [--dry-run]`; stages are `preflight, bump, verify, build, test, scan, rehearse, tag, publish, smoke, promote, finish`, and `tag` / `publish` / `promote` / `finish` reach outside the repo (they need `--yes` and their `ask` rule in `.claude/settings.json`). Gates are overridable only with `--force-<stage> "reason"`, recorded in the ledger. `rehearse` requires the live stack stopped. Stage contracts, exit codes, the four rehearsal scenarios and the version-facts rule: `scripts/release/CLAUDE.md`, `docs-site/docs/developer-guide/releasing.md`, `.claude/skills/release/SKILL.md`.

### Backend / venv

Alembic runs automatically on dev backend startup; `alembic upgrade head` is production-only. The host venv for pre-commit, mypy, ruff, bandit and pytest outside Docker is `backend/venv/` (3.12; the image is 3.13). If missing: `cd backend && (python3.13 -m venv venv || python3.12 -m venv venv) && venv/bin/pip install -r requirements.txt -r requirements-dev.txt`. Install `backend/requirements-dev.txt`, not a bare `pip install mypy`: its pins are the ones the mypy hook mirrors. The backend installs no Python ML runtime; transcription, speakers, search embeddings and redaction run in `ot-engine`.

### Pre-commit / lint hooks

**Every commit must pass pre-commit, no exceptions, and never `--no-verify`.** The hooks are the same checks CI runs; a single hook by hand (ruff alone) is not a substitute, because mypy and prettier catch a different class of problem. Run the whole tree through the guarded wrapper, never bare `pre-commit` (issue #434):

```bash
scripts/dev/safe-precommit.sh run --all-files                       # commit-stage tier
scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push # push-stage tier
```

- **The gate is tiered (issue #688) and CI runs both tiers.** `run --all-files` with no `--hook-stage` runs the commit tier only, so run the push line too before pushing. `backend/tests/unit/tooling/test_precommit_stage_ci_parity.py` fails if a hook sits in a stage CI does not invoke.
- **Once per checkout:** `pre-commit install --install-hooks`. ⚠️ Never run it from a git worktree: `.git/hooks` resolves to the shared common dir and rewrites the hooks of every checkout.
- ⚠️ **NEVER run `git commit` (or a bare `pre-commit run`) while anything else is writing to this checkout.** Both stash every unstaged change in the whole repo, including another agent's in-flight work. `run --all-files` and `run --files` do not stash. The hazard is concurrency, not identity: a lone writer, an agent in its own worktree, or the orchestrator after every writer reported may commit; **two or more writers on one branch never**. Incidents, the three failure modes and the staged-snapshot trap: `docs/agent-workflow/pre-commit-and-concurrent-writers.md`. Read it before dispatching more than one writer.

### ⚠️ Fix the finding, never silence it

A hook failure is information. **Would this change still be an improvement if the linter were deleted tomorrow?** Legitimate: re-staging after prettier or `ruff format` rewrote the file; a type annotation for an untyped third-party call; `# noqa: <RULE>` with a written reason where the rule is inapplicable; fixing the test the auditor flagged. Not legitimate: `# noqa`, `# type: ignore`, `# fmt: off` or an eslint-disable to hide a real finding; widening to `Any` to stop mypy; moving a `noqa` so the tool honours it; an `audit-allowlist.txt` entry for something you could fix; `--no-verify`, never. Read the finding before calling it spurious; about half of the failures blamed on the stash window were real. The table and the worked example: `docs/agent-workflow/commit-gates.md`.

Manual frontend check: `./scripts/dev/frontend-check.sh [--no-claude] [--check-only]`. Inside Claude Code: `/fix-frontend`.

## ⚠️ Work order and tools (owner rule, every session and every agent)

1. **Order: code → merge into the integration branch → ONE full test run on the merged tree → merge to master.**
   Never a full suite per branch, per commit, or after fixing one failure. Fixing a failure re-runs only the
   failing tests. Screenshot/visual passes run once, at the end of a milestone.
2. **A lane runs only its commit hook plus the targeted tests for the code it touched.** The commit hook runs only the
   vitest tests related to the staged files; the full frontend suite runs at push stage and in the one full run.
3. **Use the tools; never hand-roll a check.** Whole tree: `scripts/dev/lane-check.sh` (every fast guard in parallel, via
   each hook's own entry), `scripts/dev/safe-precommit.sh run --all-files` (and `--hook-stage pre-push`). Subset:
   `scripts/dev/safe-precommit.sh run --files <paths>`. Auto-fix first: `ruff check --fix`, `ruff format`, the prettier
   hook, `eslint --fix`, and the guards' `--tighten` (file-size, style-literals, unused-css and raw-env tighten themselves in the hook: re-stage). Never `npx prettier` or `npx stylelint` by hand: `npx` can
   pull a different version than the hook's pin and reformat the tree.
4. **The tool misses a pattern? Extend the hook or rule (a ratchet), don't hand-hunt.** The tool flags something it can't
   auto-fix? Hand-fix that finding only.
5. Conventional commit messages with ONE scope, no commas (`style(frontend): ...`); the commit-msg hook rejects others
   only after the whole hook run, which wastes it.

## Testing

**Local-first.** CI runs the unit/API suite (fresh Postgres) and vitest as a safety net; the complete suite needs the live stack and runs locally. Full text: `docs/agent-workflow/testing-entry-points.md`.

- `./scripts/test/run-integration-tests.sh` is THE pre-merge gate (unit/API suite, the security suites re-run under `FIPS_MODE=true`, integration and gpu marked tests, schema drift; flags in its header).
- Without the dev stack (a worktree): `scripts/test/run-backend-tests.sh --throwaway-db <pytest args>`.
- A quick branch check: `./scripts/test/run-dev-tests.sh --full` (or `--fast`, `--backend-only`, `--e2e-only`, `--frontend-only`); flags in `scripts/notes/dev-test-gate.md`. `scripts/pipeline/ot-pipeline check|prep|round` is the entry for the merged-tree test and the release round (guide: `docs-site/docs/developer-guide/test-pipeline.md`).
- MinIO/OpenSearch-backed tests auto-enable when the dev stack is reachable and skip otherwise. Backend coverage is ENFORCED: `fail_under = 86` in `backend/pyproject.toml` is a ratchet floor; raise it when coverage rises, never lower it to pass. Frontend coverage is report-only.
- A test that cannot fail is worse than no test: `python3 scripts/guards/audit-tests.py backend/tests`, `cd frontend && npm run test:audit`, `scripts/test/run-mutation-tests.sh --module <m>` (detail: `scripts/guards/audit_tests/CLAUDE.md`).
- E2E (pytest + Playwright): `./scripts/test/e2e/run-e2e.sh` (full, headless), `scripts/test/e2e/run-e2e-smoke.sh`, `DISPLAY=:11 pytest backend/tests/e2e/ -v --headed`. **E2E suites must never persist changes to dev data**; negative login tests use a nonexistent account. Fixtures and gates: `backend/tests/CLAUDE.md`, `backend/tests/e2e/CLAUDE.md`.

### Browser automation (interactive debugging)

System tool at `~/bin/browser-tools/browse.js` — opens URL, runs actions (`fill:`, `click:`, `screenshot:`, `wait:`, `eval:`), captures console errors. Full action list and setup in `~/bin/browser-tools/README.md`. On XRDP, pass `--display=<live display>` (`:11` on this host today).

## Model Caching

Configured via `MODEL_CACHE_DIR` in `.env` (default `./models`). Volumes mount each cache (`huggingface`, `torch`, `nltk_data`, `sentence-transformers`) into the container's `~/.cache/...`. The engine's models live in `${MODEL_CACHE_DIR}/engine` (mounted at `/models/engine`); provision them with `./scripts/ops/download-models.sh`, check with `./opentr.sh engine healthcheck --ready`. Search embeddings come from the engine; there is no OpenSearch model cache.

Models persist across rebuilds (~2.5 GB total). Permissions auto-fixed by `./opentr.sh` startup; manual fix: `./scripts/ops/fix-model-permissions.sh` (chowns to `$CONTAINER_UID_GID`, default **1000:999** — the non-root `appuser`, whose GID is 999 because the Dockerfile uses `groupadd -r`; issue #580).

## Where subsystem detail lives

These load automatically when you work under the directory — read them before changing that
subsystem, and put new subsystem detail **there**, not in this file.

| Subsystem | File |
|---|---|
| Backend orientation | `backend/CLAUDE.md` |
| Every nested backend file (api, auth, db, alembic, models, schemas, core, utils, services/*: asr, diarization, search, redaction, watch_sources, transcript_document, ingest_artifacts, clustering, scim, and more) | `git ls-files 'backend/**/CLAUDE.md'` |
| ASR, hybrid mode, diarization, boundary correction | `backend/app/services/diarization/CLAUDE.md` |
| Celery pipeline, queues, GPU scaling | `backend/app/tasks/CLAUDE.md` |
| Services overview, LLM features, yt-dlp ingestion | `backend/app/services/CLAUDE.md` |
| RAG chat pipeline (retrieval, masking, prompting) | `backend/app/services/chat/CLAUDE.md` |
| **RAG design: the standard patterns and what runs them** | `docs-site/docs/developer-guide/rag-design-and-validation.md` |
| **RAG evaluation: how quality is measured, and the traps** | `docs-site/docs/developer-guide/rag-evaluation.md` |
| **RAG/chat: what is measured, what is NOT, and what to do next** | issue [#461](https://github.com/attevon-llc/OpenTranscribe/issues/461) (CLOSED, still the map: read its phased execution order before touching retrieval). #532 (hybrid summary synthesis) is CLOSED: it was measured, lost and deleted on 2026-10-09 (`docs/design/532_hybrid_summary_synthesis_plan.md`). |
| **Release themes: what each version is FOR, and its exit criteria** | `docs-site/docs/developer-guide/roadmap.md` (Developer Guide → Release Themes). The **live** issue/milestone view is the generated `/roadmap` page — never hand-edit its data, run `python3 scripts/build/generate-roadmap.py`. |
| Test suite: markers, gates, E2E fixtures | `backend/tests/CLAUDE.md` |
| Repo scripts + destructive-op warnings (detail moved down: `scripts/{guards/audit_tests,test/e2e,ops/pki,release,release-tests,bench/speaker_bank}/CLAUDE.md`, `scripts/notes/`) | `scripts/CLAUDE.md` |
| Release pipeline (12 stages, ledger, gates) | `docs-site/docs/developer-guide/releasing.md` |
| Full local test matrix (4 stages, overlay sub-matrix) | `docs-site/docs/developer-guide/full-test-matrix.md` |
| Frontend SPA (+ one file per folder under `frontend/src/`: `git ls-files 'frontend/src/**/CLAUDE.md'`) | `frontend/CLAUDE.md` |
| Docs site, generated tables + architecture diagram drift checks | `docs-site/CLAUDE.md` |

> **Traps that apply repo-wide** (full text: `docs/agent-workflow/repo-wide-traps.md`):
>
> - **Cosine scores.** OpenSearch `cosinesimil` returns `(1 + cosine) / 2`, not raw cosine, on reads (`raw = 2.0 * _score - 1.0`) and on writes (a `min_score` needs `(1 + raw) / 2`). Call the named functions in `backend/app/utils/cosine_space.py`; `backend/tests/unit/tooling/test_cosine_conversion_discipline.py` fails on an inline conversion.
> - **Chat masking (issue #52).** `transcript_chunks` stores transcript text UNREDACTED. A local model gets it unmasked, a remote provider gets masked text; the classification is by provider, fails closed, and an admin's `redaction.force_redact_before_llm` always wins. Built in `backend/app/services/chat/context_prep.py` and `masking.py`. Output redaction (`output_redactor.py`) is a separate display layer.
> - **Two maskers.** `mask_chunks()` addresses text by time range, `mask_digests()` by provenance (`segment_ids`); a digest through the chunk path comes back as the whole recording verbatim.
> - **Ranking is not mapping.** `retrieve_digests` ranks, `mapreduce.scope_digest_hits` maps; raising `size` gives no coverage guarantee.
> - **Scope.** In chat scope resolution `file_uuids=None` means all accessible and `file_uuids=[]` means match nothing; inverting them leaks the whole library.

## Conventions

- **Issues**: `gh issue create` bypasses form validation, so pass `--label` (a type label plus every applicable area label); then add the issue to the org Roadmap project and set Status/Priority/Epic/Target/milestone (`gh project item-add 1 --owner attevon-llc --url <issue-url>`). Full procedure, project ID and field handling: `.github/CLAUDE.md`.
- **Docker compose layering**: base `docker-compose.yml` + `deploy/compose/dev/docker-compose.dev.yml` (dev; `opentr.sh` names it, Compose never loads it by itself, and the base file alone is not a valid project) OR explicit `-f` flags for prod / nginx / pki / offline / gpu-scale / local. Overlays live under `deploy/compose/` (mode overlays), `deploy/compose/services/` (optional service sets) and `deploy/compose/dev/` (dev and test sets); the base file is always the first `-f`, so every relative path in an overlay resolves from the repo root.
- Always `docker compose` (with space), never the legacy `docker-compose`. Conventional commits: `<type>(<scope>): <summary>`.
- `.env` is never overwritten without confirmation; `.env.example` is the editable template — keep new vars in sync.
- Keep code files under ~300 lines; Google-style Python docstrings; light/dark mode parity for any frontend change.
- **i18n is a requirement of EVERY release.** Any user-facing copy lands in all **12** locales (`frontend/src/lib/i18n/locales`: ar de en es fr it ja ko nl pt ru zh; `ar` is RTL). `npm run check:i18n` enforces key PARITY, not translation, and a commit touching only locale JSON runs it through the `i18n-parity` hook (the `frontend-check` hook has no `json` type). The two traps in full: `frontend/CLAUDE.md` ("i18n").
- No mocking in production code paths — mocks belong in test fixtures only.
- Real integration testing: if a test depends on Redis/Postgres/OpenSearch, run against the real service or document the dependency. Don't silently skip.
- **LLM speaker-ID suggestions are never auto-applied** — they are surfaced with confidence scores for manual verification only.
- Iterate on existing patterns before introducing a new one. If you do replace an implementation, **delete the old one** — never leave two paths doing the same job. Stay in scope: don't modify code unrelated to the task at hand.
- Python imports go at the top **except** heavy optional deps (torch, pyannote.metrics, meeteval), which are imported inside the function so modules stay importable on CPU-only workers.
- Settings that look like they need `.env` vars are often **DB-backed** `SystemSettings` with coded defaults in `backend/app/core/constants/`, edited in the admin UI with no restart. Check before adding an env var.
- **Worktree → branch → PR, never a local merge onto `master`.** Use a `.claude/worktrees/<name>` worktree for deep, issue/PR-scoped work; when done, commit and push *that branch* to origin and nothing more. Build and test the branch itself (relocate its checkout if it needs the main repo's `.env`); never create a local merge into `master` to test "how it looks merged". Only once the branch is fully green does a PR open into `master`, and `master` changes only via that merged PR, never via a local `git merge <branch>` pushed directly (it bypasses review).
- **Where files live.** Worktrees in `.claude/worktrees/`, scratch in `.claude/tmp/`, private notes in `.claude/work/` (all git-ignored), generic tooling committed under `scripts/`; nothing in `~`, `/tmp` or beside the repo. Close every task with a cleanup pass; run `scripts/dev/orphan-check.sh` at start and end (reports only) and `scripts/release/release-tidy.sh` (dry-run, then `--yes`) at every wave end. Rules and lifetimes: `docs/agent-workflow/where-files-live.md`.
- **More than one writer in a checkout? ONE of them commits**, everyone else hands over exact paths plus a commit message. Inside a stash window your uncommitted work is GONE from disk and a green test run can have tested the OLD code: check the run used YOUR code. To watch a test fail against old code use a `git archive HEAD` tree (`ot-redcheck.` prefix), never swap files in the shared checkout. `audit-tests` is a whole-tree gate; commit with an explicit pathspec (and `git add` untracked files first). The reasoning and incidents: `docs/agent-workflow/pre-commit-and-concurrent-writers.md`.
- **Every `.py` edit under `backend/app/` restarts the hot-reloading dev backend, and startup dispatches `search_index_maintenance`.** That corrupted three reindexes in one day. Batch app-file edits and announce a measurement or reindex window before starting one. `--reload-dir app` in `deploy/compose/dev/docker-compose.dev.yml` keeps edits under `backend/tests/` from restarting it (before 2026-09-07 any `.py` under `backend/` did, which took the API down for ~15 s mid-run and showed as blank-SPA `wait_for_selector` e2e timeouts).
