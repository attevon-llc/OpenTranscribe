# Test inventory: measure before deleting (TST-1, R11)

Taken on `2b35e41f3` (branch `hardening/phase-0`), 2026-12-17. Read-only: no test, baseline or hook
changed. This note feeds TST-3 (deletions), TST-4 (merges), TST-5 (speed) and BE-1 (engine names).
The only pytest command run was `pytest --collect-only`. Every other number comes from the W-pre
report folder (`.claude/work/repo-hardening/w-pre/`, run on `b4035b9dc`) or from static analysis of
the tree, and each section says which.

## 0. What the input folder did and did not hold

| Input the plan names | In the folder? | Consequence |
|---|---|---|
| JUnit XML per phase (`junit-backend/`) | No. `junit-backend/runs/` and `/tmp/ot-backend-tests/<hash>/runs/` are empty | No per-file runtime table and no `analyze-test-timing.py` output. Timing comes from the runner log: phase wall clocks, the "slowest 25" block of each phase, and the 45 timeouts |
| Coverage data with per-test contexts | No. `w-pre/.coverage` is a whole-run file (`has_arcs`, 1,592 files, one empty context, `line_bits` empty) | The "tests whose covered lines are a subset of another's" analysis cannot be done. Substituted by exact-body duplicates found in the AST (section 2) and by the jscpd clone pairs (section 3). A re-run with `--cov-context=test` is the one way to do the real analysis; it belongs to a wave, not to this lane |
| E2E log | Yes, no failures, skip ceilings not measured | Not used for tests of the backend tree |

## 1. Size and time (measured)

`pytest --collect-only -qq -n 0 -m ""` over `backend/tests` collects **40,691 tests in 2,961 files**
(54 s in one process, warm cache; the first cold pass over `tests/unit` alone took 90 s). The gate's
own count was 39,292 passed + 110 failed + 48 errors + 133 skipped + 89 xfailed in the unit/API
phase, plus 570 integration-marked.

| Directory | Files | Tests | Collect wall (single process, includes about 5 s startup) |
|---|---|---|---|
| `tests/unit` | 2,272 | 31,267 | 90 s cold, within the 54 s whole-tree pass when warm |
| `tests/api` | 444 | 6,272 | 35 s |
| loose `tests/*.py` | 51 | 1,121 | not separable |
| `tests/eval` | 49 | 859 | 11 s |
| `tests/integration` | 102 | 641 | 18 s |
| `tests/redaction` | 35 | 403 | 7 s |
| `tests/pki_auth` | 4 | 105 | 6 s |
| `tests/transcription`, `tests/services` | 2 + 2 | 17 + 6 | 5 s each (startup only) |
| `tests/e2e` | 149 files | 0 collected here (own rootdir) | 3 s |

Collection is cheap once, costly in multiples: the unit/API phase ran `-n 24` workers, and each
worker collects the whole tree, so about 24 x 54 s of CPU goes to collection before the first test
runs; the "collection determinism" phase collects twice more (129 s wall). TST-5 should measure
`--dist loadgroup` against collecting once and sending ids.

Phase wall clock (`integration-tests.log`):

| Phase | Wall | Result |
|---|---|---|
| Unit/API suite | 2,298 s | 110 failed, 48 errors |
| FIPS security suites | 49 s | 382 passed |
| Integration-marked | 1,569 s | 10 failed, 550 passed, 10 skipped |
| Collection determinism | 129 s | pass |
| Integration (self-contained) | 98 s | 41 passed |
| GPU-marked, schema drift, others | 24 s, 17 s | pass |

### The one timing finding that matters (TST-5)

All 25 slowest tests of the unit/API phase are **fixture setup**, 260 to 489 s each, in four plan
modules: `test_admin_file_query_plans.py`, `test_auth_query_plans.py`,
`test_chat_query_natural_plans.py`, `test_chat_scope_query_plans.py` (these four hold 40 tests; the 25 slowest
alone sum to 11,493 s of setup). 25 modules declare a `PLAN_SEED` and each takes its own copy of
the cached `ot_seed_*` template database; with 24 workers copying at once the copies queue. This is
the barrier pattern `analyze-test-timing.py` describes, not work. It also explains the failures:
**45 tests died on the 300 s `--timeout`**, and 3 failed with `database "ot_seed_..." ... dropped or
renamed`. The cure is a shared copy per worker (or an `xdist_group` per seed) and not a longer
timeout.

Integration phase top: `test_voiceprint_backup_roundtrip` setup 27 s, `test_engine_live` 20 s,
`test_deletion_residue_live` (a dozen cases at 10-18 s each). No setup queue there.

### What the W-pre failures say about test quality (not a deletion list)

Grouped by cause, from the failure sections of the log: redis refused at `127.0.0.1:1` (about 240
tracebacks, a deliberately dead address read by a code path that no longer swallows it); 45
timeouts (above); 42 `PendingRollbackError` after a failed seed; 28 `TypeError ... unexpected
keyword argument 'db'` or `takes 2 positional arguments but 3 were given` from stubs
(`speaker_os_seams`, `cluster`, `sent`, `queued`) whose signature no longer matches the function they
replace. The last group is test code drifted from app code: a stub that cannot be called is a test
that fails for its own reasons. Hand to the lane that owns the red list; do not delete.

## 2. Deletion list

Rule applied: a test is listed only when its body, its decorators, its arguments and every
module-level name it reads in its own file are **identical** to a surviving test's (hash over the
AST, `backend/tests`, 29,014 test functions), so the survivor covers exactly the same lines. Each
delete needs a parity-ledger row (TST-7) and the survivor named below.

### 2.1 Exact twins in the same file

| Delete | Survivor (still covers it) | Note |
|---|---|---|
| `api/endpoints/test_auth_comprehensive.py::test_failed_login_creates_audit_log` (line 628) | `...::test_login_wrong_password` (63) | file is in the `security` mutation selection |
| `eval/test_eval_report.py::test_an_allowlist_entry_for_an_existing_but_still_missing_baseline_is_not_double_flagged` (377) | `...::test_allowlisted_legacy_baseline_with_no_rows_passes` (356) | |
| `unit/test_csrf_and_docs_gating.py::test_matching_double_submit_token_is_accepted` (247) | `...::test_refresh_cookie_with_valid_double_submit_passes` (131) | |
| `unit/test_llm_provider_locality.py::test_force_floor_locked_and_local_still_masks` (139) | `...::test_vllm_is_unmasked` (48) | check the class fixture first: the names suggest a different setup |
| `unit/test_no_exception_echo_in_response_selftest.py::test_a_services_module_return_echo_would_be_flagged_by_the_walker` (318) | `...::test_return_path_echo_must_fire` (183) | |
| `unit/test_optional_current_user.py::test_an_active_account_is_not` (420) | `...::test_a_bearer_header_authenticates` (132) | file is in the `security` mutation selection |

Three of the six sit in a mutation-selected file. The selection names files, not test ids, so the
list stays valid; the mutation ratchet must be re-run in the wave that applies it.

### 2.2 Exact twins across files

| Delete | Survivor |
|---|---|
| `test_admin_security.py::test_user_role_cannot_access_admin_stats` (433) | `api/endpoints/test_auth_comprehensive.py::test_user_cannot_access_admin_stats` (241); both files are mutation-selected |
| `api/test_files_crud.py::test_delete_file_nonexistent_404` (431), `::test_delete_file_malformed_uuid_404` (466), and the cancel-other-user's-completed case | the three `test_cancel_*` tests in `api/test_files_cancel_upload.py` (121, 134) |
| `api/endpoints/test_user_settings_prefs_routes.py::test_route_requires_authentication` (39) | `api/endpoints/test_user_settings_routes.py::test_route_requires_authentication` (71) |
| `unit/test_chat_retrieval_failed.py::test_diagnostics_is_optional_and_a_failure_still_degrades_to_empty` (79) | `unit/test_chat_retrieval.py::test_retrieval_failure_degrades_to_no_context` (239) |
| `unit/test_lifecycle_denial_audit_records.py::test_change_password_endpoint_stays_reachable` | `unit/test_account_lifecycle.py` twin (both mutation-selected) |

Not listed although the hash matches: `test_committed_goldens_equal_the_nltk_oracle` in
`test_engine_lexical_goldens_current.py` and `test_engine_sentences_goldens_current.py` (they read
different golden files through `__file__`, which the hash does not see) and
`test_every_allowlist_entry_still_matches_a_site` (two single-source guards over different sites).

### 2.3 Tests of deleted code

The question the plan asked: of the files naming the removed Python engine, which test deleted
code. Result of the static pass: **none imports a module that is gone**. Every `from app...` import
and every `"app.x.y"` patch target in `backend/tests` resolves to an existing module and attribute
(AST check; the only unresolved names are `app_plan`, a test helper, and synthetic mutmut ids in
two mutation-report tests). One test pins an absence on purpose
(`test_neural_bootstrap_adopts_only.py:169`, `find_spec("app.services.search.model_downloader") is None`).

The engine-name census, by the definition "mentions `whisperx`, `faster-whisper`/`faster_whisper`,
`pyannote.audio`, `import torch`, `torchaudio`, `ctranslate2` or `speechbrain` in a `.py` file of
`backend/tests`": 48 test or helper files (the plan says 31 for its own, narrower definition; the
difference is the definition, and the table below is the full set so BE-1 can apply its own).

| Class | Files | Verdict |
|---|---|---|
| Negative guards that the package stays gone | `test_no_removed_ml_package.py`, `test_local_adapter_absent.py`, `test_no_module_level_torch_import.py`, `test_smoke_capability_probe.py`, `test_release_lite_engine_check.py`, `test_install_upgrade_scripts.py` (line 260) | Keep. They fail if the engine returns |
| Tests of repo tooling that still exists (the `scripts/wn_oracle` oracle and the benchmark harness name faster-whisper as the reference) | `test_wn_oracle_scripts.py`, `test_wn_baseline3.py`, `test_wn_hyp_files.py`, `test_wn_synth_fixtures.py`, `test_wn_regions.py`, `test_vad_source_regions.py`, `test_bench_engine_provenance.py`, `test_model_parity_harness.py`, `test_whisper_family_catalog.py`, `test_local_asr_catalog.py`, `test_engine_model_catalog_generated.py`, `test_unserved_local_models.py` | Keep. Names of a model family or a reference implementation, not an import of the package. `test_vad_source_regions.py` already records that the faster-whisper tests were removed with the pin |
| Tests of live code whose fixtures or docstrings mention the old pipeline | `test_speaker_assigner.py`, `test_segment_dedup.py`, `test_transcription_storage.py`, `test_transcription_finalize_cleanup.py`, `test_language_normalization.py`, `test_chat_prompting.py`, `test_chunking_scripts.py`, `test_dispatch.py`, `test_asr_factory.py`, `test_cloud_asr_unbuildable_fails_visibly.py`, `test_pyannote_provider.py`, `api/test_per_file_options.py`, `api/test_lite_settings_refusals.py`, `api/test_local_model_set_guard.py`, `api/test_language_filter_options.py`, `test_v496_migration_consistency.py`, `test_flower_worker_discovery.py` | Keep; **name only**. Rewording the docstring is a BE-1 or doc concern, not a deletion |
| Tooling-config tests that name the packages as strings | `test_tooling_config_paths.py`, `test_precommit_mypy_env_parity.py`, `test_dependency_diff.py`, `test_requirements_pinned.py`, `test_requirements_resolve_lib.py`, `test_notice_attribution.py`, `test_gate_host_venv_only_selection.py` | Keep |
| Tests that import the real package, in the host venv only | `test_speaker_bank_swap.py` (3 `host_venv_only` tests import `pyannote.audio` and run the fork's clustering), `test_cuda_device_guard.py` (imports `torch` when present) | **Review.** The gate image carries neither package, so these never run in the wave; only the host venv and CI run them. If the speaker-bank swap tool is retired with the Python engine, the 3 tests go with it (BE-1 to decide on the tool, then TST-3) |
| E2E | `e2e/test_full_pipeline_smoke.py`, `e2e/test_local_models.py` | Keep (names in docstrings and model ids) |

So the true "test of deleted code" list is **empty today**, and the engine rows that need a decision
are the three `host_venv_only` speaker-bank tests. BE-1's 60 app files are the larger question.

### 2.4 Skips and xfails that are really deletions

From the log: 133 skipped, 89 xfailed. Reasons of the 107 distinct `SKIPPED` lines: 38 search-quality
tests off by default (`RUN_SEARCH_QUALITY_TESTS`), 13 + 6 + 6 speech corpora and benchmark data not
mounted, 10 mock ASR/LLM overlay not running, 8 + 2 real Redis not reachable, 7 QMSum/AMI missing, 5
pinned ffmpeg missing, 4 each for playwright, `torch` and `nltk` missing from the test image. None
is an unconditional skip except:

- `test_search_quality.py:252` `pytest.mark.skip(reason="flaky, not fixed ...")` on one
  `TestSemanticQuality` case: the only unconditional skip the plan counts. Fix or delete (TST-3
  removes it; the case describes a real near-tie that needs a decision, not a rerun).
- `integration/test_boundary_regression.py:142` skip "no fixtures committed": a placeholder param that
  can never run until fixtures exist. Delete the param or commit the fixtures.
- The 89 xfails are not skips: strict `xfail` entries in `unit/test_route_has_a_caller.py` (routes
  with no SPA caller, each reason naming a lane that should wire or delete the route) and
  `unit/test_auth_config_has_readers.py` (inert config keys), plus 2 in `api/endpoints/test_comments.py`.
  They are a list of dead or unfinished API surface: hand to BE-1 and the FE lanes, not to TST-3.
  Deleting a route turns its xfail entry stale and `test_not_yet_verified_entries_are_real_routes`
  then fails, so the order is route first, entry second.
- `test_auth_comprehensive.py` still carries a 20-line comment block about placeholder classes that
  were removed (#431). Comment only; delete in the same commit as 2.1.

## 3. Merge list

Source: jscpd on `backend/tests` at the guard's own setting (`--min-tokens 100`, python): **99 exact
clones in 88 file pairs, 2,142 lines** (the baseline has 134 file entries because it counts each
side of a clone and other formats), plus the AST body hash with module constants *ignored*
(36 groups, 146 test functions that differ only by a constant or a fixture). A merge keeps every case
id (parametrize ids) or adds a ledger row. "Covered by" is the merged test itself.

| Family | Files | What merges | Redundant functions | Covered by |
|---|---|---|---|---|
| `test_vNNN_migration_consistency.py` | 92 files, 919 tests | `test_v374_migration_is_vendor_neutral` (22 copies), `test_detection_arm_returns_v388_or_later_on_current_schema` (53), `..._v480_or_later` (15), `..._v377_on_current_schema` (10), `test_the_revision_is_vendor_neutral` (3), `test_v453_revision_chain` (3), rerun and downgrade round trips (2 each) | 104 | One parametrized module over `REVISION`, cases named by revision. Keep each file's schema-specific tests (they differ). Ask `scripts/guards/check_migration_safety.py` and `test_alembic_chain.py` whether the merged module still sees every revision |
| `test_admin_*_routes.py` | 9 files | `test_a_plain_user_is_refused_on_every_route` (6 + 3 copies), `test_every_route_requires_authentication` (6 + 3), `test_a_plain_admin_is_refused_on_every_route` (4), `test_list_requires_authentication` (3) | 22 | One shared module parametrized over each file's route table (`tests/api/endpoints`) |
| `unit/test_guard_*` (api_boundary, query_bounds, sql_layer) | 3 files | `test_clean_tree_passes_with_empty_baseline`, `test_unparseable_file_fails_closed` | 4 | The `_guard_harness.py` module FX-0b added (`unit/tooling/`). New or moved guard tests belong in `unit/tooling/` (layout rule L4) |
| `*_query_plans.py` (privacy export, lifecycle, rights) | 3 files | `test_no_sequential_scan` | 2 | Parametrize over the statement set |
| Same-file and cross-file exact twins | see 2.1, 2.2 | | 52 | The survivors named there |
| jscpd pairs, largest first | 88 pairs of files | `unit/test_speaker_identity_provenance_writes.py` and `test_speaker_provenance_writes.py` (72 lines, 4 clones); `test_semantic_confidence_score_spaces_698.py` and `test_semantic_confidence_threshold.py` (58); `e2e/test_file_detail_transcript.py` and `e2e/test_settings_modal.py` (54); `test_admin_security.py` with itself (46); `test_chat_speaker_resolver.py` and `test_speakers_filter_picker.py` (40); `test_notification_quarantine.py` with `test_ws_event_file_wrapper.py` (39) and with `test_transcription_notifications_quarantine.py` (32); `test_org_context_background_imports.py` and `test_watch_import_dispatch_failure.py` (39); `test_chat_stream_keepalive.py` and `test_chat_trace_frames.py` (36); `test_cluster_inbox_query_shape.py` and `test_speakers_roster_query_shape.py` (36); `integration/test_digest_plane_opensearch.py` and `test_summary_plane_opensearch.py` (35); the full list of 88 pairs is reproduced by `frontend/node_modules/.bin/jscpd --min-tokens 100 --format python backend/tests` | 88 pairs | Shared fixture or helper module for the repeated setup; the tests stay, the setup moves. These are setup clones more than duplicate tests, so TST-4 should treat them as fixture work |

Not a merge, but TST-5's: the 25 `PLAN_SEED` modules (section 1) share one recipe and each copies the
template; the fix is in the fixture, with no test removed.

## 4. Allowlist and mutation baselines

### 4.1 `backend/tests/audit-allowlist.txt`

`python3 scripts/audit-tests.py backend/tests` exits clean: **60 entries** (201 lines with comments)
across 30 files, **0 `BACKLOG`**, 0 open findings. The auditor fails on a stale entry, so none is
stale and none can be dropped by deletion alone. Entries by category: `mock-only` 26,
`external-service-mock` 11, `sleep-sync` 9, `mock-heavy` 8, `failure-masking` 3, `negated-status` 3.
Every entry has a written reason; the ones that can go by **fixing the cause**:

| Entries | Count | How they go |
|---|---|---|
| `integration/test_orphaned_delivery_recovery_live.py::*::external-service-mock` (11) and `integration/test_live_archive_store_live.py::...::external-service-mock` (1) | 12 | The reason of each says the detector's "mock" is `route_redis_accessors(monkeypatch, client)` or a global repoint to a real throwaway container. Teach the detector that a patch whose value is a live-service client is a seam, not a mock, then delete the 12 lines (changes `scripts/audit_tests/`) |
| `integration/test_orphaned_delivery_recovery_live.py::broker::failure-masking` and `integration/test_celery_queue_depth_live.py::raw_client::failure-masking` | 2 | Both narrowed to one exception class and skip with a named reason. Convert to a fixture that fails when the stack is up and the service unreachable; then delete |
| `test_tenant_isolation.py::test_personal_file_read_surfaces_unaffected::negated-status` (3) | 3 | Reason says no single status is right, paired with `< 500`. Could become an allowed-set assertion naming the statuses; keep unless TST-4 finds the set |
| `mock-heavy` (8) | 8 | Each seven-to-eight-patch test constructs a whole task. Extract the shared "task collaborators" fixture (the `postprocess` and `rediarize` pairs share it) and the detector count falls |
| `mock-only` (26) and `sleep-sync` (9) | 35 | Accepted by design (assert on an outgoing call or an absence; the sleep is the stimulus). Keep; TST-4's "write why the pattern is right" step is already satisfied by the reasons |

No entry names a deleted symbol: all 30 files exist and none of the reasons cites the removed engine.
`test_hf_hub_offline.py` and `test_rediarize_pandas_diarize_result.py` were checked against their
subjects (`app/utils/hf_hub_offline.py` is called from `search` embeddings; `rediarize_task` and
`speaker_assigner` exist), so they stay.

### 4.2 `scripts/mutation-baselines.tsv`

10 modules: `spans` 10, `lockout` 1, `security` 17, `session` 5, `dependencies` 1, `password_policy`
3, `lockout_store` 3, `lifecycle_gates` 7, `lockout_admin` 0, `external_token` 0. Every module path in
`scripts/run-mutation-tests.sh` exists, every test file in its `MODULE_TESTS` exists, and the
selection is 64 distinct test files. Nothing can be removed now: the survivors are recorded
equivalent mutants (`spans`, `lockout`, `lockout_store`, `password_policy`, `session`,
`dependencies`) or measured floors; `lockout_admin` and `external_token` are already at 0 and stay as
ratchets. The useful output for TST-3 and TST-4 is the **protected set**: the 64 files below are not
to be deleted or merged without re-running the mutation ratchet in that wave (it needs a live stack and
is the coordinator's):

`api/endpoints/test_auth_comprehensive.py`, `api/test_auth_endpoints.py`, `api/test_proxy_auth_endpoint.py`,
`redaction/test_{apply_redactions,apply_redactions_mutants,non_ascii_masking,span_merge_boundaries,strict_and_shifted_word_offsets,word_offset_alignment}.py`,
`test_{admin_security,cloud_seams,fedramp_compliance,fedramp_controls,fips_140_3}.py`,
`unit/auth_dependencies/*` (5 files), and 45 `unit/test_*` files for lockout, password policy,
session, tokens, MFA, lifecycle and proxy identity (the exact list is the `MODULE_TESTS` array of
`scripts/run-mutation-tests.sh`).

## 5. Skip sites (TST-7 baseline, for reference)

`scripts/guards/baselines/test_skips.txt` holds 390 lines: 353 for `backend/tests`, 36 for
`engine/crates`, 1 for `tools/engine-spikes`. The log's 107 `SKIPPED` lines are the conditional
ones that fired in the wave, which is the floor the baseline can fall to once the data and overlays
the skips wait for are present.

## 6. Hand-off to the next lanes

| Lane | Input from this note |
|---|---|
| TST-3 | Sections 2.1, 2.2 and the `test_search_quality.py:252` and `test_boundary_regression.py:142` skips. The engine-name table has no deletion except possibly the 3 `host_venv_only` speaker-bank tests (BE-1's decision) |
| TST-4 | Section 3 families, in order of return: migration-consistency (104), admin routes (22), guard harness (4), the 88 jscpd pairs as fixture work; section 4.1 fix list |
| TST-5 | Section 1: the plan-seed queue (45 timeouts, 3 dropped-template failures), the 24x collection cost, the stub-signature drift list |
| BE-1 | Section 2.3 engine table, the 89 xfail routes and keys |
| Wave | Re-run of the mutation ratchet after any change to the protected set; a `--cov-context=test` run if the subset analysis is still wanted |

## Method, so the numbers can be reproduced

- Counts: `cd backend && ../backend/venv/bin/python -m pytest --collect-only -qq -n 0 -m "" tests`.
- Clones: `frontend/node_modules/.bin/jscpd --min-tokens 100 --format python --reporters json backend/tests`.
- Exact twins: hash of each `test_*` function's AST (body without docstring, decorators, arguments,
  and the AST of each module-level assignment, function, class or import it names), groups of size
  two or more. A scratch script, not committed: it is a one-time measurement for this note.
- Dead imports: AST walk over `backend/tests` for `app.*` imports and `"app.x.y"` string targets,
  checked against the module and attribute set of `backend/app`.
- Failures and timings: `w-pre/integration-tests.log`, sections "Unit/API suite" and "Integration-marked tests".
