---
title: Full Application Test Matrix
---

# Full Application Test Matrix

See also: [Releasing](releasing.md), [Testing](testing.md).

This is the **local** test matrix: everything worth running against a real stack before you
trust a change, staged so the cheap, CI-safe checks run first and the expensive, GPU-hungry ones
run last. [`scripts/release/release.sh`](releasing.md) is the **release** pipeline — its 12 stages exist
to cut and publish a version, not to re-derive test coverage. The two compose rather than
duplicate: Stage 1 here is what `release.sh preflight <v>` and `verify <v>` already run, Stage 3's
fresh-install/upgrade/lite legs *are* `release.sh rehearse <v>`, and Stage 4 here is nothing more than
"confirm `scan`/`build`/`publish`/`promote` are wired" — it does not reimplement them. Run this
matrix on a branch before opening a PR; run `release.sh` when you are actually cutting a version.

Every leg here wraps an existing script. This doc does not introduce new test logic — it
sequences `scripts/guards/validate-deployments.sh`, `scripts/test/run-integration-tests.sh`,
`scripts/test/run-auth-e2e.sh`, `scripts/engine/engine-smoke.sh`,
`scripts/release-tests/{test-fresh-install,test-upgrade}.sh`, and `scripts/release/release.sh` itself.
`scripts/test/test-matrix.sh` is a thin dispatcher over exactly this table — see
["Anti-staleness"](#anti-staleness) below.

## `scripts/test/test-matrix.sh` RUNS every leg

**Every stage executes its leg's real command and reports a real verdict.** This has not always
been true: stages 2, 3 and 4 used to check a precondition (dev stack up / stopped / scanners on
`PATH`) and then write `NOT-MEASURED … execution is a separate, future effort` to the report and
return 0. `scripts/test/test-matrix.sh all` therefore exited 0 having proven the eight Stage 1 checks
and the leg table's own doc-sync — and nothing whatsoever about GPU scaling, diarization, lite
mode, auth, PKI, fresh install or upgrade, while listing every one of them. A green checklist
that measured none of that is worse than having no leg at all, and it is gone.

Five outcomes, and none of them is a placeholder:

| Outcome | Meaning | Run exits |
|---|---|---|
| `PASS` | the leg ran and its own criteria held | `0` |
| `FAIL` | the leg ran and did not pass; the report names the log file | `1` |
| `SKIP` | the leg ran and reported **in its own words** that it could not measure this here — printed with that script's stated reason, counted, and repeated loudly at the end | `0` |
| `BLOCKED` | the leg found a precondition it could not meet | `3` |
| `ABORT` | the leg reported an operator abort (e.g. a declined `I UNDERSTAND` prompt) | `4` |

A run with any `SKIP` prints `A green matrix with skips is not a fully measured one.` — the same
discipline `scripts/guards/audit-tests.py` applies to its DEFERRED count.

`BLOCKED` and `ABORT` exist because collapsing every non-zero into `FAIL` made "the operator said
no" and "the rehearsal found a regression" look identical. `gr_confirmation_gate` in
`scripts/release-tests/lib/guardrails.sh` now exits `4` (it used to `gr_die`, i.e. `1`), and
`scripts/release/65-rehearse.sh` preserves `3`/`4` instead of flattening them — so a rehearsal
nobody agreed to run is no longer recorded as a rehearsal that failed.

**Exit codes are the shared contract** with `scripts/release/release.sh`: `0` pass, `1` gate failed,
`2` misuse, `3` precondition unmet, `4` operator abort. `test-matrix.sh` itself adds `5`
(`EXIT_NOT_MEASURED`): every leg that ran passed, but a smoke leg reported NOT MEASURED, which
must not share an exit code with a fully measured pass. Stage 3 legs additionally require
`--yes`, because they rebuild images and rehearse real deployments for hours.

⚠️ **This repo has two exit-code conventions**, and each leg declares which one its command
follows (the fifth field of `test-matrix.sh`'s `LEGS` table, shown by `--list`):

- `standard` — the contract above. Used by everything except the three smoke scripts.
- `smoke` — `0` pass, `1` check failed, **`4` NOT MEASURED**. Used by `gpu-scale-smoke.sh`,
  `engine-smoke.sh` and `lite-smoke.sh`, whose own headers document it.

So exit `4` means "operator abort" in one and "not measured" in the other. Declaring it per leg
is what lets the dispatcher report a smoke script's honest *"there is no running ot-engine
container"* as a `SKIP` with that reason, instead of misreading it as an abort.
`backend/tests/unit/test_test_matrix_execution.py` fails if a leg's contract stops matching the
script it wraps, if a leg names a path that does not exist, or if the placeholder ever returns.

Time budget follows from this being real: Stage 1 is minutes, Stage 2 is hours, Stage 3 is hours.
That is the honest cost of the coverage, not a reason to defer it.

## Coverage stance at a glance

Read this table before assuming a mode is covered — several gaps below were only found because
someone assumed "the matrix covers it" without checking which stage actually asserts what. Each
gap-hunt pass on this repo has found new ones; treat this table as a living record, not a
finished checklist. "Real" means the leg drives the actual application path (upload, restore,
login) and asserts on outcome, not just that a command exited 0.

| Mode | Stage / leg | Coverage | Known gaps |
|---|---|---|---|
| Dev — baseline | Stage 2A | Real: upload, e2e, chat vs mock + real vLLM, all 3 auth IdPs | Leg 4 (real vLLM) is **not reproducible on a 12 GB GPU** — the default model does not fit at any documented setting ([#608](https://github.com/attevon-llc/OpenTranscribe/issues/608)); see Cycle 2A below for the numbers and the (unverified) `--enforce-eager` escape hatch |
| Dev — GPU scaling | Stage 2B | Real: N-worker topology, concurrent uploads, OOM check | [#609](https://github.com/attevon-llc/OpenTranscribe/issues/609): the Flower leg only proves the worker answered a `?refresh=1` broadcast, not that N workers are registered in the plain `/api/workers` snapshot — that endpoint is a one-shot cache taken at Flower's own process startup and is never refreshed on a timer, so an unrefreshed read can omit a healthy worker forever |
| Dev — engine | Stage 2C | Real: the engine (`ot-engine`, in every stack) is ready, every model set is verified, it has never restarted, and on a GPU profile its process holds device memory (`engine-smoke.sh`) | `engine-smoke.sh` exits `4` (NOT MEASURED) when no engine container is found or a GPU profile cannot be confirmed without `nvidia-smi`. `test-matrix.sh` exits its own `EXIT_NOT_MEASURED` (5) rather than 0 whenever any leg reported NOT MEASURED. `run-integration-tests.sh` runs the same script in its GPU phase and files ANY non-zero exit as a FAILURE: the engine is never optional, so there is no "not expected here" skip. This is readiness and placement, not output quality: the diarization regression and perf suites (`test_diarization_regression.py`, `test_diarization_perf_gates.py`) are separate, and the perf gate measures one reference GPU only |
| Dev — lite/CPU | Stage 2D | **Topology-only** — proves no GPU worker/memory, uploads nothing | The pipeline itself (ASR/search/chat) is NOT exercised here — see the lite-mode rehearsal row below |
| Prod — model provisioning, cold cache | Stage 3, Scenario D (`test-cold-model-download.sh`, criteria `cold-cache-*`) | Real: this checkout's `download-models.sh` once, from an empty cache, CPU-only (no `--gpus`), with the backend and engine images under test (the engine's `models pull`, `convert`, `export-whisper` and `verify` for every set a default install provisions, plus the optional and licensed ones `OT_ENGINE_OPTIONAL_SETS` names, then the NLTK corpora); the cache checked on disk independently of exit codes (pinned sizes, the converted GLiNER-PII safetensors, the native Whisper export, a marker entry per set, the NLTK resources); nltk run on a `cp -al` copy must fail naming pathsec or leave a loadable corpus. A passing run becomes Scenario A's model cache | **Does not prove**: provisioning on a GPU host (the engine's pull, convert and export need no card); the installer's own prompts (`download_ai_models` is skipped under `OPENTRANSCRIBE_UNATTENDED=1`); a Hub outage or a rate limit (a failed pull is reported, not retried across runs) |
| Prod — fresh install | Stage 3 | Real: full install against a built image, model cache seeded from Scenario D's cold download when it passed (else the warm shared cache; `model-cache-source.txt` says which) | The installer's own `download_ai_models` is still skipped (`OPENTRANSCRIBE_UNATTENDED=1`); Scenario D is what runs the downloader |
| Prod — upgrade | Stage 3 | Real: version upgrade path | — |
| Prod — backup/restore/rollback | Stage 3 (`test-upgrade.sh` phases 06b, 12–17, [#598](https://github.com/attevon-llc/OpenTranscribe/issues/598)) — this leg now runs to completion across all 18 phases; two harness bugs that used to silently truncate it mid-run before ever reaching here are fixed ([#617](https://github.com/attevon-llc/OpenTranscribe/issues/617), [#618](https://github.com/attevon-llc/OpenTranscribe/issues/618)) | Real: `opentranscribe.sh backup`/`restore` (issue #613 — the shipped production command; the rehearsal staged `opentr.sh` for this until #613, which was itself an invalid bare-`docker-compose` invocation outside a repo clone) and `update --rollback`, damage injected via the real API, restore asserted by content digest (not row count) | `backup --encrypt` (unattended gpg needs a passphrase file the CLI doesn't support); the in-app scheduled-backup system (`backup_service.py`) has real unit/API coverage but no end-to-end restore proof — see [#604](https://github.com/attevon-llc/OpenTranscribe/issues/604) for its one known remaining defect (gnupg missing from the backend image); MinIO/OpenSearch restore is not touched by the DB restore path; phases 15/17's before/after digest comparisons can still race an async DB write settling after the harness's synchronization point — for the `speaker` table, gender-attribute writes are closed by waiting on `attributes_predicted_at IS NOT NULL` (#617's fix), and LLM speaker-suggestion writes are closed by waiting on no pending/in-progress `speaker_identification` Task row plus 3 consecutive stable digest polls (#620 item 5, a best-effort settle for any other writer, not a guarantee); `media_file` content and `system_settings.embedding_normalization_done` are closed the same best-effort way — `dbs_wait_for_media_file_settled`/`dbs_wait_for_system_settings_settled` wait for each table's content digest to stop moving before phase 06b's before-snapshot and the shipped-vs-wrapper backup diff, rather than tracking every individual writer by name ([#619](https://github.com/attevon-llc/OpenTranscribe/issues/619)) |
| Prod — lite-mode pipeline | Stage 3 (`test-lite-mode.sh`) | Real: full upload→ASR→search→chat against mocked cloud ASR + mocked LLM, no GPU/vendor key needed | Mock's per-request `?scenario=` override isn't reachable from `GladiaProvider` — the negative-path check restarts the mock container instead of driving it per-request |
| Prod — public-demo overlay on the lite images | Stage 3 (`test-lite-mode.sh`, phase 07d, criterion `lite-demo-overlay`) | Real: `deploy/compose/docker-compose.demo.yml` started on the lite stack's own images (no rebuild, no pull); frontend and backend healthy, `/api/health` 200 via the frontend, a write refused with `demo_read_only` | Reads no seeded demo data and does not run the reset script; the static nginx-upstream test still covers every other mode |
| Prod — v0.6.0 feature checks | Stage 3, all three scenarios (`lib/feature-checks.sh`; fresh-install phase 07, upgrade phase 11b, lite phase 07b) | Real, through the API and the stack's own Postgres: alembic head and the five v449 speaker columns; privacy policy GET/PUT/effective; hide-not-delete of a voice-made name; an audited voiceprint purge, including (on the REAL OpenSearch, through `lib/os-probe.py`) removal of an unstamped speaker document from every index while an out-of-scope decoy stays and a residual that names all ten measures at 0; a privacy-switch relabel that makes a voice-made name leave and re-enter the real chunk index through the actual resync worker, with the app's own drift scan seeing a stale index and clean after each relabel; a GPU pipeline check (CUDA allocation in the worker, torchcodec/torchaudio import, the app audio loader never importing torchcodec, a completed file with segments, speakers and a diarization engine, no torchcodec line in the worker log); txt/json/csv/srt/vtt/md/docx/pdf exports as real files; notification post-processing stages; organization routes 404 on community; the AWS-bucket failure message; the newest completed video's stored thumbnail is a non-empty image in the configured format (the rehearsal media includes a video, so a build whose FFmpeg lacks libwebp fails); every chunk of the newest completed file carries an embedding in the real chunk index (a stack whose neural search never came up fails; a configuration that disables it is an explicit SKIP). Upgrade only: the `privacy.identity_source_backfill` record, pre-existing speakers keeping their `display_name`, row counts of media_file/transcript_segment/speaker/task before and after (all populated before, none lost), the backfill's `stamped` equal to the table, and v448 resolving duplicate and superseded active task rows seeded before the upgrade, with the unique index present and a duplicate refused | **Does not prove**: the voice-made name is *seeded by SQL* (a real voiceprint match is not driven), so the hide/restore and purge checks prove the read policy and the purge, not the matcher; the audit-store readback is SKIPPED where `AUDIT_LOG_TO_OPENSEARCH` is off (the purge status's own audit reference is still asserted); the Gender "skipped when attributes pre-exist" branch is SKIPPED when detection itself wrote the attributes; the `skipped`/`done` outcome of the other stages is not checked beyond "terminal and not failed"; the pre-upgrade speaker names are compared only when the FROM schema has `display_name` and the corpus has speakers; the purge is irreversible and runs before the rollback tail (the rollback restores the pre-upgrade backup over it); lite skips the mutating, GPU and populated-upgrade checks; only the instance voiceprint switch is flipped (user and organization switches are covered by unit/API tests, not here); the purge is checked on documents the check seeds itself; reranker behaviour on the real engine is `tests/integration/test_reranker_engine_live.py`, not here; the GPU check asserts a pipeline ran, not transcript quality; the v448 index build is exercised on a few rows, so its lock time on a large `task` table is unmeasured; the GPU leg is the fresh-install and upgrade scenarios themselves (`TEST_USE_GPU`, default GPU 1), and `--cpu` records an explicit SKIP, never a silent one. Self-test: `selftest-feature-checks.sh` (an in-memory backend model with one defect injected at a time; no stack needed) |
| Dev gate — privacy planes and reranker on real services | `run-integration-tests.sh`, `-m integration` phase: `tests/integration/test_privacy_real_opensearch.py`, `tests/integration/test_reranker_real_model_parity.py` | Real OpenSearch on throwaway uuid-named indices (real chunk mapping; v3, v4, alias and legacy backup): drift detection and the resync selection, purge deleting by Postgres id from every index including UNSTAMPED documents, organization purge reaching stamped orphans but not another organization, residual counting an alias and its index once, an unreachable store reading as unmeasured. Real CPU cross-encoder: scores and order through the capped scoring pool equal bare `predict`, the process torch default is untouched, and no pool exists when nothing is reranked. | **Does not prove**: the real `search_index_maintenance` or re-index pipeline writes the label (the re-index dispatch is a recorder here; the rehearsal's `fc_check_label_index_resync` covers the live path); org/user switch layers on a real index; `benchmark_rag` itself (it needs a seeded corpus, a settled index and an LLM) or reranker latency; the integration phase skips these when no OpenSearch answers, so a stack-down run proves nothing |
| Prod — PKI/mTLS | Stage 3 | Real: client-cert auth, cert-less request rejected at the TLS layer | Prod+nginx only by design — no dev-mode variant exists (Vite can't terminate mTLS) |
| Prod — lite/gpu-scale as deployment modes | — | Compose-validated only (Stage 1.6) | No separate prod runtime pass — deliberate scope decision, since prod images behave identically to dev images for these flags and Stage 2 already proves the runtime behavior |
| Offline / air-gapped | Stage 1.6 | Config-validated only | No real network-namespaced offline install pass exists — do not read Stage 1.6 as proving offline mode works end to end |
| Image/release gates | Stage 4 | Real: scan/build/publish/promote wiring | `scan`'s security-tooling check is warn-severity, not blocking — verify trivy/grype/syft are on `PATH` before relying on it |

**Pattern to watch for**: nearly every gap this repo has found (#598–#604) was a script or
feature that looked covered because *something* referenced it — a doc section, a `RUN_*` env var,
a constant — but nothing exercised the actual failure path. When adding a new script or rehearsal
leg, ask "what does this look like when it silently does nothing, or does the wrong thing and
still exits 0?" and write that test first.

## Stage 1 — Static / no live stack

**~6-9 min. CI-safe: needs no GPU and no running stack.**

| # | Command | Pass criterion |
|---|---|---|
| 1 | `scripts/dev/safe-precommit.sh run --all-files` | Exit 0, no `files were modified by this hook`. Runs with `SKIP` set to the workflow's `SUPERSEDED_COMMIT_HOOKS` (the commit-stage hooks leg 1b supersedes, such as `frontend-check`), as CI does. Includes the backend test auditor and its self-test (`audit-tests`, `audit-tests-selftest`; the DEFERRED count must not rise) and the version-consistency check (`--mode ci`, all version sources agree, single Alembic head) |
| 1b | `scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push` | Exit 0. `--all-files` alone runs the commit-stage hooks only; this is the push tier CI runs as its second pre-commit step (frontend production build, whole-tree bandit, the whole-tree guards). The frontend build hook runs i18n parity, svelte-check, vitest with the coverage floors, the frontend test auditor and its self-test and the vite build (`guard-eslint-ratchet` lints the same tree in this stage); the `docs-build` hook runs the docs-site build |
| 2 | `./scripts/test/run-backend-tests.sh --require-fresh --summary` | Exit 0, 0 failures. ⚠️ `--summary` runs **no tests** — it re-reports `/tmp/ot-backend-tests/<checkout-hash>/last.xml`. `--require-fresh` refuses an artifact from a different commit or older than `OT_SUMMARY_MAX_AGE_S` (default 7200s); without it this leg passed on a two-day-old, 5-test artifact from another commit. Run the suite first: `./scripts/test/run-backend-tests.sh` |
| 6 | `./scripts/guards/validate-deployments.sh --json` | Every permutation `ok`, no "documented flag with no matrix entry" |
| 8 | `backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json` | Uncovered-route count not increased vs the prior run |
| 9 | `python3 scripts/security/dependency-audit.py` | Exit 0: no critical or high advisory in the locked npm, pip or cargo dependencies that is not in `security/dependency-audit-allowlist.yaml`. Exit 3 (a tool did not run, for example no network) is not a pass |
| 10 | `scripts/test/run-backend-tests.sh --throwaway-db tests/integration/test_migrations.py -m integration` | Exit 0, 0 failures, 0 skipped. Runs on a throwaway Postgres migrated with this tree's own alembic, so it needs no dev stack: fresh upgrade to head, round trip down to the last release and back, upgrade of each released schema dump. Does not prove the live dev database |
| 11 | `deploy/helm/tests/static.sh` | Exit 0. Step 1 of the chart test leg, from the pinned images of `deploy/helm/tests/tool-versions.env`, no cluster: `helm lint --strict` (Helm 3) for four values sets, `helm template` into `kubeconform -strict` at the cluster version, the schema refuses an unknown key in each `ci/` file, `ct lint`, `trivy config` with no high or critical finding, and the compose parity check. Exit 3: Docker, or Python with PyYAML, is missing. The k3d installs (`install-cpu.sh`, `install-gpu.sh`) are Scenario H of leg 3, not this leg |

Leg ids are `1.<row>`: row `1b` is leg `1.1b`. Rows 3, 4, 5 and 7 are gone: each was a check a hook leg above already runs (audit-tests and version-consistency in leg 1, the frontend check and the docs build in leg 1b), so a stage-1 run executed it two or three times. `--only 1.3`, `1.4`, `1.5` or `1.7` now exits 2 and names the hook that runs the check. The G0 command of a gated round is
`scripts/test/test-matrix.sh 1 --expect-head <sha>`, which runs both hook stages and the dependency audit.

### The gated round: one pinned commit, one verdict file

`--expect-head <sha>` makes the run refuse to start (exit 3, no leg runs, no ledger written) when the working tree is not clean or `HEAD` is not `<sha>` (a full or abbreviated commit id). Every run
that executes legs writes, beside `REPORT.md` in `.test-matrix/<timestamp>/`, a `status.tsv`: one
line per leg, tab-separated `leg`, `verdict`, `commit`, `seconds`. The verdict is one of the
words `REPORT.md` uses: `PASS`, `FAIL`, `SKIP` (not measured), `BLOCKED` (a precondition was not
met) or `ABORT` (the operator declined). A red leg is never retried into green. A fix round reruns
only the legs the fix touched, `scripts/test/test-matrix.sh --only <leg> --expect-head <new sha>`, and
writes its own `status.tsv` for the new commit. Nothing reads the file yet; the release round
reads it by hand.

This overlaps with, but is not identical to, what `./scripts/release/release.sh preflight <v>` and
`verify <v>` run (version consistency, the deployment matrix and the docs build are in both).
Run this stage standalone when you are **not** cutting a release; the release pipeline runs its
own gates, defined in `scripts/release/release-criteria.yaml`.

## Stage 2 — Dev-mode integration

**~2.5-4h total across four stack cycles.** Each cycle is a separate `./opentr.sh start dev ...`
invocation because the overlay combinations genuinely conflict (see 2B) or because isolating them
keeps a failure attributable to one leg.

### Cycle 2A — baseline + LLM + auth (one stack start, ~90-120 min)

```
./opentr.sh start dev --with-mock-llm --with-llm-test --with-ldap-test --with-keycloak-test --with-authentik-test
```

These five overlays safely co-run on one stack: each binds a distinct loopback port (mock-llm
`5199`, `--with-llm-test`'s vLLM `5195`, lldap `3890`/`17170` (LDAPS `6360`), Keycloak `8180`, Authentik `9022`),
none of them touches Celery worker scaling or `COMPOSE_PROFILES` (that's Cycle 2B's job), and only
`--with-llm-test` takes a GPU — pinned via `LLM_TEST_GPU_DEVICE_ID`.

⚠️ **`LLM_TEST_VLLM_GPU_UTIL <= 0.45` alone does NOT make the default model fit a 12 GB card — it
does not fit at ALL, at any tested setting** ([#608](https://github.com/attevon-llc/OpenTranscribe/issues/608)).
Measured on an idle 12 GB card (11.62 GiB visible to the container, every other GPU-resident
container stopped first so the *entire* card was free):

- Loading the model's weights alone (`--dtype float16 --quantization awq`, both hardcoded in
  `deploy/compose/dev/docker-compose.llm-test.yml`) consumes **~8.85–9.3 GiB**, independent of
  `--gpu-memory-utilization` — that flag only bounds the *planned* KV-cache pool, never weight
  loading.
- With weights loaded (~9.32 GiB) and the default `VLLM_COMPILE` mode's inductor autotuning then
  running, the engine crashes trying to allocate **another ~1.25 GiB** of scratch
  (`~10.87 GiB in use` when the allocation is attempted) — a floor of roughly **~10.6–10.9 GiB**
  against the 11.62 GiB visible, and this crash is not bounded by `--max-num-batched-tokens`,
  `--max-num-seqs`, or `--max-model-len` either.

So on a host whose only usable GPU has 12 GB, leg 4 (real vLLM) of this cycle is currently **⊘ NOT
MEASURED** — do not spend time chasing a `GPU_UTIL` value that will fit; none does. Two options,
neither verified yet:

1. Set `LLM_TEST_VLLM_EXTRA_ARGS=--enforce-eager` (compose passthrough added alongside this doc
   fix) to disable `torch.compile`/CUDA graph capture — the standard vLLM VRAM workaround, and the
   escape hatch that did not exist when #608 was measured. This removes the ~1.25 GiB compile
   overhead but was **not** re-measured against a 12 GB card; confirm it actually fits before
   trusting it as the new guidance.
2. Point `LLM_TEST_MODEL` at a smaller model that is known to fit instead.

On a **multi-GPU** host, point `LLM_TEST_GPU_DEVICE_ID` at a larger idle card (the default model is
proven on a 48 GB card; see the compose file header), or sequence the LLM legs (3-4 below) after
the transcription-heavy legs (1-2) finish if only the transcription GPU is available.

Run these legs serially against that one stack. LLM provider and auth method are both
single-valued DB-backed `SystemSettings`, so concurrent legs would race each other's config —
each leg restores its own configuration on exit.

`scripts/test/test-matrix.sh --only 2a` runs legs 1, 2, 3 and 5 of this table as one command:

```
scripts/test/run-dev-tests.sh --full --all-overlays --search-quality && scripts/test/run-auth-e2e.sh --cleanup --skip-pki
```

`run-dev-tests.sh` is what supplies the overlay orchestration (it starts mock-llm / lldap /
keycloak itself, reconciles the `auth_config` rows they need, and restores them on exit), which is
why the leg goes through it rather than calling `run-integration-tests.sh` directly;
`--search-quality` exists on that script specifically so this leg matches row 1 exactly. Leg 3's
chat suites run inside row 2's `run-e2e.sh` with the mock-LLM overlay up. **Row 4 (real vLLM) is
deliberately NOT in that chain** — `--with-llm-test` reserves a real GPU and is excluded from
`run-dev-tests.sh`'s overlay table by design, and on a single 12 GB card the default model does
not fit at any tested setting (#608, above). Run it separately on a multi-GPU host, or with a
confirmed-fitting `LLM_TEST_MODEL`.

| # | Command | Pass criterion |
|---|---|---|
| 1 | `./scripts/test/run-integration-tests.sh --coverage --search-quality --cleanup` | Exit 0; the search-quality phase reports a non-zero collected-test count |
| 2 | `./scripts/test/e2e/run-e2e.sh` | 0 failed. Visual-regression baseline failures must be explicitly triaged before release — never ignored as "known flaky" |
| 3 | `pytest backend/tests/e2e/test_chat.py test_chat_grounding.py test_chat_trace_panel.py` against `mock-gpt`/`mock-echo`/`mock-error`/`mock-reasoning` | Citations resolve, redaction masks apply, SSE completes, each error model surfaces the error it models |
| 4 | Same three files, provider repointed at `http://llm-test-vllm:8000/v1` | Real citations resolve to real segment ids; the local-provider redaction exemption fires (no masking of local-model input). **⊘ NOT MEASURED on a single 12 GB GPU** — the default model does not fit at any tested setting ([#608](https://github.com/attevon-llc/OpenTranscribe/issues/608), see above); run it on a multi-GPU host or a confirmed-fitting `LLM_TEST_MODEL` |
| 5 | `./scripts/test/run-auth-e2e.sh --cleanup --skip-pki` (PKI is Stage 3 only — no dev-mode PKI variant exists) | Per-method summary green; `GET /api/auth/session` returns 200 anonymous afterward, proving config was restored |
| 6 | — | The `RUN_*`-gated security suites (both FIPS modes) already run inside leg 1's `run-integration-tests.sh` — do not re-run them separately here |

### Cycle 2B — GPU scaling (separate stack cycle, mandatory, ~30-45 min)

```
./opentr.sh stop
./opentr.sh start dev --gpu-scale
```

This is a genuine conflict with 2A, not a convenience separation: `--gpu-scale` sets
`COMPOSE_PROFILES=gpu-scale` and swaps in `deploy/compose/docker-compose.gpu-scale.yml`'s worker topology (N
parallel Celery workers pinned to `GPU_SCALE_DEVICE_ID`), which is additive with none of 2A's
overlays. On a single-GPU host, set `GPU_SCALE_DEVICE_ID` to that GPU and stop `--with-llm-test`'s
vLLM first — both want VRAM.

`./opentr.sh start dev --gpu-scale --gpu-scale-default-worker 0|1` sets `GPU_SCALE_DEFAULT_WORKER`
**after** `.env` is sourced, so it wins where a pre-exported value would be silently overwritten
(`.env` is shared with the live stack and must not be edited). Use `0` when the engine runs on another card so the default `celery-worker` does not consume the `gpu` queue. Only `0` or `1`
are accepted and it requires `--gpu-scale`; misuse exits 2.

Run via `scripts/test/gpu-scale-smoke.sh`. `deploy/compose/docker-compose.gpu-scale.yml` runs exactly ONE celery
process (`gpu-scaled@%h`) with `--concurrency=GPU_SCALE_WORKERS`, so "N workers register in
Flower" was never the right pass criterion — it checks the pool's `max-concurrency` on that one
process instead, plus the optional default worker (`gpu-transcription@%h`) when
`GPU_SCALE_DEFAULT_WORKER=1`. Pass: the `gpu-scaled@*` worker is present in Flower's
`/api/workers?refresh=1` (⚠️ **not** the unrefreshed `/api/workers` — that endpoint is a one-shot
snapshot cached at Flower's own process startup and never re-inspects on a timer, so a worker
still importing torch/whisperx when Flower booted is absent from it forever; see
[#609](https://github.com/attevon-llc/OpenTranscribe/issues/609)) with `stats.pool.max-concurrency
== GPU_SCALE_WORKERS`, at least 3 concurrent uploads all reach `completed`, no CUDA OOM string in
`celery-worker-gpu-scaled` logs during the run, and batch wall-clock is less than N times a
single-file baseline.

#### Engine placement under gpu-scale / gpu-split — hardware-gated

The engine is one container shared by every worker topology, so there is no per-topology
sidecar routing to prove any more. What a static check cannot clear is **which card the engine
holds**: `ENGINE_GPU_DEVICE_ID` (default `GPU_DEVICE_ID`, else 1; never GPU 0) is applied by
`deploy/compose/docker-compose.engine-gpu.yml`, and the live proof is
`backend/tests/integration/test_engine_live.py`, `integration`/`gpu`-marked and therefore **never
run in CI**. It takes ground truth by process, not by the `device_ids:` reservation: the engine's
`docker top` pids against `nvidia-smi --query-compute-apps=pid,gpu_uuid`, mapped to nvidia-smi
indices, and fails if the engine holds memory on GPU 0 or on a card other than the configured one.
On the cpu profile it asserts the container carries no device reservation instead.

`--gpu-device N` moves `ENGINE_GPU_DEVICE_ID` with the other device ids. Use the flags, not
exports: `opentr.sh` sources `.env` after your environment, so an exported device id is
overridden, and it prints a warning for each one that lost.

```bash
./opentr.sh start dev --fresh xcard --gpu-scale --port-offset 300 --gpu-device <gpu>

cd backend && POSTGRES_PORT=<offset+5176> BACKEND_PORT=<offset+5174> \
  venv/bin/python -m pytest tests/integration/test_engine_live.py \
  --override-ini="addopts=" -m "integration or gpu" -v
```

The default worker (`celery-worker`, scaled up via `GPU_SCALE_DEFAULT_WORKER=1`) is also
diarize-capable; when it is up beside `celery-worker-gpu-scaled` the broker picks the worker and
the result is unattributable. Stop it with `docker stop` (not a signal) before measuring.

### Cycle 2C — engine readiness (~5 min, can fold into 2A)

The engine is a service of every stack, so Cycle 2A already exercises it; this leg asks the
questions a completed job does not answer. Run:

```
./scripts/engine/engine-smoke.sh
```

Pass: the container has never restarted, `ot-engine healthcheck --ready` exits 0, every set
`ot-engine models list` names reports `verified`, and on a GPU profile the engine's process
holds non-zero device memory. There is no PyAnnote fallback to rehearse: v0.7.0 has no Python
diarization path, so an engine that is down fails the transcription instead of degrading it.

### Cycle 2D — lite / CPU-only (~20 min)

```
./opentr.sh stop
./opentr.sh start dev --lite --fresh litecheck --port-offset 200
```

Run via `scripts/test/lite-smoke.sh`. Pass: stack healthy, no `celery-worker-gpu*` container in
`docker ps`, no stack process holding memory on any GPU (`nvidia-smi`). A transcription pass needs
a cloud ASR key — if one isn't configured, record `⊘ NOT MEASURED`, never a pass. Cover `--cpu`
mode with the same script and the same criteria.

⚠️ **This cycle is TOPOLOGY-only — it does not exercise the pipeline.** `lite-smoke.sh` proves the
absence of a GPU worker and of resident GPU memory, and needs a real cloud ASR key to go further
than that. It does **not** upload a file, run ASR, index it, search it, or chat over it. The actual
upload -> ASR -> segments/speakers -> search -> chat pipeline for a lite deployment is covered
with no vendor key required by **Scenario C inside Stage 3's leg `3`**
(`scripts/release-tests/test-lite-mode.sh`) — see that section for what it asserts.

## Stage 3 — Deployment mode (prod)

**~3-5h. Requires the dev stack STOPPED.**

```
./opentr.sh stop
BUILD_MODE=local PUSH_LATEST=false ./scripts/build/docker-build-push.sh all
./scripts/release-tests/test-fresh-install.sh --yes
REQUIRE_PREVIOUS=1 ./scripts/release-tests/test-upgrade.sh --yes
./scripts/release-tests/test-lite-mode.sh --yes    # Scenario C, detailed below
```

Pass: every assertion in each scenario's `REPORT.md` is `PASS`. This sequence is exactly what
`./scripts/release/release.sh rehearse <v>` runs — **that is the preferred invocation**, since it owns the
ledger and records the run against a real version. Use the raw commands above only when
rehearsing outside a release cut.

`scripts/test/test-matrix.sh --only 3 --yes` runs the same sequence by calling the stage script both
callers share:

```
scripts/release/65-rehearse.sh "$(tr -d '[:space:]' < VERSION)"
```

That is one engine with two callers, not two implementations: `65-rehearse.sh` runs Scenario A,
tears A's stack down so B can bind the stock ports, runs Scenario B, tears that down, then runs
Scenario C (lite). It is also *pure* — only `release.sh` writes the `.release/<version>/` ledger
— so running it from the matrix cannot corrupt a real release's recorded state. It replaced a
leg whose description said "fresh-install + upgrade" while its command was
`test-fresh-install.sh` alone.

⚠️ **Stage 2 leaves the dev stack UP and Stage 3 requires it STOPPED**, so `test-matrix.sh all`
reports every stage-3 leg `BLOCKED` unless you stop it. Either `./opentr.sh stop` between the
stages, or pass **`--auto-stop-stack`** — default OFF, and deliberately **not** implied by
`--yes`, because "I accept hours of runtime" is not the same consent as "you may stop the
deployment I am using". It prints the restart command when it stops the stack and again in the
summary.

### Stage 3, Scenario C — lite-mode full rehearsal

**~30-45 min. Part of leg `3`** (`65-rehearse.sh` runs it after Scenarios A and B), and
separately runnable by hand. **Requires the dev stack STOPPED** (same one-liner-defaults
constraint as `test-fresh-install.sh`/`test-upgrade.sh` — see
`scripts/release-tests/README.md`).

```
./opentr.sh stop
./scripts/release-tests/test-lite-mode.sh --yes
```

There is deliberately **no separate `3-lite` matrix leg**. There used to be, from before
`65-rehearse.sh` gained Scenario C — so `test-matrix.sh 3` ran this ~30-45 minute rehearsal
**twice**. The duplicate leg was removed rather than adding a `--skip-lite` to the stage script,
because leg `3` must stay exactly what `./scripts/release/release.sh rehearse` runs.

Runs the real `deploy/compose/docker-compose.lite.yml` (no-GPU, cloud-ASR-only) topology against a **mocked**
cloud ASR provider (`scripts/test/mock-asr-server.py`, a Gladia stand-in) and a **mocked** LLM
(`scripts/test/mock-llm-server.py`), so it needs no GPU, vendor API key, or network egress. Where Cycle
2D's `lite-smoke.sh` only proves the no-GPU **topology**, this leg drives the real pipeline: ASR
config creation, file upload, transcription completion against the canned mock transcript, segment
count / speaker count / distinctive-token assertions, hybrid search, an OpenSearch ML
deployed-model check, a chat turn against the mocked LLM with a real citation, the Alembic head,
and a negative-path (`MOCK_ASR_SCENARIO=error`) upload reaching `error` status with no leaked
credential in the error message. It ends with the demo leg (phase 07d): the demo overlay started
on these same images, recorded as its own criterion `lite-demo-overlay`.

Pass: every assertion in `REPORT.md` is `PASS`. Known gap, deliberately deferred (see
`backend/tests/CLAUDE.md`): the mock's per-request `?scenario=` override is not reachable from
`GladiaProvider` itself (issue tracked in the "known deviation" note in
`backend/tests/integration/test_lite_mode_mocked_providers.py`), so this leg's negative-path check
restarts the `mock-asr` container with `MOCK_ASR_SCENARIO=error` mid-run rather than driving it
per-request — safe here because, unlike the shared pytest module, this script owns its own compose
lifecycle serially.

**PKI/mTLS is prod+nginx ONLY.** There is no dev-mode variant and none should be invented — Vite
cannot terminate mTLS.

```
./scripts/ops/pki/setup-test-pki.sh
./opentr.sh start prod --with-pki --local-images vX.Y.Z   # the legs release.sh build made
RUN_PKI_E2E=true pytest backend/tests/e2e/test_pki.py -v
```

Before a release, run the leg on the images `./scripts/release/release.sh build vX.Y.Z` already made:
`OT_LOCAL_IMAGES_TAG=vX.Y.Z scripts/test/test-matrix.sh --only 3-pki --yes` (or
`scripts/ops/pki/run-pki-e2e-leg.sh --yes --local-images vX.Y.Z`). Without a tag the leg builds prod images
itself (`start prod --build`).

Pass: a client cert from `scripts/ops/pki/test-certs/clients/*.p12` authenticates at
`https://localhost:5182`; a request with no cert is rejected at the TLS layer (nginx), not served
as an anonymous 200.

`scripts/test/test-matrix.sh --only 3-pki --yes` runs
[`scripts/ops/pki/run-pki-e2e-leg.sh`](https://github.com/attevon-llc/OpenTranscribe/blob/master/scripts/ops/pki/run-pki-e2e-leg.sh),
which owns those three commands plus the orchestration they need and nothing else: it clears any
release-test stack still holding the stock `opentranscribe-*` names from an earlier Stage 3 leg
(via each scenario's own labelled `--cleanup`, which cannot reach production volumes), generates
the CA, brings up prod+nginx+PKI, waits for the mTLS listener on 5182, runs the suite with
`RUN_PKI_E2E=true` (without which `test_pki.py` skips wholesale and the leg would "pass" having
run nothing), and stops the stack again. `--keep-stack` leaves it up for inspection. It follows
the standard exit contract: `0`/`1`/`2`/`3`/`4`/`5`.

**Scope decisions, stated explicitly:**

- No separate prod pass is run for `--lite`/`--gpu-scale`. Compose validity is checked in Stage
  1.6, runtime behavior in 2B/2D, and prod images behave identically to dev images for those
  flags. This is a deliberate scope decision, not an oversight.
- Offline/air-gapped deployment is **config-validated only** (Stage 1.6). A real
  network-namespaced offline install pass is a known, currently uncovered gap — do not read
  Stage 1.6 as proving offline mode works end to end.
- **`opentranscribe.sh backup`/`restore` and `opentranscribe.sh update --rollback` ARE rehearsed**,
  by `test-upgrade.sh`'s phases 13-17 ([#598](https://github.com/attevon-llc/OpenTranscribe/issues/598)).
  Phase 12 asserts the rollback precondition (`# OT_PREVIOUS_IMAGE_TAG`) a real
  `update --version` records; phase 15 restores the phase-06b pre-upgrade backup over damage
  inflicted through the real API and asserts content digests, not row counts, match exactly
  (a delete+insert pair leaves counts unchanged); phase 16 runs the real
  `update --rollback` and asserts the FROM image serves the restored FROM database through its
  real API (login, file list, transcript text) — not merely that the command exited 0; phase 17
  proves the documented recovery loop (roll back -> re-upgrade) completes cleanly. A
  `ROLLBACK_INJECT_FAULT` self-check (`truncate`/`no-damage`/`stale-oracle`) deliberately breaks
  the tail so its own failure detection is exercised for real — see
  `scripts/release-tests/selftest-rollback-fault-injection.sh`. **Still NOT covered, deliberately**:
  `backup --encrypt` (unattended `gpg` needs a passphrase file the CLI does not support), the
  in-app scheduled-backup system (`app/services/backup/backup_service.py` — a separate implementation
  with its own real unit/API coverage but no end-to-end restore proof), and MinIO/OpenSearch
  restore (the DB restore does not touch either — asserted as R-11, not merely unclaimed). Full
  detail: `scripts/release-tests/README.md`.

## Test data & fixtures

What each stage actually uploads/transcribes, for developers extending this matrix or writing a
new rehearsal leg — none of it needs network access or a committed binary asset beyond what's
already in the repo:

| Stage / leg | Data source | Why |
|---|---|---|
| Stage 1, Cycle 2C | none (config/compose validation, or GPU memory check only) | no media needed |
| Cycle 2A (e2e, chat) | `backend/tests/e2e/conftest.py`'s `owned_media_factory` — uploads an ephemeral file per test, deleted in its own teardown | e2e tests must never persist changes to dev data (root `CLAUDE.md`) |
| Cycle 2A legs 3-4 (chat) | canned scenario responses from `scripts/test/mock-llm-server.py` (`mock-gpt`/`mock-echo`/`mock-error`/`mock-reasoning`), or a real `llm-test-vllm` model for leg 4 | exercises the app's actual error handling, not a stub that always succeeds |
| Cycle 2D | none — `lite-smoke.sh` is topology-only (no GPU worker, no resident GPU memory); it does not upload anything | see the "TOPOLOGY-only" warning above |
| Stage 3 fresh-install / upgrade | `scripts/release-tests/provision-test-media.sh` — derives small (under 5 MB) real-speech clips from real-speech assets **already in the repo** via `ffmpeg`, never a network fetch. Rejects the e2e suite's synthetic 440 Hz sine and `watch/podcast.mp3` (both silent-of-speech) specifically because the scenario's core assertion is "transcript is non-empty," which a tone or synthetic clip can't honestly prove | reproducible on any checkout, no decaying external URL, and the assertion means something because the source audio genuinely has speech |
| Stage 3 lite-mode | `scripts/test/mock-asr-server.py`'s canned Gladia-shaped response, reshaped from `backend/tests/fixtures/media/sample_transcript.json`, containing the distinctive token "Zylofenix" so search/citation assertions can confirm the right content actually round-tripped | no GPU, vendor API key, or network egress required for the whole `--lite` pipeline rehearsal |
| Stage 3 PKI | `scripts/ops/pki/test-certs/clients/*.p12`, generated by `scripts/ops/pki/setup-test-pki.sh` (gitignored, contains private keys — never commit) | real client-cert auth, not a stub |

If a future leg's fixture needs are **not** covered by one of the above (e.g., a rehearsal that
needs a specific language, a specific speaker count, or a specific duration), extend
`provision-test-media.sh`'s `SOURCES` list or add a new derivation step there rather than
committing a new binary fixture or reaching for a network URL — that script's header explains
the reasoning in full.

## Stage 4 — Image/release gates

**~45-90 min. Mostly already automated — this stage is "confirm existing automation covers it,"
not new work.**

```
./scripts/release/release.sh build <v>       # local images, every declared arch leg; non-host arches need USE_REMOTE_BUILDER=true, else 2-3h under QEMU
./scripts/release/release.sh scan <v>        # scans what build just produced
./scripts/release/release.sh publish <v> --yes
./scripts/release/release.sh promote <v> --yes
```

`scan`'s security-tooling check is a **warn**-severity preflight, not a blocking one — a missing
`trivy`, `grype`, or `syft` on `PATH` silently reduces scan coverage rather than failing the
stage. Verify all three are installed before starting Stage 4.

`scripts/test/test-matrix.sh --only 4` runs the scan for real:

```
scripts/release/50-scan.sh "$(tr -d '[:space:]' < VERSION)"
```

The **stage script**, not `release.sh scan`, for the same reason Stage 3 calls `65-rehearse.sh`:
`50-scan.sh` does the work, `release.sh` owns the `.release/<version>/` ledger, so the matrix can
run the gate without writing a ledger entry a real release would then read as current. The
dispatcher warns up front about any of the three scanners missing from `PATH`, so a thin scan
does not read as a thorough one. `build`/`publish`/`promote` remain `release.sh`-only: `publish` and
`promote` reach Docker Hub, and nothing outside the release pipeline should invoke them.

## Time budget

| Stage | Time |
|---|---|
| Stage 1 (legs 1.1 to 1.11; 1.1b adds the frontend production build) | 6-9 min before 1.1b, 1.9 and 1.10 were added; not re-measured |
| Cycle 2A | 90-120 min |
| Cycle 2B | 30-45 min |
| Cycle 2C | 20 min |
| Cycle 2D | 20 min |
| Stage 3 (fresh-install + upgrade) | 3-5 h |
| Stage 3 (lite-mode rehearsal) | 30-45 min |
| Stage 4 | 45-90 min (2-3 h if the remote builder is unavailable) |
| **Full matrix** | **~7-9 h — realistically one working day with triage** |

Sequencing: Stage 1 + Cycle 2A fit in one day. Cycles 2B/2C/2D plus Stage 3 fit in a second day.
Stage 4 happens naturally as part of an actual `release.sh run` — don't schedule it separately.

## Before a release: `test-matrix.sh pre-release`

`release.sh run` already runs Stage 1 (`preflight`/`verify`, except leg `1.1b`, which no release stage runs), the backend gate and smoke e2e (`test`),
Stage 3's rehearsal (`rehearse`) and Stage 4's scan (`scan`). `scripts/test/test-matrix.sh pre-release` runs only
the rest: `1.1b` (the push-stage hooks), `2a-overlays` (`run-dev-tests.sh --overlay-only --search-quality`: only the tests marked `overlay_gated`, the watch-sources e2e and the mock-ASR lite-mode integration tests, with their overlays up, plus the search harness; the rest of the backend gate is not repeated; `release.sh test` runs without the watch overlay, so the watch tests only execute here; add the marker to any new test that skips without an overlay and `test_overlay_gated_selection.py` enforces it), `2a-auth`, `2b`, `2c`, `2d` and
`3-pki`. Those two `2a-*` legs carry stage `pre`, so `all` and stage 2 do not run them a second time.

## Build once: test wave, soak and release checks on one set of images

Images are built once and every check runs against those images. The tools that make that
checkable:

| Tool | What it does |
|---|---|
| `./scripts/release/release.sh build vX.Y.Z` | Builds every leg once. `BUILD_TIME`/`SOURCE_DATE_EPOCH` come from the commit, and a re-run at the same clean HEAD reuses the legs (`legs.meta`); `RELEASE_BUILD_FORCE=1` rebuilds |
| `./opentr.sh start dev\|prod ... --local-images vX.Y.Z` | Runs those legs; builds nothing (dev builds only its dev-only frontend/docs images, unless `--no-build`) |
| `./opentr.sh start ... --no-build` | `up --no-build --pull never`: the images already in the daemon, never a build |
| `./opentr.sh fresh-destroy <name> --yes --keep-images` | New database, same images |
| `python3 scripts/test/stack-images.py record\|assert --fresh <name>` | Writes, then later asserts, the image ID of every service |
| `OT_GATE_START_FLAGS="--local-images vX.Y.Z"` | Makes every stack start `run-dev-tests.sh` makes keep those images |

The order, with `N` a free port offset:

```bash
# 1. Build once (pushes nothing).
./scripts/release/release.sh build vX.Y.Z
# 2. The pre-soak test wave on those images, then record their IDs.
./opentr.sh start dev --fresh gs --port-offset N --gpu-device 1 --local-images vX.Y.Z
python3 scripts/test/stack-images.py record --fresh gs --out .release/vX.Y.Z/wave-images.tsv
scripts/dev/safe-precommit.sh run --all-files
scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push
OT_GATE_START_FLAGS="--local-images vX.Y.Z" ./scripts/test/run-dev-tests.sh --full --fresh gs
./opentr.sh stop --fresh gs                # never fresh-destroy without --keep-images here
# 3. The multi-GPU soak on the SAME images, asserted.
./opentr.sh start dev --fresh gs --gpu-scale --local-images vX.Y.Z --no-build
python3 scripts/test/stack-images.py assert --fresh gs --in .release/vX.Y.Z/wave-images.tsv
# 4. Final release checks: build is reused, test and scan run on the legs.
./scripts/release/release.sh run vX.Y.Z --only build,test,scan
OT_LOCAL_IMAGES_TAG=vX.Y.Z scripts/test/test-matrix.sh pre-release --yes
# 5. Rehearse the unpushed commit (the live stack stopped).
RELEASE_REHEARSE_SOURCE=local ./scripts/release/release.sh rehearse vX.Y.Z --yes
```

## Anti-staleness

`scripts/test/test-matrix.sh` parses this document's leg tables and fails loudly if a documented leg
has no matching implementation in the script, or vice versa — the same technique
`scripts/guards/validate-deployments.sh` uses to keep its deployment matrix from drifting out of sync
with `opentr.sh`. Don't add a row here without adding its leg to the dispatcher in the same
change, and don't add a leg to the dispatcher without a row here.

## CI/CD readiness

- Every leg is non-interactive (`--yes` bypasses confirmation prompts).
- Exit codes follow `release.sh`'s stable contract: `0` pass, `1` gate failed, `2` misuse, `3`
  precondition unmet, `4` operator abort, `5` NOT MEASURED (every leg that ran passed, but at
  least one reported it could not measure).
- `--json` output matches `release.sh`'s shape: `{stage, leg, status, criteria[], next[]}`.
- State is held in a gitignored per-run ledger; nothing persists across invocations except that.
- Stage 1 needs no GPU and is the CI-safe subset. Stages 2-4 need a GPU runner and a stack that
  only one job touches at a time — serialize, never fan out in parallel.
- **No AWS-specific logic, credentials, registry names, or pipeline definitions belong in this
  repo.** The core is vendor-clean (see `backend/CLAUDE.md`'s note on the absence of
  `app/services/cloud`). A future consumer, such as a separate deployment repo or a CI job,
  shells out to `scripts/test/test-matrix.sh <stage> --json --yes` and reads the exit code. That's
  the entire contract surface this repo owns, in the same spirit
  `scripts/release/release-criteria.yaml` states for its own gates: "If a second consumer ever
  appears (a CI job, an AWS promotion job), add its stage here and wire it the same way —
  bidirectionally, or not at all."
