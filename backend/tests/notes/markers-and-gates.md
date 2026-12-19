# Test markers, skip ceilings, CUDA guards and env gates

- **A test that cannot run here is DESELECTED by marker, never left to skip.** A skip inflates
  the phase's skip total toward `run-integration-tests.sh`'s ceiling, and once the phase trips
  that ceiling it reports NOT MEASURED — so a permanently-skipping test does not merely prove
  nothing itself, it buries the skips that mean something. Three markers exist for this:

- **`multi_gpu`** — needs a multi-*worker* GPU topology (`--gpu-scale`, i.e. a
  running `celery-worker-gpu-scaled`), **not merely a second
  card**. The gate DETECTS that topology and selects these back in when it is up, so this
  hides no coverage on a host that can run them — which matters, because root `CLAUDE.md` is
  explicit that GPU 2 is usable and that treating this host as single-GPU is a documented cost.
  Its tests live in `test_gpu_scale_smoke_live`. (The engine's own live check,
  `test_engine_live.py`, is `integration`/`gpu` only: the engine is in every stack.)
- **`opt_in_gate`** — expensive or deployment-scoped, behind its own `RUN_*` variable
  (`RUN_INDEX_AUDIT`). The env gate inside the test is still the authority on whether the
  work happens; the marker only stops an opt-in-by-design test from being counted.
- **`host_venv_only`** — needs a package the gate image deliberately lacks (transformers,
  pyannote.audio, and `requirements-eval.txt`'s metric packages, a licence boundary). The
  container gate deselects it in the unit, integration and GPU phases. Skip on the missing
  package INSIDE the test (an autouse fixture is fine), never with a module-level
  `pytest.importorskip`: that fires at collection, before `-m` deselects anything, and is how
  `test_rag_eval_harness`, `test_eval_metrics` and `test_eval_answer_text` put three skips into
  the integration phase's ceiling of 0 (`unit/tooling/test_gate_host_venv_only_selection.py`).

**Integration phase lanes (I1).** `run-integration-tests.sh` runs `INTEGRATION_SELF_CONTAINED`
(throwaway-container modules listed in `tests/integration/self_contained.txt`, `-n 4 --dist
loadfile`) concurrently with the serial live-stack lane, whose `--ignore`s are derived from that
list. A new integration module is serial by default; list it only if it touches no live service. Guards: `test_integration_split_is_a_partition.py` and
`test_self_contained_integration_modules_touch_no_live_stack.py`. Never list
`test_fusion_strategy_switch`, `test_redaction_pipeline`, `test_lite_mode_mocked_providers`,
`test_keyword_search_latency_opensearch`.

⚠️ **Worked example (2026-09-12): adding ONE new integration test tripped this.**
`test_chat_cache_share_revocation` needs a real, password-protected, in-network-only Redis
(the cache under test IS Redis) — unsatisfiable from a bare host run of the gate. Adding it
took the **Integration-marked tests** phase's skip count from 7 to 8, past
`INTEGRATION_SKIP_CEILING` (see `run-integration-tests.sh`), and the whole phase reported
`NOT MEASURED` — not "one more
skip", the entire phase's result became unusable. The fix was `pytest.mark.opt_in_gate`
(visibly deselected, not silently skipped), **not raising the ceiling**. The reason this
matters beyond the one test: a permanently-skipping test doesn't just fail to prove anything
itself — it consumes ceiling headroom, so it buries whatever OTHER skips in that phase would
have meant something. Raising the ceiling to "make room" reopens exactly that hole for the
next unrelated skip.

**Redis per phase.** The gate's `stack-redis-env` block resolves the compose project's Redis
host port and password (from the stack's own containers) and hands `REDIS_HOST`/`REDIS_PORT`/
`REDIS_PASSWORD` to the **integration, GPU and e2e smoke** phases; you no longer export them by
hand. A variable you DID export wins on its own and only the missing ones are resolved, so a
shell that exported just `REDIS_PORT` for a `--fresh` stack still gets the password (the e2e
phase used to get neither, and its fixtures hit `AuthenticationError`). The unit and FIPS
phases run under `UNIT_ENV`, which UNSETS all of them even if your shell exported them: they
flip about ten memory-path unit tests onto the Redis path and fail them. Separately,
`tests/unit/conftest.py` clears `STACK_POINTER_VARS` (`COMPOSE_*`, `REDIS_*`,
`CELERY_BROKER_URL`) for every unit test, so a test that builds `Settings(...)` or runs an
`opentr.sh` snippet sees the same environment in your shell as in CI. A bare
`pytest tests/integration` outside the gate still needs the three variables set yourself.

**Why the ceiling is 0** (it was 7 until 2026-10-30): the seven were 4 skips in
`test_fusion_strategy_switch.py` and 3 in `test_rag_eval_harness.py`, tests that asserted on
whatever corpus the target deployment held. On a fresh isolated stack it was really 13, because
the 4 hybrid completeness tests also skipped (nothing set an ML Commons model id). All three
now own their data: the fusion test seeds a throwaway index, the rag-eval test injects a
QMSum-format fixture (`fixtures/qmsum_corpus.py`) and `purge_injected`s it, and the four hybrid
modules embed their corpus and queries with the app's own provider (the engine) through
`fixtures/search_embedder.py`, failing with the reason when the engine does not answer. A skip
in this phase therefore means a precondition broke (missing overlay), and the phase reports NOT
MEASURED; never raise the ceiling to make room.

- Registered (pyproject): `slow`, `unit`, `pki`, `e2e`, `integration`, `gpu`, `models`,
  `ddl_exclusive`, `multi_gpu`, `overlay_gated`, `host_venv_only`, `opt_in_gate`. `addopts` =
  `-n auto --dist loadgroup --tb=short -q --strict-markers --durations=25 --timeout=300 -m 'not integration and not gpu'`;
  `norecursedirs=["tests/e2e"]`. **`--strict-markers` makes an unregistered marker a collection
  error** — register any new marker in `[tool.pytest.ini_options] markers` or collection fails.
  (The e2e markers live in `tests/e2e/pytest.ini`, which is a separate rootdir config.)
- **No module-level `import torch` under `tests/unit` or `tests/api`** (U2): import it inside the
  test or fixture that uses it, never `pytest.importorskip`. Every collecting xdist worker pays
  torch's import time and memory otherwise. `test_no_module_level_torch_import.py` is the AST
  guard; `tests/integration` and `tests/onnx` are exempt (real GPU/model modules).
- **CI shards the suite (issue #1099).** `.github/workflows/pre-commit.yml` runs `tests/` as
  `--splits 8 --group N` (pytest-split, `duration_based_chunks`, balanced by the committed
  `backend/tests/.test_durations`); a stale file unbalances legs but never drops a test.
  `shard_manifest.py` (`-p tests.shard_manifest`, needs `python -m pytest` so `backend/` is on
  `sys.path`) records each leg's selected ids and `scripts/guards/check_shard_coverage.py`
  proves legs are disjoint and complete against one unsplit collection. `test_ci_sharding.py`
  pins it. Per-leg coverage is NOT enforced (`--cov-fail-under=0`); the pyproject floor applies to
  the merged data in the `Backend Tests (pytest)` aggregate job. Refresh recipe:
  `docs-site/docs/developer-guide/testing.md`.
- **CUDA device guard (issue #719).** `conftest.py`'s `pytest_configure` asks pytest's own
  `Expression` parser whether the active `-m` selection can ever satisfy `gpu` (satisfiability,
  not a `"gpu" in markexpr` substring check — the default expression `not integration and not
  gpu` CONTAINS that substring and must still leave the guard ON). When it cannot, it sets
  `CUDA_VISIBLE_DEVICES=-1` before any worker imports torch, so `torch.cuda.is_available()`
  reads `False` for the whole run. `-m gpu` and `-m integration` (two files carry both markers)
  keep real device access. A `gpu`-marked test that somehow runs under the guard **ERRORS**
  (`pytest.fail`, message contains `cuda-device-guard`) rather than skipping on "CUDA not
  available" — a skip there would look like a pass. Escape hatch: `OT_TEST_CUDA_VISIBLE_DEVICES`
  (`=1` sets it and bypasses the marker check, `=all` leaves the ambient value alone, `=""` is an
  explicit blind). An ambient `CUDA_VISIBLE_DEVICES` in the shell does **not** release the guard —
  the block deliberately does not use `os.environ.setdefault`. Tests: `unit/tooling/test_cuda_device_guard.py`.
- **CUDA order is not nvidia-smi order on this host.** CUDA defaults to `FASTEST_FIRST`, so
  `CUDA_VISIBLE_DEVICES=1` without `CUDA_DEVICE_ORDER=PCI_BUS_ID` is the A6000 at 84:00
  (nvidia-smi 2), not the 3080 Ti (incident 2026-12-05). `conftest.py` forces `PCI_BUS_ID` on
  every path, the escape hatch's included; every host-side script that sets
  `CUDA_VISIBLE_DEVICES` must set it too (`unit/tooling/test_cuda_device_order_guard.py`). The engine's
  own guard rests on the card's PCI bus id and UUID, not on the index: `engine/README.md`.
- `@pytest.mark.models` = needs real model weights in this process (embedding/diarization
  suites). The redaction detectors are no longer among them: they run in the engine, the unit
  suites use `fixtures/fake_text_engine.py`, and the real-engine check is
  `integration/test_redaction_engine_live.py`.
- Module-level `skipif` env gates → suite. ⚠️ **The seven security-suite gates that used to
  head this list are GONE** (`RUN_PKI_TESTS`, `RUN_MFA_TESTS`, `RUN_LLM_TESTS`,
  `RUN_FEDRAMP_TESTS`, `RUN_FIPS_TESTS`, `RUN_AUTH_CONFIG_TESTS`, `RUN_ADVANCED_ADMIN_TESTS`).
  All eight files run by DEFAULT now, and each still *mentions* its dead variable in a header
  comment — which is exactly what let a substring-matching guard pass over a mechanism that no
  longer existed. **Grep for `gate_enabled("<VAR>")`, never for the bare name**, and see
  `unit/tooling/test_gate_run_env_vars_are_live.py`. Verified 2026-09-07: those seven have **zero**
  `gate_enabled` call sites in `backend/tests`. What remains live:
  `RUN_SEARCH_QUALITY_TESTS`→`test_search_quality` (plus two tests in `e2e/test_search.py`; self-seeding — injects
  its own 6-meeting corpus via `app/scripts/corpus_injection` through a throwaway `searchqual-`
  user, see `tests/fixtures/search_corpus.py`; still deliberately never in CI, since CI forces
  `SKIP_OPENSEARCH=True`), `RUN_SCHEMA_DRIFT_TESTS`→`unit/test_schema_drift` (needs the live
  migrated DB; now its own phase in `run-integration-tests.sh` — it was previously set only by
  the release pipeline's `warn`-severity `schema-drift` criterion, so it never ran pre-merge),
  `RUN_AUTH_E2E`→`e2e/test_ldap_oidc` + LDAP half of
  `e2e/test_auth_buttons`, `RUN_PKI_E2E`→`e2e/test_pki`, `RUN_INDEX_AUDIT`→
  `integration/test_speaker_label_index_drift`.
- **MinIO/OpenSearch tests auto-enable by TCP probe.** Root conftest `_service_reachable`
  (0.3 s) `setdefault`s `SKIP_S3` from `localhost:5178` and `SKIP_OPENSEARCH` from
  `localhost:5180` (or whatever `MINIO_PORT` / `OPENSEARCH_PORT` you exported), then points the clients at those host ports; an explicit shell value wins.
  Stack down → those suites **skip silently**, so a green local run proves less than it looks.
