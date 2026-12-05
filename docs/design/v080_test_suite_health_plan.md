# v0.8.0 test-suite health plan (#779 allowlist paydown, #778 collection cost)

Status: plan only, 2026-12-04, branch `release/v0.8.0` (HEAD `60705238f`). Written to be executed by a fresh agent.
Inputs read: issues #778/#779 incl. their 2026-09-09 plan comments and 2026-09-12 audit comment,
`backend/tests/audit-allowlist.txt`, `scripts/audit_tests/CLAUDE.md`, `docs/design/v080_issue_triage.md`.
Full-depth earlier analysis (still valid, cite instead of re-deriving): gist
https://gist.github.com/attevon-admin/0fad765ce3863dacf46393543df43877.

## 0. State of the tree today (derived, not recorded)

The gate-hardening branch has merged: `5b6bd5ab` (no import-time `docker run`) and
`backend/tests/unit/test_no_docker_at_collection_time.py` are in HEAD. The issue bodies are stale.

| Fact | Value | How derived |
|---|---|---|
| BACKLOG findings | **20** (error-swallowed 10, weak-only 7, sleep-sync 3). `broad-raises` is already 0 (`3db859962`). | `cd backend && python3 ../scripts/audit-tests.py tests --json` -> `backlog`, `backlog_by_category`; unallowlisted 0, stale 0 |
| `failure-masking` exemptions | **6** lines, ACCEPTED, no BACKLOG marker, each with a written narrowing reason (allowlist lines 34-39) | the issue says 5; re-count with `rg -c '::failure-masking' backend/tests/audit-allowlist.txt` |
| Tests collected (default `-m 'not integration and not gpu'`) | **32,566 in 2,282 files** | `collect-only -n0 -q` run below. The issue's "912 modules" is stale |
| One serial collection | **131 s wall (123 s user)**, `-n0`, `-X importtime` on, host load average 24 | measured once on 2026-12-04; NOT a baseline (loaded host, importtime overhead). Re-baseline per M1 |
| Test files that mention pyannote/whisperx/faster_whisper/diarizer_native/model_manager | 146 | `rg -l ... backend/tests` |

Measurement lesson (new, record in the issue): `python -X importtime -m pytest ... 2> log` captured only 584
lines / 0.53 s because pytest's fd capture swallowed stderr during collection. Add `-s` (`--capture=no`) or the log
is useless. A second profiling run was deliberately not made here (task limit); M2 below does it.

## 1. Rules for every change in this plan

- Standing standards apply: fix the finding, never silence it (root `CLAUDE.md`); would the change still be an
  improvement if the auditor were deleted? A test you did not watch fail is not evidence (use a `git archive HEAD`
  tree under `.claude/tmp/ot-redcheck.*`, delete after). Docs consulted: pytest "How to invoke / writing plugins /
  skipping (string `skipif` conditions)" and pytest-xdist "Running tests in parallel" (`--dist`, `-n auto`,
  `PYTEST_XDIST_AUTO_NUM_WORKERS`, "each worker collects the full test set, controller compares").
- `audit-tests` is a whole-tree commit gate and a stale allowlist entry FAILS it. So a commit that deletes a test
  must delete that test's allowlist line in the SAME commit, and a fix commit deletes its own line.
- Lanes (own worktree under `.claude/worktrees/`) run only light checks: the touched test files, `audit-tests`
  (whole-tree, cheap), `scripts/safe-precommit.sh run --files <paths>`. No stack, GPU, or full suites in a lane.
  Items marked "pending wave run" are executed once by the coordinator on the merged tree.
- No edit under `backend/app/` (hot-reload restarts the dev backend and dispatches `search_index_maintenance`).

## 2. Interaction with the Rust pipeline (read first, it orders everything)

v0.8.0 replaces the Python media hot path (decode, ASR, diarization, voiceprint embedding; PyAnnote/torch removal
#572, asr-native #776, Rust voiceprints #1231) and deletes the Python code and tests for it. Classification below is
inferred from file content; the Rust lane owner must confirm against the final deletion list. Rule: **do not fix a
finding in a test the Rust pipeline will delete; delete the test and its allowlist line with the code.**

| Allowlist entry / culprit | Lives in | Verdict | Why |
|---|---|---|---|
| `integration/test_diarizer_lifecycle.py::test_model_manager_sequential_handoff` (weak-only) | torch + `ModelManager` transcriber/diarizer handoff, gpu-marked | DELETE WITH CODE | the in-process handoff it checks disappears when torch/pyannote leave the backend image (#572, #776). Fixing or even running it (Bucket C/D of the old plan) is wasted GPU time |
| `integration/test_diarizer_lifecycle.py::test_handoff_residue_within_gate` (sleep-sync) | same file, NVML residue gate | DELETE WITH CODE (or rewritten against the Rust sidecar's own VRAM gate; that is a new test, not this fix) | same |
| `failure-masking`: `integration/test_diarization_perf_gates.py::test_coexistence_under_simulated_cap`, `integration/test_speaker_embedding_cpu.py::_embedding_service`, `integration/test_native_embedding_equivalence.py::in_process_service` | in-process pyannote/WeSpeaker, ModelManager, legacy half of the equivalence comparison | DELETE WITH CODE | all three guard the legacy in-process path (#571 equivalence is the licence to remove it) |
| `test_embedding_migration_integration.py::test_throughput_benchmark` (error-swallowed) | v3->v4 speaker-embedding migration against live services | ~~DECIDE AT #572/#659~~ **[Cross-plan note 2026-12-04, optimization plan rev 2]** **DELETE WITH CODE in optimization lane LE-E** | #659 is obsolete: v3 and v4 are removed with no rollback (owner decision) |
| `integration/test_redaction_pipeline.py::test_detect_and_mask` | redaction (text PII), mutation-testing target | SURVIVES: fix | redaction **detection** is not in the media hot path. **[Cross-plan note 2026-12-04, optimization plan rev 2]** Audio masking (#1196 phase 2) is in v0.8.0 as optimization lane L3-A; it adds tests, it does not touch this one |
| `api/test_files_prepare_complete_upload.py`, `unit/test_multipart_upload.py` | upload/storage API | SURVIVES: fix | ingest endpoints stay Python even if decode moves; if upload moves to Rust, the API contract tests stay |
| `test_external_llm.py` (6 error-swallowed) | LLM provider config | SURVIVES: fix | untouched by the rewrite |
| `unit/test_auth_config_validation.py::test_every_category_has_keys_to_filter_on`, e2e (`test_auth_buttons`, `test_mfa`, `test_pki`, `test_ldap_oidc`) | auth | SURVIVES | untouched |
| `unit/test_settings_cache.py::test_ttl_expiry` + its 2 import-time Redis `skipif` | settings cache | SURVIVES: fix | untouched |
| `failure-masking`: `test_selective_reprocess.py::auth_token`, `integration/test_celery_queue_depth_live.py::raw_client`, `integration/test_orphaned_delivery_recovery_live.py::broker` | API and Celery/Redis broker | SURVIVES: keep as ACCEPTED (section 3) | Celery orchestration stays; if queue topology changes, the Rust lane updates the test, not this plan |
| #778 culprits: heavy imports in the ~146 pyannote/whisperx/model_manager test files, `torch`/`whisperx` module-level imports | transcription/diarization tests | SHRINKS WITH DELETION | measure after the Rust deletions merge; do not optimise them first |
| #778 culprits: root `conftest.py` `from app.main import app`, plugin autoload, `-n` count, import-time probes in 3 files | test infrastructure | SURVIVES | independent of the rewrite, do now |

Sequencing consequence:
1. **Now (wave 0/1, parallel with Rust work, no GPU, no stack): #778 measurement + infra levers; #779 survivor
   fixes only.** Both touch files the Rust work does not touch (see ownership check in section 5).
2. **During Rust lanes:** each Rust deletion commit removes the doomed tests AND their allowlist lines (the gate forces
   this: a stale entry fails). Add that line to every Rust lane brief. Net BACKLOG falls from 20 without anyone
   fixing those.
3. **After the last Rust deletion merges (wave 3):** re-run the auditor, re-derive the remaining list, close #779;
   re-measure #778 collection on the smaller tree and update the docs numbers once (not before, or the numbers rot).

## 3. #779 decisions

### 3.1 The "5" unmarked failure-masking exemptions: owner ruling requested, recommendation given

Currently 6 lines (not 5). All are ACCEPTED with a reason naming the narrowed exception. Recommendation (needs owner
sign-off; ask once, record the answer in the issue):
- **Keep as permanent ACCEPTED, not BACKLOG**, for the three that survive (`test_selective_reprocess::auth_token`,
  `test_celery_queue_depth_live::raw_client`, `test_orphaned_delivery_recovery_live::broker`): each narrows to a
  single dependency exception on an integration-marked test that needs a live service by design, and the skip message
  names the service.
- **Delete with code** the other three (section 2).
- Close the audit finding ("silent permanent exemption") by adding one sentence to the allowlist `failure-masking`
  section comment: "ACCEPTED lines in this section are permanent by ruling <date>, reason on each line; a new
  entry needs a narrowing to a named exception". File: `backend/tests/audit-allowlist.txt` (comment only).
- Proof: `python3 scripts/audit-tests.py backend/tests` still green (comment edit changes no key). No red-check needed
  for a comment; if the owner instead rules "backlog", prefix those reasons with `BACKLOG` and the count rises by 3,
  which contradicts "only shrinks", so do not.

### 3.2 Survivor fixes (lane L-A, one commit per concern, each deletes its allowlist line)

Decision: FIX unless noted. Test that proves each: watch it fail in a `git archive HEAD` tree with the defect
injected, then green.

| # | Entries (count) | Files | Fix | Proof |
|---|---|---|---|---|
| A1 | `error-swallowed` x6 in `backend/tests/test_external_llm.py` (`test_local_vllm_default_config`, `test_vllm_with_api_key`, `test_empty_api_key_when_required`, `test_user_has_ollama_running_locally`, `test_user_has_external_vllm_server`, `test_openai_with_custom_base_url_for_vllm`) | that file | Make every test offline (decision J5(a) of the old plan; the in-file exemplar `test_private_endpoint_is_refused_before_any_request` shows the shape): count `socket.getaddrinfo` calls and assert the count AFTER the call; assert the decision (`success is False`, specific message), not the exception type. `validate_connection` swallows its own errors, so never assert from inside a stub | red: in the redcheck tree make `validate_connection` open a real socket or return success; the test must fail. These tests also stop opening sockets to a LAN address in the fast suite |
| A2 | `error-swallowed` `test_files_prepare_complete_upload.py::test_prepare_then_complete_round_trip` | `backend/tests/api/test_files_prepare_complete_upload.py` | read the `try/except`, move assertions outside, let real exceptions propagate; if a dependency is optional use `pytest.skip` with a named reason before the body | red: raise inside the former `try` body; must fail not pass |
| A3 | `error-swallowed` `unit/test_multipart_upload.py::test_multipart_round_trip_against_real_storage` | `backend/tests/unit/test_multipart_upload.py` | storage down must SKIP with a message naming MinIO (probe in a fixture) or the test is marked `integration`; never pass | red: point at a closed port; today passes, must skip/fail visibly |
| A4 | `error-swallowed` `integration/test_redaction_pipeline.py::test_detect_and_mask` | that file (already `integration`-marked) | same as A2; redaction is a mutation-test module, so also check `scripts/run-mutation-tests.sh` module list is unaffected | pending wave run (needs stack) |
| A5 | `sleep-sync` `unit/test_settings_cache.py::test_ttl_expiry` | `backend/tests/unit/test_settings_cache.py` | monkeypatch the cache clock (`time.monotonic` or the cache's injectable clock; follow the in-file `_SessionSpy` pattern) instead of `time.sleep(0.3)` | red: with a TTL above 0.3 s the old test passes vacuously; new test advances clock past TTL and asserts expiry, and asserts NOT expired just before |
| A6 | `weak-only` `unit/test_auth_config_validation.py::test_every_category_has_keys_to_filter_on` | that test file + read `app/services/auth_config_keys` | needs an independent source of truth: the categories the HTTP layer routes (collect them from the router's category parameter or a `Literal`) and assert set equality with `CATEGORY_SCHEMAS` keys. Do NOT use `assert len(keys) > 0` (relocated noqa antipattern named in the allowlist reason). If no independent source exists after reading the router, ACCEPT with a rewritten reason (no `BACKLOG`) | red: add a category to the schema table without a route; test must fail |
| A7 | `weak-only` e2e: `test_auth_buttons::test_ldap_login_shows_gallery`, `test_mfa::test_mfa_login_shows_code_prompt` | `backend/tests/e2e/` | copy the repaired local-login sibling (assert gallery toolbar + user menu); remove the dead `page.on("console")` listener registered after load; B2 must be observed (which of the two MFA locators matches) before choosing | pending wave run (`./opentr.sh start dev --with-ldap-test`; use `scripts/run-dev-tests.sh` to manage overlays) |
| A8 | `weak-only` `e2e/test_pki.py` x3 | `backend/tests/e2e/test_pki.py` | prod+nginx+PKI overlay; assert rendered DN equals the presented cert's subject read from `scripts/pki/test-certs/clients/*.p12` fixture | pending wave run only; lowest priority, do last. If PKI runs are not in wave scope, leave BACKLOG and say so |
| A9 | `sleep-sync` `e2e/test_ldap_oidc.py::ensure_keycloak_running` | that file | replace `time.sleep(5)` after the port check with polling Keycloak `/health/ready` on management port 9000 with a bounded timeout. Keycloak taking ~600 s to first listen is normal (`start_period: 900s`) | pending wave run (`--with-keycloak-test`) |

Order inside L-A: A1, A5 (unit, light, no stack), A2, A3, A6, then A4/A7/A8/A9 (written in the lane, run in the wave).
Commit messages: `test(<one-scope>): ...`, one scope, no commas.

### 3.3 Not in this issue
- The `tautological-isinstance` detector grows the allowlist; split to its own issue AFTER #779 closes (old plan J4).
- Do not hand-edit counts in the allowlist or issue; re-derive from `--json`.

### 3.4 #779 acceptance (restated against today's tree)
Zero BACKLOG lines, or each remaining line re-justified as ACCEPTED without the `BACKLOG` prefix (A6, A8 candidates);
the 3 surviving failure-masking lines carry the ruling comment; the 10 Rust-doomed lines are gone because their tests
were deleted (not rewritten). Verify: `python3 scripts/audit-tests.py backend/tests` -> `backlog` 0 (or only ruled
accepts), `stale_allowlist_entries` 0, `selftest_failures` 0.

## 4. #778 plan: measure first, then only the levers the measurement justifies

Charter from `backend/tests/CLAUDE.md`: the two-pass `ddl_exclusive` split was rejected; re-propose only with new
evidence that collection cost can be shared. Answer it explicitly in the issue: xdist makes every worker collect the
full set and the controller compares them (pytest-xdist docs), so splitting invocations multiplies collection;
no stock mechanism shares it. Do not re-propose (old plan L7). Also rejected, with reasons already recorded: lazy
`app.main` import in root conftest (moves cost, does not reduce suite time, env must be set before import),
`--import-mode=importlib` (does not make imports cheaper; breaks `pytest_plugins = ["fixtures.*"]`).

Invariant for every change: **the set of collected test ids must be identical**, not just the count. Capture with
`-n0` for each selection the gate uses (`default`, `-m integration`, `-m gpu`, `-m multi_gpu`,
`--override-ini=addopts= -m ''`) before and after and `diff`; first prove it can fire by deleting one `def test_` in a
redcheck tree. Never commit an expected count. Rust deletions legitimately change the set: take the baseline
immediately before each such merge; the diff must then equal exactly the deleted ids.

Steps (lane L-B writes scripts/docs; coordinator runs timing on a quiet host: `git status --porcelain` empty,
`ps -ef | rg -c '[p]ytest'` = 0, record `uptime` beside every number, interleaved A/B, >=2 reps):
1. **M1 re-baseline** (before anything): `python -m pytest tests/ -k zzz_no_such_test_zzz -n auto`, `-n 16`, and
   `--collect-only -n0 -q`, from `backend/` with `backend/venv`. Post numbers with load average.
2. **M2 attribute: `python -X importtime -m pytest tests/ --collect-only -n0 -q -s 2> importtime.log`**
   (`-s` is mandatory, see section 0). Sort by self time (`sort -t'|' -k2 -rn | head -50`). Answer: share of
   `import app.main` closure, share of test-module bodies (torch/whisperx/pyannote imports among them), share of
   plugin imports (`playwright`, `pytest_cov`, `pytest_base_url`, `pytest_testmon`, `anyio`).
3. **M3 cProfile cross-check** (finds blocking syscalls importtime hides, as `5b6bd5ab` did):
   `python -m cProfile -o collect.prof -m pytest tests/ --collect-only -n0 -q`, then `pstats` by `tottime`; look for
   `select.poll`, socket, subprocess.
4. **M4 worker curve over TOTAL suite wall clock** (not collection time): `PYTEST_XDIST_AUTO_NUM_WORKERS=N` for
   N in 8,12,16,24,32,48, interleaved, >=2 reps, with `--junitxml`; `analyze-test-timing.py` on results.
   Runs by the coordinator in a wave; this is the only full-suite cost in the plan. Set the default from the
   minimum, exported by the runner scripts, NOT hard-coded in `pyproject.toml` (`-n auto` stays for CI/laptops).
5. Levers, each gated on M2/M3 showing a share worth the change:
   - **L3 plugin trim:** the host venv autoloads pytest-playwright, pytest-base-url, pytest-cov, pytest-testmon,
     anyio, axe-playwright that the backend suite does not need (pytest docs: `PYTEST_DISABLE_PLUGIN_AUTOLOAD`
     plus explicit `-p`). Put it in `scripts/run-backend-tests.sh` and `scripts/run-integration-tests.sh` only
     (coverage runs need `pytest_cov`; not `addopts`). Must keep `pytest_asyncio`, `xdist`, `pytest_timeout`; check
     anyio. Proof: id-set diff empty AND junit pass/fail/skip/error counts unchanged; red: drop `-p pytest_asyncio`
     and see async tests change status.
   - **L8 import-time probes**, only if M3 shows cost: `tests/api/test_files_streaming.py:26,82`,
     `tests/unit/test_uuid7_migration_guard.py:73`, `tests/unit/test_settings_cache.py:209,230`. Convert to string
     `skipif` conditions (evaluated at setup, not import; pattern in `test_no_docker_at_collection_time.py`).
     Note `test_settings_cache.py` is also touched by A5: same lane, avoid a conflict.
   - **Container bytecode (M5):** `PYTHONDONTWRITEBYTECODE=1` is inherited by `Dockerfile.test`; measure; if material
     unset only in `Dockerfile.test`, never in shipped images.
   - **Runner floor:** extend `scripts/run-backend-tests.sh` `tot == 0` guard to fail when `tot` drops versus the
     previous `last.xml` for the same selection. Needs a legitimate-drop rule, which is exactly what the Rust
     deletions need: make the rule an explicit `--expect-removed <file-of-ids>` argument rather than a bypass.
     Do this AFTER the Rust deletions are scheduled, not before, or it fights them.
6. Docs: `backend/tests/CLAUDE.md` collection paragraph and root `CLAUDE.md` "96 s of ~154 s" paragraph updated with
   re-derived numbers, the command, the load average and date; delete stale root `baseline.xml` if still present.
   Update these ONCE after the Rust deletions merge (numbers on a shrinking tree rot).

## 5. Lanes and sequencing

**[Cross-plan note 2026-12-04, optimization plan rev 2]** Cross-plan IDs: L-A1, L-A2 and L-B are **TS-A1, TS-A2, TS-B** in other plans. Worktrees
`.claude/worktrees/ts-a1|ts-a2|ts-b`, branches `v080/ts-<id>-<slug>`; agent sonnet / medium (TS-B's timing runs are
coordinator-only and never overlap the optimization plan's M0, M0-N or M5). TS-A1/A2 merge before the deletion lanes
(L3-D1, L3-D2, LE-E), which rebase and remove their own allowlist lines.

**Standards addendum (**[Cross-plan note 2026-12-04, optimization plan rev 2]**):** shell rules for the `scripts/run-backend-tests.sh` and
`scripts/run-integration-tests.sh` edits (TS-B): the shellcheck hook and `--help` kept accurate; Docker rules for
any `Dockerfile.test` change (non-root, pinned base, Trivy in the wave); Python rules (ruff, mypy, bandit) through
`scripts/safe-precommit.sh run --files`; tests that can fail: every fix watched red in an `ot-redcheck` tree.

| Lane | Scope | Files owned | Needs | When |
|---|---|---|---|---|
| L-A1 | #779 A1, A5, A2, A3, A6 (unit/api survivors) + section 3.1 comment | `backend/tests/test_external_llm.py`, `unit/test_settings_cache.py`, `api/test_files_prepare_complete_upload.py`, `unit/test_multipart_upload.py`, `unit/test_auth_config_validation.py`, `backend/tests/audit-allowlist.txt` | light checks only | wave 1, parallel to Rust lanes |
| L-A2 | #779 A4, A7, A8, A9 (written, run later) | `backend/tests/e2e/*`, `integration/test_redaction_pipeline.py`, allowlist | pending wave run (stack, LDAP/Keycloak/PKI overlays) | wave 1 write, wave 2/3 run; A8 optional |
| L-B | #778 M1-M3 scripts/measurement notes, L3, L8, runner floor | `scripts/run-backend-tests.sh`, `scripts/run-integration-tests.sh`, the three probe test files, `backend/tests/CLAUDE.md` | quiet host for timing (coordinator) | measure wave 0/1; docs after Rust deletions |
| Rust lanes (not this plan) | delete doomed tests and their allowlist lines in the same commit | `integration/test_diarizer_lifecycle.py`, `test_diarization_perf_gates.py`, `test_speaker_embedding_cpu.py`, `test_native_embedding_equivalence.py` (optimization L3-D1, Wave 3); `test_embedding_migration_integration.py` (LE-E, Wave E) | rule is in their briefs | **[Cross-plan note 2026-12-04, optimization plan rev 2]** Wave 3 / Wave E; #779 closes after LE-E |

Ownership/conflict check before dispatch: `rg -l` the Rust lanes' planned file list against the L-A/L-B files; the
allowlist file is touched by many lanes (merge conflicts are one line each; resolve by keeping both deletions).
A1 and A5 first because they are cheap, independent and also remove two things from the slow-collection set (A1
removes LAN socket opens from the fast suite).

Waves for the coordinator: wave 1 run = full unit/api suite once on the merged tree (id-set diff for L-B changes,
`audit-tests`, `--all-files` pre-commit). A7/A9/A4 run in the e2e/integration phase of the same wave only if overlays
are up; otherwise their allowlist lines stay until a wave that has them. Final wave: `audit-tests` backlog result and
M4 re-measure.

## 6. Verification summary

- #779: `cd backend && python3 ../scripts/audit-tests.py tests --json` -> `unallowlisted` 0, `stale_allowlist_entries`
  0, `selftest_failures` 0, `backlog` equals the count in section 3.4; each fix has a watched-red redcheck run.
- #778: id-set diff empty for all five selections; junit status counts unchanged for L3; M4 curve minimum chosen on
  total wall clock; before/after interleaved with load recorded; guard test
  `test_no_docker_at_collection_time.py` still passes; `unit/test_pytest_config_consistency.py` extended if any flag
  lands in a config file.
- Cleanup pass at the end of each lane: remove `.claude/tmp/ot-redcheck.*` and worktrees, `git worktree list` shows
  only main plus live lanes.

## 7. Open questions for the owner
1. The 6 failure-masking lines: keep the 3 survivors as permanent ACCEPTED (recommended)?
2. ~~Confirm the Rust deletion list…~~ **[Cross-plan note 2026-12-04, optimization plan rev 2]** Answered: optimization lane L3-D1 names the four files and LE-E
   deletes `test_embedding_migration_integration.py` (no v3/v4 rollback).
3. Is the PKI e2e overlay in scope for v0.8.0 waves (A8)? If not, leave the 3 `test_pki` lines as BACKLOG with the
   reason already written.
