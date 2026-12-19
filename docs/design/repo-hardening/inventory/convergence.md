# XL-5a converge audit: the red list (2026-12-18)

Tree: `hardening/phase-2` at `c2cd32e4c`. Reviewer: XL-5a, fresh, read-only. Plan:
[12 "XL-5"](../12-cross-language-drift-audit.md); goals [00-requirements](../00-requirements.md),
[15](../15-cleanup-to-zero-and-gates.md). Lanes still running when this was written: AUD-4 group C,
AUD-8, TST-4b, BE-8a s2, WAVEFIX-13; TST-6 p2 + XL-5b not started. Their rows say "in flight".

`$PY` = `backend/venv/bin/python`. Guards were run from the worktree root, each as `$PY <guard>` and
`$PY <guard> --empty`. Raw logs went to `.claude/tmp/xl5a/` and are deleted after this audit.

## 1. Guards on this tree

Exit codes are shown as `base/empty`; 2 means the guard could not run (missing tool or argument),
not a pass.

| Result | Guards |
|---|---|
| **Red with the committed baseline (exit 1)** | `check_cited_paths` 1/1 (11 citations, 10 files; the baseline is on `ZERO`), `check_docs_vs_code` 1/1 (6 new, 2 stale), `check_file_size` 1/1 (`CLAUDE.md::total` 8088 > 8087) |
| Green with the baseline, red under `--empty` (debt left in a baseline) | docs_pages (69), docstring_ratchet (1), duplicates (222), plan_coverage (5), query_bounds (2), ruff_ratchet (7), shell_helpers (2), sql_layer (4), style_literals (70), suppressions (96 reasons + 23 counts), test_skips (387), usage (37), layout `--rule backend` (4), layout `--rule root` (2), markdown_lint (4) |
| Green both ways | api_boundary, doc_references, eslint_ratchet, hidden_mypy, knip, migration_safety, naming_leaks, nuia, process_ids, raw_env, readme_budget, scripts_mypy, stylelint, svelte_unused, unused_css, vulture, layout frontend/scripts/tests, baseline_zero |
| Exit 2 when run bare (need hook-provisioned tools) | buf_lint, gitleaks_tree, sql_lint, yaml_lint, shell_dead_code (finds shellcheck 0.9.0 in `/usr/bin` before the venv's pinned 0.12.0), unused_pub (needs rust-analyzer 1.97.1). Pass 2, with the hook environments and `backend/venv/bin` on `PATH`: buf_lint 0/0, sql_lint 0/0, shell_dead_code 0/0, gitleaks_tree 0, yaml_lint 0/1 (1 entry). unused_pub was not run (no rust-analyzer); its hook, `guard-rust-unused-pub`, is the proof |
| No `--empty` (no baseline by design) | actions_pinned, parity_ledger, tier_matrix, shard_coverage (needs `--full`) |

`$PY scripts/guards/check_baseline_zero.py`: exit 0. `ZERO` lists 23 names. It misses 6 baselines that
are already empty: `complexity.txt`, `doc_references.txt`, `layout_frontend.txt`, `scripts_mypy.txt`,
`shell_dead_code.txt`, `sql_lint.txt`.

The all-files commit-stage hook log at the same commit (`.claude/work/hooks-verbose-c2cd32e4c/commit-stage.log`)
(99 hooks passed) shows four failed hooks: `mypy`, `guard-file-size`, `shfmt` (it rewrites
`scripts/release/65-rehearse.sh`: `helm_cpu_rc=0; helm_gpu_rc=0` on one line, added after SHFMT-0) and
`engine-clippy` ("files were modified by this hook": the clippy run writes a tracked file). The push-stage
log was still running when this was written.

## 2. Baselines (50 files besides `ZERO`)

- 23 are on `ZERO` and empty.
- 6 are empty but missing from `ZERO` (see section 1).
- 21 still have entries: docs_pages 69, docs_routes 135, docstrings 1, docs_vs_code 15,
  duplicates 222, file_size 1, layout_backend 4, layout_root 2, markdown_lint 4, plan_coverage 5,
  query_bounds 2, ruff_families 7, shell_helpers 2, size_stats.json, sql_layer 4, style_literals 70,
  suppression_counts 23, suppression_reasons 96, test_skips 387, usage 37, yaml_lint 1.

Four of these hold accepted exceptions that can never reach zero as baselines: sql_layer,
query_bounds and plan_coverage (each entry carries a K10 or K11 reason), and style_literals (all 70
lines say "waits on #125"). Three are not ratchets at all: docs_routes (a list of routes that must
keep answering), size_stats.json (a report snapshot, KR-B102) and suppression_counts (a cap on
suppressions that are kept with a reason). R15 allows only allowlist entries to survive, so these
move to allowlists (group B).

## 3. Allowlists (`scripts/guards/allowlists/`, 10 files, 613 entries)

| File | Entries | Reasons |
|---|---|---|
| migration_safety | 220 | accepted (applied history; intentional parallel builds, each reasoned) |
| rust_unused_pub | 301 | accepted (296 public-signature, rustc `private_interfaces`; 5 lint-required) |
| doc_references | 46 | **9 weak**: 5 "described as existing only on another branch" in `backend/app/db/CLAUDE.md` (stale text: delete it); 4 "prose" (`scripts/README.md` backend/celery, `testing.md` backend/e2e, `upgrading.md` backend/Celery, diarization corpus README): reword so they no longer read as paths |
| usage | 32 | **5 weak**: neural deploy/undeploy and rebuild cancel/finish/rollback say "the admin panel is phase-2 lane SM-E", a lane that does not exist; restate as "waits on #125" or delete the routes |
| unused_css 10, file_size 2, shell_helpers 1, suppressions 1 | 14 | accepted |
| naming_leaks, session-lifetime | 0 | n/a |

Outside this folder: `backend/tests/parity/audit-allowlist.txt` 60 (reasoned), `overload_swallow_allowlist.txt`
21 (WAVEFIX-13 adds rows), `a11y-allowlist.txt` 1 (#785, owner), `scripts/security/licenses-allowlist.txt`
1 (pip:mutagen, owner), `security/dependency-audit-allowlist.yaml` 0, importlinter `ignore_imports` 34.

## 4. The red list, grouped by fix lane

Each group is one lane, with disjoint files.

| # | Finding | Evidence | Fix (lane, files owned, deciding check) |
|---|---|---|---|
| **A** | **Base red now.** Comments cite moved files: `backend/app/core/constants.py` (split in fd8a00fe5), `backend/app/api/websockets.py` (d9dfc7621), `api/endpoints/version.py` (95b6319d1), `scripts/wn_oracle/` (7abeee829), `scripts/engine_fixtures/` | `check_cited_paths` exit 1: `bank_format.rs`, `vad_bench.rs`, `vad_parity.rs`, `silero_gpu.rs`, `wgelu.rs`, `oracle_vad.py`, `opentr-fresh.sh`, `write_bank_rust_fixture.sh`, `upgrade-phases-rollback-run.sh`, `spike-diar/src/migration.rs` | **FIX-BASE-RED** owns those 10 files. Caution: `engine/kernels/.../wgelu.rs` text is hashed into the PTX, so a comment edit means a GPU rebuild; get a coordinator ruling first. Deciding check: `check_cited_paths` exit 0 |
| A | `CLAUDE.md` total grew by 1 line after WAVEFIX-11 tightened it | `check_file_size` exit 1; `guard-file-size` failed in the hook log; that hook's name still says "CLAUDE.md 400", the cap is 200 | FIX-BASE-RED trims one line in the `CLAUDE.md` that grew. Deciding check: `check_file_size` exit 0 |
| A | `make_waveform_golden.py` imports the deleted Python `app.tasks.transcription.waveform_generator` (no Python kept for comparison); mypy overrides name deleted modules | hook log: mypy `import-not-found` at `engine/crates/ot-engine-audio/tests/golden/make_waveform_golden.py:17`; "unused section(s)" note for `v070_native`, `v070_pyannote`, `alembic.versions.*` | FIX-BASE-RED deletes the dead oracle script (the golden JSON stays committed). The `pyproject.toml` overrides go to BE-8a s2, which owns that table. Deciding check: `mypy` hook passes |
| A | `shfmt` rewrites `scripts/release/65-rehearse.sh` (two assignments on one line, lines 355 and 618) | hook log; `shfmt -d -i 4 -ci` | FIX-BASE-RED reformats the file. Deciding check: `shfmt` hook passes |
| A | `engine-clippy` modifies a tracked file during an all-files run | hook log `engine-clippy ... files were modified by this hook` | FIX-BASE-RED runs the hook and checks `git status` to find the file, then makes the build write outside the tree, or commits the regenerated file if it is a stale generated artefact. Deciding check: the `engine-clippy` hook passes on a clean tree |
| A | docs_vs_code: AUD-7b moved `/api/health` and `/api/workers` to `test-matrix-coverage.md` (2 new, 2 stale) | `check_docs_vs_code` exit 1 | FIX-BASE-RED corrects the routes in `test-matrix-coverage.md` and runs `--tighten`. The 3 env-reference ports are **in flight: WAVEFIX-13**. `PYANNOTE_METRICS_ENABLED` in the vendored legal annex goes to the owner |
| A | Root cause: waves run `lane-check.sh`, which skips the push stage, so the push-stage guards (`check-cited-paths`, `docs-vs-code`) regressed unseen; wave JUnit files stay in `/tmp/ot-backend-tests` (KR-P002 still open) | wave H `lane-check` 36/37; JUnit at `/tmp/ot-backend-tests/.../20261218T180657-3976265.xml` | **in flight: XL-5b** (pipeline). Add the push tier to the fast wave and a default artifact dir under `.claude/work` |
| **B** | Accepted exceptions sit in baselines, so R15 cannot be met: sql_layer 4, query_bounds 2, plan_coverage 5, style_literals 70 ("waits on #125"), duplicates 3 (standalone installer copies) | section 2 | **FIX-ALLOW-A** owns those guards (`check_sql_layer.py`, `check_query_bounds.py`, `check_plan_coverage.py`, `check_style_literals.py`, `check_duplicates.py`), their baselines, new `allowlists/*.txt` and the guard tests. It also adds the 6 empty names to `ZERO`. Deciding check: each guard green under `--empty` with only the allowlist, and `check_baseline_zero` |
| B | Not ratchets: docs_routes 135 (a contract list), size_stats.json (KR-B102), suppression_counts 23 (a cap on reasoned suppressions) | section 2 | **FIX-ALLOW-B** owns `check_docs_pages.py`, `size_report.py`, `check_suppressions.py`, those three files and their tests. docs_routes moves to `scripts/guards/contracts/`; size_stats becomes a generated report outside `baselines/`; counts move to an allowlist keyed per reasoned site. Deciding check: the same as FIX-ALLOW-A |
| **C** | Python leftovers: docstrings `chunk_plane.py::D417`; ruff_families 7 (`backend/alembic/env.py` ERA001/PTH118/PTH120, `check_usage.py` S105, 3 in `tools/engine-spikes/py`); `nosec` without a reason in `backend/alembic`; `hadolint-ignore` without a reason in `backend/Dockerfile.test` | `--empty` of docstring_ratchet, ruff_ratchet, suppressions | **FIX-PY-SMALL** owns those files (after BE-8a s2 merges, because both touch `chunk_plane.py`). Deciding check: the three guards with `--tighten` and an empty baseline line for each |
| C | layout_backend 4: `app/tasks/embedding_migration_v4_scope.py`, `imohash_recompute.py`, `speaker_embedding_migration.py` (JOB-3 DELETE rows not applied) and `backend/.test_durations` | `check_layout.py --rule backend --empty` exit 1 | FIX-PY-SMALL applies the move-map rows and regenerates the durations keys. Deciding check: layout backend green under `--empty` |
| **D** | Docs lint: markdown_lint 4 (`backend/CLAUDE.md` MD018, `tags/CLAUDE.md` MD055/56, `full-test-matrix.md` MD040); docs_vs_code 13 `PYANNOTE_*` names in `docs/upstream-patches/*` plus 1 dead link in `docs/results/rag/rag-evaluation-record.md`; the 9 weak doc_references reasons | sections 2 and 3 | **FIX-DOCS-LINT** owns those files: archived records go under an archive heading or get a dated "historical record" allowlist entry. Deciding check: markdown_lint, docs_vs_code and doc_references green under `--empty` |
| D | yaml_lint 1: `.pre-commit-config.yaml::document-start` | baseline | **in flight: XL-5b** (owns `.pre-commit-config.yaml`) |
| **E** | 14 deploy pages over 200 lines: installation/{deployment-variants, docker-compose, gpu-setup, hardware-requirements, troubleshooting}, operations/{backup-restore, prompt-engineering, upgrading, upgrading-to-0-6-x, upgrading-to-0-7-0, -api, -compose, restore, scheduled-backups} | docs_pages `long::` entries | **FIX-DOCS-DEPLOY** (AUD-6 follow-up) owns those pages and their docs_pages lines. Deciding check: `check_docs_pages.py --tighten` removes them, plus the docs build |
| E | Use pages over budget (faq, features/speaker-diarization, getting-started/first-transcription, 5 user-guide) and 47 screen pages with no image | docs_pages | **in flight: AUD-4 group C** (long pages) and **AUD-8** (images) |
| **F** | usage 37: 19 tasks with no test that calls the task, 7 endpoints or tasks with no caller, and others; plus the 5 weak "SM-E" usage reasons | `check_usage.py --empty` | **FIX-USAGE** owns task tests under `backend/tests/unit/tasks/`, `allowlists/usage.txt` and `baselines/usage.txt`. Deciding check: usage green under `--empty` |
| **G** | Shell: shell_helpers 2 (`backend/docker/ffmpeg.sh`, `scripts/test/e2e/update-visual-baselines.sh`); `shellcheck disable` without a reason (2 in `scripts/cli`, 1 in `scripts/test`); duplicates in `scripts/lib` (2), `deploy/compose` (2), `engine/xtask` (1) | `--empty` of shell_helpers, suppressions, duplicates | **FIX-SH** owns those files. Deciding check: the three guards with `--tighten` |
| G | duplicates in `.github/workflows` (1 file, 6 clones) | duplicates | **in flight: XL-5b** |
| **H** | Rust clones: duplicates in `engine/crates`, 91 files and 184 clones (RS-4 left them); test_skips in engine crates (11) | duplicates, test_skips | **FIX-RS-DUP** owns `engine/crates/**` and the engine part of duplicates.txt. Deciding check: `check_duplicates.py --tighten` with no engine line, `engine-clippy`, `engine-test` |
| **I** | Test suppressions with no written reason: `fmt` 202, `nosec` 33, `pragma: no cover` 3 in `backend/tests` | suppression_reasons | **FIX-TEST-SUPP** owns the test files it touches (after TST-4b merges). Deciding check: suppressions with `--tighten` and no backend/tests reason line |
| I | duplicates in `backend/tests`: 119 files, 175 clones | duplicates | **in flight: TST-4b** |
| I | test_skips 387; known-red skips still skipping in the unit tier: S004, S005-S006, S007-S015 (route caller, 36 skips), S016-S019, S035-S036, S038, S040-S043 | `check_test_skips.py --empty`; wave H JUnit | planned: **TST-5 s2** (tier markers). Not a new lane |
| I | `test_no_request_path_handler_swallows_an_overload` red (KR-T115) | wave H | **in flight: WAVEFIX-13** |
| **J** | 46 JSON 2xx operations with an empty response schema, plus 3 with no content (KR-P013, down from 81) | `backend/openapi.json` scan (e.g. `GET /api/admin/audit-logs/export`, `POST /api/auth/logout`) | **FIX-API-SCHEMA** owns those endpoint modules, `openapi.json` and the generated frontend types; starts after BE-8a s2. Deciding check: the scan returns 0; `openapi-snapshot` and `api-types-current` hooks pass |
| J | mypy global `ignore_missing_imports = true` (KR-P014) | `pyproject.toml:115` | **in flight: BE-8a s2** |
| **K** | bandit scans `backend/` only (KR-P019); `scripts/` is covered by ruff `S` alone | `.pre-commit-config.yaml` bandit-recursive `files: ^(backend\|\.claude/skills)/` | **in flight: XL-5b** (hook scope) |

**Owner list** (allowed to stay open):
- `layout_root` `database` and `tools` (RS-2, held);
- `TODO(owner)` and `PYANNOTE_METRICS_ENABLED` in the legal annex (KR-M002);
- pip:mutagen licence (KR-A010);
- a11y #785 (KR-A008);
- competitor-landscape TODOs (KR-M001, now at `docs/research/market-research/`);
- the paper's `\todo` slots (KR-M004; by design, until the paper benchmark runs);
- DB pool defaults (HANDOFF);
- GitHub secret scanning and push protection (a repository setting);
- the first Scorecard run (needs the default branch).

## 5. `known-red.tsv` (423 rows): status

| Kind | Rows | Closed | Open | How it was decided |
|---|---|---|---|---|
| test-fail and test-error | 174 | 173 | 1 (T115, WAVEFIX-13) | wave H JUnit (`5340db500`, 41,364 passed): 158 pass. T005, T013, T014 and T020 are gone with their routes (938e56b3c, 618c65295). The 10 integration rows (T026-T033, T111, T112) last passed in W0 run5 (`w0-run5-2026-12-17/gate/backend/integration.xml`); the release round proves them again |
| test-skip | 52 | 19 (the test no longer skips) | 33: 23 still skip in the unit tier (group I); 10 unproven (S001, S044-S052: overlay and e2e skips that only the release round with overlays can prove; KR-P018) | wave H JUnit per file |
| baseline | 148 | 102 | 46 (rows in groups A-I, plus KR-B057 for RS-2 and KR-B102) | current entries per file and scope |
| allowlist | 18 | 14 | 4: A002 (34 importlinter ignores, BE-2c per HANDOFF), A006 (9 weak reasons, group D), A008 and A010 (owner) | section 3 |
| marker | 8 | 5 | 3: M001, M002, M004 (owner list) | `rg TODO` |
| hook | 4 | 4 (H001: docs-typecheck passed in the hook log; H002: shear covers kernels and fuzz; H003: knip, svelte-unused and nuia exit 0 in this worktree; H004: buf_lint and markdown_lint run under `--empty` in a worktree once the hook tools are on `PATH`, pass 2) | 0 | |
| broken-path | 19 | 11 | 8: P001 (mutation not measured), P002 (JUnit in `/tmp`), P005 (0.6.x upgrade, proven in the release round), P013 (group J), P014 (BE-8a s2), P017 (no command named), P018 (release round), P019 (group K) | code read: P008 `/health/ready`, P009 pin, P011 prettier-plugin-svelte, P015 and P016 gone |

**Open: 95 of 423.**

## 6. R1-R18

| R | Status | Evidence |
|---|---|---|
| R1 | partly | whole-repo review done; the groups above are open |
| R2 | partly | duplicates guard covers every language; 222 baselined clones (H, I) |
| R3 | met | README.md 79 lines; readme_budget on `ZERO` |
| R4 | partly | one root compose file; the rest under `deploy/compose/`; layout_root keeps `database` and `tools` (RS-2, held) |
| R5 | met | `.env.example` 61 lines; generated env reference (ENV-3) |
| R6 | partly | docs_pages 69 entries (E, AUD-4 C, AUD-8); docs_vs_code red |
| R7 | met | `docs-site/docs/legal/acknowledgements.md` generated, `acknowledgements-current` hook |
| R8 | partly | chart with lint, kubeconform and schema in hooks; the k3d CPU and GPU installs wait for the release round |
| R9 | partly | `deploy/footprints.tsv` and page; `min_ram_gb` and the measured rows are still "not measured" |
| R10 | partly | contract inventory and UPG lanes merged; the upgrade from v0.6.1 is proven in the release round (KR-P005) |
| R11 | met | plans and briefs on disk |
| R12 | partly | process followed; the push-stage gap in waves (A) |
| R13 | partly | knip `--production`, unused Rust `pub`, route/task caller check, Rust and shell in duplicates all exist; Scorecard not yet run; secret scanning is an owner setting |
| R14 | met | plans cite their sources |
| R15 | **not met** | 21 baselines have entries (section 2) |
| R16 | **not met** | commit-stage all-files run: `mypy`, `guard-file-size`, `shfmt` and `engine-clippy` fail; push-stage guards `check-cited-paths` and `docs-vs-code` exit 1 |
| R17 | partly | layout standards and guards exist; layout_backend 4 entries; wave H move-ledger reds (WAVEFIX-13) |
| R18 | partly | inventory exists; 95 rows open; the final gated round has not run |

## 7. Passes

- **Pass 1** (guards, baselines, allowlists, known-red, R1-R18) found everything above.
- **Pass 2** re-ran the tool-dependent guards with the hook environments on `PATH` and ran
  `check_layout.py` once per rule, then read the finished all-files hook log. New findings:
  `shfmt` on `65-rehearse.sh` and `engine-clippy` modifying the tree (group A); layout backend 4 and
  layout root 2 under `--empty`; H004 closed.
- **Pass 3** re-checked sections 2-5 against all the logs and found nothing new, so the loop ends.
  Still open after pass 3: groups A-K and the owner list; the coordinator hands each group to one lane.
