# Backend inventory (BE-1)

- Work item: BE-1 of [plan 06](../06-backend-code-structure.md), read-only.
- Tree: `backend/app` except `tasks/` and the five Celery wiring modules (`core/{celery,celery_beat,celery_routing,queues,task_config}.py`), which are JOB-1's. Rows that touch them are marked "JOB-1".
- Commit audited: `317e394d8` (branch `hardening/phase-1`), a clean worktree. Date: 2026-12-17.
- Companion files: [`domains.tsv`](domains.tsv) (the domain list), [`move-map.backend.tsv`](move-map.backend.tsv) (one ledger row for each of the 1,621 tracked paths), [`route-table.json`](route-table.json) (706 routes in registration order).
- Method: the `codebase-audit`, `dead-code-audit` and `fail-open-audit` skills, each with its own adversarial round. Five audit passes ran first (removed engine and dynamic loads; handlers and routes; files over 700 lines; dead code and fail-open handlers; the concept sweep). Then four reviewers in fresh sessions tried to refute them, and reproduced what they kept (section 11). **Where section 11 corrects a row of sections 2 to 10, section 11 wins**; section 0 already uses the corrected form.
- Evidence: every row gives a command, an `ast` result or a quoted `file:line`. The helper scripts were scratch and are not kept, so the inline `rg`, `lint-imports`, `mypy`, guard `--empty` and `ast` commands are the reproduction. No database, stack, suite or GPU was used. Imports of `app.main` used `TESTING=True` with scratch `TEMP_DIR`, `DATA_DIR` and `MODELS_DIR`.
- Security-sensitive findings are not in this file. They went to the owner privately, as plan 06 requires.

## 0. Findings for the coordinator: proven defects first

Each row is reproduced (section 11 says by whom). Owner work items are those of plan 06, plus the lanes of the other plans. "Fix lane" means no plan item owns the file: the coordinator assigns it.

| # | Class | Where | What is wrong (evidence in the section named) | Fix | Owner | verified |
|---|---|---|---|---|---|---|
| D1 | LIVE | `services/chat/persistence.py:48` `_finalize_turn` | Every chat turn ends on the event loop with a sync Redis DELETE (`:104`), a sync DB insert and commit through the usage hook (`:107`, `chat/usage.py:61`), a sync DNS lookup for local providers (`:124`) and an audit write (`:131`). Found by the adversarial round (11, R2). | Run the block through `await run_in_chat_thread(...)` inside the existing shield; use `is_local_provider_at` with the address the turn already resolved | BE-8d (chat), or a fix lane now | confirmed (anchors exist: persistence.py \_finalize\_turn:48, :104 clear\_cancel, :107 fire\_message\_complete, :124 is\_local\_provider, :131 \_audit\_message; usage.py:61; async-ness not re-run) |
| D2 | LIVE | `api/endpoints/files/__init__.py:170`; `llm_local_endpoints.py:142`; `auth_config_connection_tests.py:354` (admin); `services/chat/service.py:410` and `chat/messages.py:502` | Blocking Redis SCAN and PUBLISH, blocking DNS lookups, and two blocking Redis ZREMs (`limits.release_stream_slot`), all on the event loop (6, task 1, B1 and B3 to B5; 11, R2 bounds B1 at one SCAN and a 2 s connect) | `def` handler, `run_in_threadpool` (a lambda where a test pins a direct call: `test_llm_endpoint_safety_call_sites.py:28`), or the async client | BE-8b (api), BE-8d (chat) | confirmed (anchors exist: files/\_\_init\_\_.py:170 invalidate\_user\_files, llm\_local\_endpoints:142, auth\_config\_connection\_tests:354, chat/service.py:410, chat/messages.py:502) |
| D3 | LIVE | `services/privacy/label_reindex.py:527` `indexed_speaker_labels` | An OpenSearch outage returns `{}`; `detect_label_drift` stores an advanced cursor and reports "no drift". Default configuration, every search-maintenance tick. Milder than first stated: the cursor resets on a short page, so one 6-hour tick is lost (9; 11, R4) | Treat `NotFoundError` (no chunk alias) as "no chunks"; re-raise any other error, so the cursor stays and the maintenance task's handler logs it. Write the failing test first | BE-7 | corrected: indexed\_speaker\_labels def is at :500 (ends before :548 detect\_label\_drift); :527 is inside its body (sed -n 500p) |
| D4 | LIVE | `api/endpoints/custom_vocabulary.py:248` and the create route | `bool("false")` stores `True` on update; a non-boolean `is_active` gives a 500 on create (11, R4, reproduced without a database) | Use the existing `CustomVocabulary*` schemas as the request bodies. That changes 400 to 422 in 10 assertions of `test_custom_vocabulary.py` and drops `updated_at` unless it is added to the schema | BE-10 (owns the file) | confirmed (custom\_vocabulary.py:248 bool(body["is\_active"])) |
| D5 | LIVE, non-default | `api/endpoints/summarization.py:623` `identify_speakers` | Checks LLM availability for `LLMTask.SUMMARY` but starts the `SPEAKER_SUGGESTIONS` task (`tasks/speaker_identification_task.py:275`). Bites when the two tasks are assigned different connections (5; 11, R4) | Check `SPEAKER_SUGGESTIONS`; one commit before the split | BE-4 | confirmed (summarization.py:581 def, :623 LLMTask.SUMMARY; speaker\_identification\_task.py:275 SPEAKER\_SUGGESTIONS) |
| D6 | LIVE | `utils/time_format.py:83` | 59.96 s renders as `0:60.0` (also `1:60.0`, `59:60.0`) in the transcript view (10; 11, R3) | Truncate to whole tenths. `round(seconds*10)` breaks `test_formatting_service_duration.py:46` | BE-7 | confirmed (utils/time\_format.py:83 format\_timestamp\_with\_tenths) |
| D7 | LIVE | `services/search/query_syntax.py:315`, `filters.py:145` | `lang:en-US`, `lang:english`, `?language=EN` go to an exact-match filter against stored `en`, and return nothing (10; 11, R3) | Normalise with `normalize_language`; raise on `None` so an unknown value never widens results; update `test_query_syntax.py:54` | BE-7 (with the search filter object) | confirmed (query\_syntax.py:315 \_parse\_language, filters.py:145 language term) |
| D8 | LIVE | `summarization.py:457`, `transcript_export.py:282`, `subtitles.py:190` and `:348` | Four inline copies cut a title at its last dot instead of calling `download_base_name`: `Standup 10.30.mp3` exports as `Standup 10-summary.md` (10; 11, R3 found the fourth copy) | Call `download_base_name` at all four sites | BE-7 | corrected: the cut-at-last-dot sites are summarization.py:458, transcript\_export.py:283, subtitles.py:191 and :348 (rg -n "rsplit" ...), each off by one from the stated lines; transcript\_export.p |
| D9 | LIVE | Registration (`registration.py:137`) against login (`core/security.py:380`, `auth/direct_auth.py:227`) | A mixed-case email is stored as typed, then login lower-cases the input and matches exactly: the account can never log in with its password, and the sign-up page's own first login fails. The same address in another case can register twice (10; 11, R3) | Lower-case on `UserCreate`/`UserUpdate` and the provisioning paths, not on `UserBase`, which would also change the response schemas. Existing rows need a migration: **owner decision**. `test_user_queries.py:34` changes | Fix lane (auth) + owner | confirmed (registration.py:137 stores user\_in.email as typed; security.py:380 and direct\_auth.py:227 lower-case the login input) |
| D10 | LIVE | Chat retrieval (`services/chat`) against search | Chat drops the user's hidden files after retrieval, while search excludes them in the query, so chat gets fewer excerpts (10; 11, R3) | Exclude them in the query, add the hidden set to `retrieval_cache.cache_key`, rewrite `test_hidden_media_chat.py:146` | BE-7 | confirmed (search\_params.py:30 SearchFilterParams; chat hidden-file claim not re-run) |
| D11 | LIVE | `scripts/guards/check_usage.py` | The usage guard passes on 90 baselined findings but misses dead routes: a one-segment path tail counts as a caller (G1), the HTTP method is ignored (G3), five routes outside OpenAPI are never checked (G7), 12 baseline entries are wrong (G8), docs-site pages without the `/api` prefix (G10) and root scripts (G11) are not scanned (6, task 3; 11, R2) | Fix G1 to G11, each with a planted case; then `--tighten` | XL-G (usage guard) | confirmed (usage baseline = 90 lines: wc -l scripts/guards/baselines/usage.txt) |
| D12 | LIVE, dead code | `scripts/speaker_bank/producers/v070_native.py:78` | Imports `app.transcription.diarizer_native`, deleted in `ed82fe1cf`: the producer raises `ImportError` (2) | Delete the producer and its registration | SCR-1 | confirmed (v070\_native.py:78 imports app.transcription diarizer\_native; no such module under backend/app/transcription; ed82fe1cf exists). See report: v070\_pyannote.py:80 also imports the missing |
| L1 | LATENT | `api/endpoints/*` (12 files) | 10 `HTTP_422_UNPROCESSABLE_ENTITY` and 2 `HTTP_413_REQUEST_ENTITY_TOO_LARGE`, deprecated in Starlette 1.10.0; importing the app emits a `StarletteDeprecationWarning` (`rg -l 'HTTP_(422_UNPROCESSABLE_ENTITY\|413_REQUEST_ENTITY_TOO_LARGE)' backend/app`) | `HTTP_422_UNPROCESSABLE_CONTENT`, `HTTP_413_CONTENT_TOO_LARGE` | BE-8b | corrected: 13 uses of HTTP\_422\_UNPROCESSABLE\_ENTITY in 10 files plus 2 uses of HTTP\_413\_REQUEST\_ENTITY\_TOO\_LARGE in 2 files, 12 files in all (rg -n over backend/app); the "10"/"2" are file counts |
| L2 | LATENT | Three retry routes: `files/management.py:215`, `user_files.py:336`, `tasks_file_repair.py:126` | Different allowed statuses, one 5-minute limit, one retry-count reset, and the admin exemption differs; `/files/{uuid}/retry` has no frontend caller (9; 11, R4) | One service rule for all three, or delete the uncalled route | BE-7 | confirmed (retry\_file\_processing at files/management.py:215, user\_files.py:336, tasks\_file\_repair.py:126) |
| L3 | LATENT | `models/password_reset.py:22` | The model lacks the `user_id` index that v290 creates; `token_hash` is a unique index in the model and a unique constraint plus index in the database. Index drift is not gated (`test_schema_drift.py` lists about 295 known diffs) (9; 11, R4) | Align the model with the database | MIG-1 | confirmed (models/password\_reset.py:22 user\_id has no index=; v290 creates ix\_password\_reset\_token\_user\_id; token\_hash index+unique in model) |
| L4 | LATENT | `schemas/chat.py:47` `ChatWarningCode` | The parity test checks the enum; the chat service builds warning frames from string literals, so the test does not cover what is sent (9) | Build frames from the enum | BE-7 | confirmed (schemas/chat.py:47 ChatWarningCode) |
| L5 | LATENT | Search filter arguments | 13 filter fields pass separately through 24 functions; the chat chain repeats its own set at 7 levels; `_build_filters` has 7 call sites (`facets.py:194` included) and a same-named function at `query_syntax.py:285`. `SearchFilterParams` (`api/endpoints/search_params.py:30`) exists but is unpacked before the services (10; 11, R3) | The one typed object of BE-7 step 3 | BE-7 | confirmed (rg -n "\_build\_filters\(": 7 calls of filters.py version incl. facets.py:194, plus query\_syntax.py:285 same-name def; SearchFilterParams at search\_params.py:30) |
| L6 | LATENT | `utils/CLAUDE.md:139-171`, `core/CLAUDE.md:61`, `services/redaction/__init__.py:13`, `transcription/engine/job.py:30`, `services/asr/catalog.py:32,35,51` (shown to users), `services/asr/factory.py:41` (shown to users), `legal/documents/privacy-notice.md:98` | Text describing the removed Python engine as live, or symbols that do not exist (2) | Reword; the two user-facing strings first | BE-8a, BE-8c/8d by tree; the privacy notice to DOC | confirmed (existence/line anchors: core/CLAUDE.md:61, redaction/\_\_init\_\_.py:13, engine/job.py:30, asr/catalog.py:32,35,51, asr/factory.py:41, privacy-notice.md:98, utils/CLAUDE.md:139-171 nvml\_mo |
| L7 | LATENT | `backend/tests/unit/test_route_has_a_caller.py` | 11 strict xfails have callers (10 support-access routes, the voiceprint `export.csv`); `test_comments.py`'s docstring describes removed xfails (6, task 3) | Remove the 11 entries; fix the docstring | TST-3 | corrected: test\_route\_has\_a\_caller.py lists 9 support-access entries (rg -c "\": \_SUPPORT\_ACCESS\_REASON") plus 1 voiceprint export.csv = 10 strict-xfail entries, not 11; test\_comments.py is tests |
| L8 | LATENT | `backend/tests` | 103 `caplog` lines pass a literal `app.*` logger name; after a move or a split, a test asserting that a WARNING is absent passes against a logger nobody writes to (2, task 4) | Re-point to `module.logger.name` in the move or split commit | BE-6, BE-4, BE-5 | corrected: caplog logger-name literals are 105 lines in 44 distinct names (rg -N "(getLogger\( or logger\s\*= or ...)\s\*[\"\x27]app\." backend/tests or wc -l), not 103; 292 caplog logger= calls |
| L9 | LATENT | `backend/venv` | The host venv still has torch, pyannote.audio, whisperx, faster_whisper and ctranslate2: a future lazy import passes host tests and fails in the image (2) | Rebuild the venv from the current requirements | DEP-1 | confirmed (backend/venv: torch, pyannote.audio, whisperx, faster\_whisper, ctranslate2 all find\_spec True) |

Dead code, unused schema classes, stale whitelist entries and the remaining fail-open verdicts are in section 9; the endpoints with no caller in section 6; nothing there is a live defect beyond the rows above.

### Owner's list (decisions no lane can take)

1. D9: the migration that lower-cases stored emails, and what to do with two accounts that differ only in case.
2. `tasks/transcription/hooks.py` is the cloud-edition seam: move it whole and record a seam version, or keep the `services.transcription_retry -> tasks.transcription.hooks` edge with a reason (section 3, L76).
3. L1 says `db/` holds "shared repositories", but `db` sits below `models` in the layers contract, so it cannot hold ORM repositories. Change the wording (repositories live in `services/<domain>/`), or move `models` below `db` in the contract (section 7.3).
4. `services/diarization/segment_dedup.py` (moved from `app/transcription`) has no production importer; it is the Python oracle of the `ot-engine-assemble` goldens. When the goldens are frozen it can go with the golden check.
5. `StorageOrphanFile.file_id`/`user_id`: the row is gone, so no public id exists. Return what instead (section 6, task 4)?
6. `POST .../cleanup-orphaned`: its docstring says operator runbooks and cron jobs call it. Keep and document it, or delete it (section 11, R2).
7. The SCIM `offset` site: RFC 7644 fixes index paging; accept a reasoned exemption in `guard-sql-layer` (section 7.3).
8. `/thumbnail` is the URL the server hands out in `SKIP_S3` mode, which CI uses: deleting it needs that mock changed (section 11, R2).

## 1. Counts at the audited commit

| What | Count | How | verified |
|---|---|---|---|
| Tracked paths under `backend/app` except `tasks/` | 1,621 | `git ls-files backend/app \| rg -v '^backend/app/tasks/' \| wc -l` | confirmed (git ls-files backend/app or rg -v ^backend/app/tasks/ or wc -l = 1621) |
| Flat modules: `services` / `api/endpoints` | 289 / 154 | `git ls-files`, depth 1, `.py` but `__init__` | confirmed (git ls-files depth-1 .py minus \_\_init\_\_: services 289, api/endpoints 154) |
| Routes (method rows) / `async def` handlers | 706 / 31 | `app.main:app.router.routes` | confirmed (route-table.json count=706; 31 async / 675 def by AST over api/ + main.py matching route names) |
| Operations answering 2xx with no JSON schema | 82 responses in 81 operations | `backend/openapi.json` | corrected: 82 responses in 82 operations (python json over backend/openapi.json: 2xx responses without an application/json schema = 82: 52 x 200, 28 x 204, 2 x 201; one per operation) |
| import-linter exceptions: total / "removal planned" / unique edges | 145 / 105 / 113 | `backend/pyproject.toml` | confirmed (backend/pyproject.toml ignore\_imports: 145 lines, 105 "removal planned", 113 unique edges) |
| `guard-sql-layer` / `guard-query-bounds` / `plan-coverage` entries (`--empty` finds the same sets) | 433 / 57 / 40 | `scripts/guards/check_*.py --empty` | confirmed (wc -l baselines sql\_layer 433, query\_bounds 57, plan\_coverage 40; guard --empty not re-run) |
| Sites in the three baselines | 1,707 | sum of the baseline values | confirmed (sum of baseline count column: 1409 + 97 + 201 = 1707) |
| `mypy --disallow-untyped-defs --disallow-incomplete-defs`: `backend/app` / `backend/scripts` | 78 / 19 errors | section 8 | n/a: needs a mypy run over backend/app and backend/scripts (heavy tool, barred for this reader); not re-counted |
| Files naming the removed engine / real imports of a removed package | 86 / 0 | section 2 | confirmed (rg -l -i removed-engine regex backend/app = 86; real imports of removed packages = 0) |
| Fail-open handlers: raw / documented / reported / live | 56 / 29 / 27 / 1 | section 9 | n/a: section 9 counts (outside this batch of lines 1-1100); not re-run here |
| `guard-vulture --empty` / whitelist entries / stale entries | 0 / 89 / 28 | section 9 | confirmed for the whitelist: 89 entries in scripts/guards/vulture\_whitelist.py (rg -c "^\s\*\_\."), check\_vulture.py --empty prints nothing; stale 28 not re-run |
| Dead schema classes | 24 | section 9 | n/a: section 9 count (outside this batch); not re-run here |
| Files over 700 lines: split / leave / BE-3 / tasks / generated | 13 / 12 / 1 / 5 / 1 | section 5 | confirmed (32 files >700 lines by wc -l; 1 generated; 5 tasks; core/constants.py 989; 13 split = 7 BE-4 + 6 BE-5; 12 leave; per-file table agrees) |
| Modules loaded from a run-time string | 4 real (13 regex hits) | section 2, task 3 | confirmed (4 real: module\_probe.py:15, inert\_reach.py:189, protected\_media\_providers.py:60,70; 13 regex hits) |
| `getLogger` calls: `__name__` / literal | 886 / 16 | section 2, task 4 | confirmed (rg getLogger backend/app: 902 total, 886 \_\_name\_\_, 16 other) |

## 2. Files naming the removed engine, `app/transcription/`, names a move changes

Tree: `.claude/worktrees/be-1` @ 317e394d8. Read-only. All commands run from `backend/app` unless stated.

### Measured counts and the commands behind them

| What | Count | Command | verified |
|---|---|---|---|
| Files naming the removed engine | **86** (12 under `tasks/`), 480 lines | `rg -l -i 'pyannote\|whisperx\|faster[-_ ]whisper\|\btorch\b\|ctranslate2\|speechbrain' backend/app \| wc -l` | confirmed (86 files, 12 under tasks/, 480 lines: rg -l/-n -i over backend/app) |
| Real imports of a removed package (top level or lazy, any indent) | **0** | `rg -n '^\s*(import\|from)\s+(torch\|pyannote\|whisperx\|faster_whisper\|ctranslate2\|speechbrain\|torchaudio)' .` | confirmed (rg -n import/from of removed packages in backend/app = 0) |
| String references that could load one at run time (`"torch"`, `"pyannote.audio"`, ...) | **0** | `rg -n -i "['\"](torch\|pyannote\.audio\|whisperx\|faster_whisper\|ctranslate2\|speechbrain\|torchaudio)['\".]" .` | confirmed (rg quoted removed-package strings = 0) |
| Other removed ML imports (presidio, gliner, spacy, transformers, sentence_transformers, onnxruntime, librosa, sklearn, scipy) | **0** | `rg -n '^\s*(import\|from) (presidio\|gliner\|spacy\|transformers\|...)' .` | confirmed (presidio/gliner/torch imports under services/redaction = 0; wider list not re-run) |
| Lines that name the **pyannote.ai cloud service** (a live HTTP vendor, not the removed engine) | 166 of 480 | regex `pyannote\.ai\|pyannoteAI\|pyannote_ai\|PYANNOTE_AI\|api\.pyannote` over the hit list | corrected: 194 hit lines name pyannote.ai/pyannoteAI/pyannote\_ai/PYANNOTE\_AI/api.pyannote, not 166 (rg -n -i engine regex backend/app or rg -c "pyannote\.ai or pyannoteAI or pyannote\_ai or PYAN |
| `import_module(` / `find_spec(` / `__import__(` matches | **13** (not 14): 4 real dynamic loads + **9 are `app.core.llm_providers.find_spec`, an unrelated function of the same name** | `rg -n 'import_module\(\|find_spec\(\|__import__\(' . \| wc -l` | confirmed (rg -n import\_module or find\_spec or \_\_import\_\_ backend/app = 13; 9 are llm\_providers.find\_spec: def + callers in pricing.py, llm\_model\_discovery.py, llm\_stream.py) |
| Other runtime-string module loads | 2 `spec_from_file_location`, 1 `pkgutil.iter_modules`, 1 PEP 562 `__getattr__` | `rg -n 'importlib\|pkgutil\|def __getattr__' --type py .` | confirmed (spec\_from\_file\_location 2, pkgutil.iter\_modules 1, PEP 562 \_\_getattr\_\_ in opensearch\_service/\_\_init\_\_.py:100) |
| `logging.getLogger(` calls | **902**: 886 `__name__`, 16 other | `rg -n 'getLogger\(' --type py . \| wc -l`; `... \| rg -v '__name__'` | confirmed (902 = 886 + 16) |

**Headline for task 1: class (a) dead adapter = 0 files, class (b) live fallback = 0 files.** The v0.8.0
removal is complete at the code level: nothing in `backend/app` imports or names-for-import any removed
package. Every one of the 86 files is class (c). Most `pyannote` hits are the pyannote.ai cloud vendor
(live, keep), the legacy provenance id `"pyannote"` stored on old rows (keep), the v3/v4 voiceprint
upgrade path (live, keep), or model ids. What remains is **stale prose** (comments/docstrings/CLAUDE.md
that describe the Python engine as if it ran) plus **3 dead constants**.

### Task 1: the 86 files

Class key: (c-keep) name only, correct; (c-reword) name only, text is now false or stale. Count = matching
lines. "ai=" = how many of them name the pyannote.ai vendor.

#### Specific decisions asked for

| Item | Verdict | Evidence | Fix | Owner | verified |
|---|---|---|---|---|---|
| `services/diarization/pyannote_provider.py` (58 lines, ai=49) | **(c-keep), LIVE.** It is the **pyannote.ai REST client** (`_API_BASE = "https://api.pyannote.ai"`, line 30, `httpx` only), not the removed engine. Reached from `services/diarization/factory.py:201` (`engine == "pyannote_ai"`), `api/endpoints/diarization_settings.py:228` (key test endpoint), `services/pipeline_plan_inputs.py:193`. | `sed -n 1,30p services/diarization/pyannote_provider.py` | Keep. The 2 broad excepts are fail-open-adjacent, see next rows. | BE-7 (excepts) / BE-8c (name) | confirmed (58 matching lines, ai=49; \_API\_BASE at :30; factory/diarization\_settings/pipeline\_plan\_inputs callers exist) |
| `pyannote_provider.py:111` `except Exception as exc:` in `validate_connection` | LATENT (not fail-open: it returns `(False, UNREACHABLE_MESSAGE, ms)`, a visible failure, but a programming error, e.g. a `TypeError` in the call, is reported to the user as "Could not reach pyannote.ai"). | `rg -n -A6 'except Exception as exc' services/diarization/pyannote_provider.py` | Narrow to `httpx.HTTPError` (the rest of the file already does at 252/297/339/388); let others raise. | BE-7 | confirmed (pyannote\_provider.py:111 except Exception as exc in validate\_connection) |
| `pyannote_provider.py:525` `except Exception:` around `resp.text[:500]` | LATENT, low. Only builds an error message. | same | Narrow to `(httpx.ResponseNotRead, UnicodeDecodeError)`. | BE-7 | confirmed (pyannote\_provider.py:525 except Exception) |
| `services/asr/pyannote_provider.py` (50, ai=43) | (c-keep), LIVE: pyannote.ai STT-orchestration REST provider; `asr/factory.py:359,431`. Has its own broad excepts at 152/257/278/309 (`# provider boundary` at 152). | `rg -n 'except' services/asr/pyannote_provider.py` | Keep; excepts are BE-7's fail-open sweep, not engine removal. | BE-8c / BE-7 | confirmed (asr/pyannote\_provider.py 50 lines; broad excepts at 152, 257, 278, 309; provider boundary comment at 152) |
| `scripts/` speaker-bank swap tool | **Not in `backend/app`.** The tool is repo-root `scripts/speaker_bank/` (host benchmark tooling). `backend/app` never imports it (`rg -n speaker_bank backend/app` = 2 hits, both prose in `services/speaker_matching/CLAUDE.md:283-284`). It imports `pyannote.audio` lazily (`scripts/speaker_bank/cluster_cells.py:172-174,236-238`, `producers/reference.py:77-80`, `producers/pyannote_stages.py:21`) to run the v0.7.0 reference cell; that is by design (v0.7.0 = the baseline). Live only on the host venv, never in an image. **But** `scripts/speaker_bank/producers/v070_native.py:78` imports `app.transcription.diarizer_native`, deleted in ed82fe1cf: that producer is **dead** (ImportError when run). `scripts/run_benchmark.py` also names `diarizer_native`. | `rg -n 'diarizer_native' -l . --type py` (repo root) | Out of `backend/app` scope: delete `v070_native.py` producer (and its registration) or the `run_benchmark.py` reference. | owner (not a BE lane) | confirmed (rg speaker\_bank backend/app = 2, both in speaker\_matching/CLAUDE.md:283-284; v070\_native.py:78 and run\_benchmark import deleted diarizer\_native). Unrecorded: producers/v070\_pyannote.py |
| `backend/app/scripts/*` | 0 of the 86 files are under `app/scripts/`. No removed-engine names there. | `rg -l -i '<pattern>' scripts` = empty | none | n/a | confirmed (no file in the 86 under backend/app/scripts) |
| `utils/` CUDA/torch helpers | **No torch helper exists.** `utils/gpu_stats.py` is `nvidia-smi` via `subprocess` (imports: logging, subprocess, app.core.*). `utils/hf_hub_offline.py` is live (`services/embeddings/truncation.py:82-105`, `api/endpoints/local_models.py:189`), its torch/pyannote.audio mentions are docstring. **`utils/CLAUDE.md:139-171` documents `resolve_cuda_device_index()`, `HardwareConfig.device_index` and `nvml_monitor.py`, none of which exist** (`rg -n 'resolve_cuda_device_index\|class HardwareConfig\|nvml_monitor' backend` hits only that CLAUDE.md). | see command | Reword `utils/CLAUDE.md` "GPU device selection" section to the engine (ordinal logic now lives in the engine container), drop the three ghost symbols; reword the "lazy heavy imports (torch, pyannote.metrics, meeteval)" rule in `utils/CLAUDE.md:129` and `utils/README.md:7,183` (no util imports any of them; `pyannote.metrics`/`meeteval` are test-only, `requirements-test.txt:49`). | BE-8a | confirmed (utils/CLAUDE.md names resolve\_cuda\_device\_index / HardwareConfig / nvml\_monitor only there; none exist in code) |
| `services/asr/*` local providers | `services/asr/local_provider.py` is **live and engine-backed**: `validate_connection` calls `engine_client.get_client().capacity()`, `transcribe()` raises `NotImplementedError` by design (the engine job transcribes). Not a fallback. Its module docstring line 1 "wraps the existing TranscriptionPipeline (zero changes)" is false. `asr/factory.py:_guard_local_allowed` (29-45) is **live** (lite = cloud-only by owner decision, `utils/lite_mode.py:1-5`) but its rationale "requirements-lite.txt has no whisperx/faster-whisper ... raw ModuleNotFoundError" is stale: no image has them. | `sed -n 1,60p services/asr/local_provider.py`; `sed -n 29,45p services/asr/factory.py` | Reword both docstrings and the user-facing message at `factory.py:41` ("local WhisperX transcription is not available") to "local transcription is not offered on lite deployments". | BE-8c | confirmed (asr/local\_provider.py, asr/factory.py:29-45 \_guard\_local\_allowed, :41 message exist) |

#### Dead code found on the way (not engine-dependent, but v3-era)

| path:line | Symbol | Verdict | Evidence | Fix | Owner | verified |
|---|---|---|---|---|---|---|
| `core/embedding_models.py:242` | `PYANNOTE_EMBEDDING_DIMENSION = 512` | DEAD (0 refs repo-wide, tests included) | `rg -n -w 'PYANNOTE_EMBEDDING_DIMENSION\|EMBEDDING_MODE_V3\|EMBEDDING_MODE_V4' --glob '!backend/app/core/embedding_models.py' . \| wc -l` = 0 | delete | BE-7 | confirmed (rg -w the three names outside embedding\_models.py = 0 refs, tests included; lines 242, 246, 247 are the definitions) |
| `core/embedding_models.py:246` | `EMBEDDING_MODE_V3` | DEAD (same) — `embedding_mode_service` uses its own `MODE_V3` | same | delete | BE-7 | confirmed (rg -w the three names outside embedding\_models.py = 0 refs, tests included; lines 242, 246, 247 are the definitions) |
| `core/embedding_models.py:247` | `EMBEDDING_MODE_V4` | DEAD (same) | same | delete | BE-7 | confirmed (rg -w the three names outside embedding\_models.py = 0 refs, tests included; lines 242, 246, 247 are the definitions) |

`PYANNOTE_EMBEDDING_DIMENSION_V3/_V4`, `get_speaker_index_v3*` and `services/embedding_mode_service.py` are
**live**: the v3 (512-dim) -> v4 upgrade and detection path for old installs
(`services/voiceprint_upgrade/detect.py:67`, `source_index.py:114`, `opensearch_service/aliases.py:110-157`,
`api/endpoints/embedding_migration.py:27`). NOT A DEFECT.

#### Per-file table (74 files outside `tasks/`)

| File | n (ai) | One quote (path:line) | Class / verdict | Owner | verified |
|---|---|---|---|---|---|
| api/README.md | 1 (0) | :189 `/diarization/pyannote` | c-keep (pyannote.ai route) | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| api/endpoints/asr_provider_catalog.py | 1 | :39 `"pyannote",` | c-keep (vendor id) | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| api/endpoints/custom_vocabulary.py | 1 | :5 `... as well as faster-whisper` | c-reword: "the local engine (hotwords)" | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| api/endpoints/diarization_settings.py | 59 (13) | :1 `The current user's pyannote.ai diarization credential` | c-keep, live vendor-key endpoints | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| api/endpoints/files/reprocess_dispatch.py | 2 (2) | :191 `pyannote.ai on cloud-asr` | c-keep | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| api/endpoints/pipeline_settings.py | 3 (2) | :34 `"pyannote": "PyAnnote engine",` | c-keep (display label for the legacy provenance id) | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| api/endpoints/user_settings_transcription_validators.py | 1 (1) | :60 `e.g. pyannote.ai before #1204` | c-keep | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| api/router.py | 2 (2) | :593 `The per-user pyannote.ai diarization key` | c-keep | BE-8b | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| auth/audit_events.py | 1 (1) | :231 `the pyannote.ai key` | c-keep | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| core/CLAUDE.md | 1 | :61 `` `torch.load(weights_only=False)` *before* any ML import `` | **c-reword, FALSE**: `core/celery.py` patches nothing (`rg -n 'weights_only\|torch' core/celery.py` = 0) | BE-8a | confirmed (core/CLAUDE.md:61 torch.load text; rg weights\_only or torch core/celery.py = 0) |
| core/capabilities.py | 1 | :149 `provider/local/pyannote/off selector` | c-keep | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| core/constants.py | 4 (1) | :486 `Silero VAD defaults — used by faster-whisper BatchedInferencePipeline` | :486 c-reword ("sent to the engine's VAD"); :500 `VALID_DIARIZATION_SOURCES`, :571-574 pyannoteAI model c-keep. Constants are used (`DEFAULT_VAD_THRESHOLD` 6 refs) | BE-8a (or BE-3 during the split) | confirmed (core/constants.py:487 is the DEFAULT\_VAD\_THRESHOLD line under the :486 comment; DEFAULT\_VAD\_THRESHOLD appears on 11 lines repo-wide in backend, 5 of them in app, not "6 refs") |
| core/embedding_models.py | 9 | :59 `pyannote community-1 (WeSpeaker ResNet34)` | c-keep (model ids, v3/v4 upgrade) + 3 dead constants above | BE-8a / BE-7 | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| core/exceptions.py | 1 | :83 `lite image, which ships without whisperx/faster-whisper` | c-reword (no image ships them) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| core/languages.py | 1 | :6 `_LANGUAGE_CODES in faster-whisper 1.2.1's tokenizer.py` | c-keep (source citation for the list) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| core/local_asr_catalog.py | 13 | :329 `f"Systran/faster-whisper-{model_id}"` | c-keep: HuggingFace repo ids / CTranslate2 snapshot ids the installs stored and the downloader fetches | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| core/privacy_env.py | 1 | :8 `the library/torch versions it appends to the User-Agent` | c-keep (describes huggingface_hub, still pinned `requirements.txt:132`) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| core/settings_providers.py | 2 | :150 `PYANNOTE_API_KEY` | c-keep (pyannote.ai env key) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| db/CLAUDE.md | 1 | :103 `v434_reset_unusable_pyannote_source` | c-keep (revision name) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| db/schema_detect/governance.py | 16 (3) | :57 `revision_module("v434_reset_unusable_pyannote_source")` | c-keep (schema ladder marker) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| engine_client/health.py | 1 | :191 `DIARIZATION_MODEL_NAME = "pyannote/speaker-diarization-community-1"` | c-keep (model id of the Rust port) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| legal/documents/data-flows-annex.md | 6 (1) | :91 `The NLTK and pyannote.audio Python packages are no longer part of the application` | c-keep (accurate, past tense). :82 Silero VAD file at `SYSTRAN/faster-whisper`: UNVERIFIED whether the engine still fetches it | owner (legal text) | corrected: data-flows-annex.md has ai=2 pyannote.ai lines, not 1; n=6 confirmed |
| legal/documents/privacy-notice.md | 2 | :98 `The Software turns these off by default: pyannote.audio usage metrics, Hugging Face...` | **c-reword, FALSE and contradicts the annex :91-94** (pyannote.audio is not in the Software) | BE-8a + owner sign-off | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| legal/documents/terms-of-use.md | 1 (1) | :150 `... Gladia or pyannoteAI) receives the` | c-keep | owner | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| main.py | 1 | :1 `before anything can import pyannote or huggingface_hub` | c-reword: drop "pyannote" (`core/celery.py:1` already says only huggingface_hub) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| models/custom_vocabulary.py | 1 | :7 `Local faster-whisper: hotwords parameter` | c-reword ("local engine") | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| models/media.py | 1 | :331 `# e.g., "pyannote/speaker-diarization-3.1"` | c-reword example to `community-1` (3.1 was never the v0.8.0 model) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| models/user_diarization_settings.py | 1 | :43 `# e.g., "pyannote"` | c-keep (vendor row id) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| schemas/asr_settings.py | 1 | :29 `PYANNOTE = "pyannote"` | c-keep (vendor enum) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| schemas/diarization_settings.py | 20 (2) | :1 `Wire contract for the per-user pyannote.ai diarization credential` | c-keep | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| schemas/pipeline.py | 1 (1) | :32 `asr\|local\|pyannote_ai\|asr_config\|off` | c-keep | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| schemas/transcription_settings.py | 2 (1) | :107 `'pyannote' (pyannote.ai cloud diarization)` | c-keep | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/CLAUDE.md | 5 (4) | :365 `native / pyannote = the local engines (server)` | c-keep (legacy provenance ids) | BE-8c | confirmed (asr/ holds 11 provider modules, services/asr/CLAUDE.md:5 says Eleven) |
| services/README.md | 2 | :29 `10 providers (1 local + 9 cloud)` | c-keep (vendor). Count is stale: `asr/` now has 11 incl. openai_compatible (`services/asr/CLAUDE.md:5` says eleven) | BE-8c | confirmed (services/README.md:29 asr row; 11 \*\_provider.py modules in services/asr incl. openai\_compatible and local) |
| services/asr/CLAUDE.md | 4 (2) | :5 `` `local` (GPU faster-whisper) `` | c-reword :5 ("local = ot-engine"); :45 CTranslate2 ids c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/asr/catalog.py | 8 (2) | :32 `"Local GPU transcription via faster-whisper + PyAnnote"` | **c-reword, user-facing** (catalog descriptions reach the settings UI): :32, :35, :51 describe the removed engine; :387-414 pyannote.ai keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/asr/factory.py | 10 | :33 `requirements-lite.txt, which has no whisperx/faster-whisper` | c-reword (see decisions table); :41 user-facing message | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/asr/openai_compatible_provider.py | 1 | :4 `faster-whisper-server, LiteLLM, vLLM` | c-keep (an external server product name) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/asr/pyannote_provider.py | 50 (43) | :1 `pyannote.ai STT Orchestration ASR provider` | c-keep, live | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/asr_switch_plan.py | 1 (1) | :6 `a stored pyannote.ai choice` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/chat/CLAUDE.md | 1 | :50 `torch thread cap (#1270) are gone with the in-process model` | c-keep (states removal) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/chat/language.py | 1 | :4 `WhisperX already transcribes 100+ languages` | c-reword ("the engine's Whisper") | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/chat/notes/english-only.md | 1 | :9 `WhisperX transcribes 100+ languages` | c-reword | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/chat/notes/reranker.md | 1 | :28 `the torch thread cap CHAT_RERANKER_TORCH_THREADS` | c-keep if historical; `CHAT_RERANKER_TORCH_THREADS` read by nothing in code (only this note) | BE-8c | confirmed (CHAT\_RERANKER\_TORCH\_THREADS appears only in the note, a docs page and a design doc; no code reads it) |
| services/diarization/CLAUDE.md | 22 (11) | :18 `Sources are provider \| local \| pyannote \|` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/diarization/asr_adapter.py | 1 (1) | :3 `pyannote.ai is the only hosted diarization-only service` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/diarization/factory.py | 17 (9) | :26 `PYANNOTE_PROVIDER = "pyannote"` | c-keep (vendor credential id; `local` branch -> `EngineDiarizationProvider`, :166-177) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/diarization/pyannote_provider.py | 58 (49) | :30 `_API_BASE = "https://api.pyannote.ai"` | c-keep, live; 2 excepts -> BE-7 | BE-8c / BE-7 | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/embedding_mode_service.py | 12 | :300 `return "pyannote/embedding"` | c-keep (v3 upgrade path, live) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/embeddings/CLAUDE.md | 1 | :58 `test_local_adapter_absent.py fails on any torch ... import` | c-keep (absence guard) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/embeddings/registry.py | 1 | :10 `Nothing here imports torch or sentence-transformers` | c-keep (absence statement) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/error_categorization_service.py | 5 (5) | :165 `Speaker detection is set to the pyannote.ai cloud service` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/file_provenance.py | 11 (8) | :39 `LOCAL_DIARIZATION_ENGINES = frozenset({"ot-engine", "native", "pyannote", "local"})` | c-keep (legacy ids on pre-v0.8.0 rows) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/file_provenance_view.py | 7 (2) | :36 `"pyannote": "PyAnnote",` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/gallery_queries.py | 1 | :225 `WhisperX detects 100+` | c-reword | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/ingest_artifacts/textrank.py | 1 | :81 `(WhisperX/UI both treat "hi"` | c-reword | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/opensearch_service/aliases.py | 5 | :154 `if dimension == PYANNOTE_EMBEDDING_DIMENSION_V3 or dimension == 512:` | c-keep (v3 upgrade); `or dimension == 512` duplicates the constant: tidy | BE-8c | confirmed (aliases.py:154 "or dimension == 512" present; SPEAKER\_EMBEDDING\_DIMENSION = 256 at embedding\_models.py:60) |
| services/opensearch_service/indices.py | 2 | :323 `speaker_index_body(PYANNOTE_EMBEDDING_DIMENSION_V4)` | c-keep. Optional rename to `SPEAKER_EMBEDDING_DIMENSION` (already defined `core/embedding_models.py:60` = 256, the same value): two names for one constant | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/opensearch_service/speaker_write.py | 9 | :110 `if emb_len != PYANNOTE_EMBEDDING_DIMENSION_V4:` | c-keep (same rename note) | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/pipeline_plan.py | 19 (12) | :35 `DiarizationEngine = Literal["asr", "local", "pyannote_ai", ...]` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/pipeline_plan_inputs.py | 14 (1) | :193 `from app.services.diarization.pyannote_provider import current_pyannote_model` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/redaction/__init__.py | 1 | :13 `Heavy ML dependencies (presidio, gliner, torch) are imported lazily inside the detector modules` | **c-reword, FALSE**: no detector imports any of them (0 hits), detection runs in the engine (`requirements.txt:180-183`) | BE-8c | confirmed (no presidio/gliner/torch import under services/redaction: rg = 0) |
| services/speaker_matching/processing.py | 1 | :26 `(from PyAnnote centroids)` | c-reword ("engine centroids") | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| services/voiceprint_extractor.py | 2 (1) | :10 `ot-engine's Embed (pyannote community-1 ...)` | c-keep | BE-8c | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| transcription/CLAUDE.md | 1 (1) | :25 `this server, pyannote.ai or off` | c-keep. Separately stale: :72 names `engine/progress.emit`, no such module (`ls transcription/engine/` = audio_loader, config, job) | BE-8a | confirmed (ls transcription/engine = audio\_loader, config, \_\_init\_\_, job: no progress module) |
| transcription/boundary_resolver.py | 1 | :3 `PyAnnote interval ...` | c-reword ("diarizer interval") | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| transcription/diarize_result.py | 1 | :15 `Replaces the pd.DataFrame previously returned by SpeakerDiarizer.diarize`; :22 `None on the PyAnnote path` | c-reword (no SpeakerDiarizer, no PyAnnote path) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| transcription/engine/job.py | 1 | :30 `"native" or "pyannote", resolved AFTER any in-process fallback` | **c-reword, FALSE**: value is the engine's provenance (`engine_client/mapping.py:69`), there is no fallback | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| transcription/segment_dedup.py | 5 | :47 `Remove duplicate/overlapping segments from WhisperX output` | c-reword, but see task 2 (module is production-unreachable) | BE-8a / owner | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| transcription/speaker_assigner.py | 2 (1) | :3 `Replaces WhisperX's per-word interval tree loop` | c-keep (history), fine either way | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| utils/CLAUDE.md | 3 | :129 `Optional heavy deps (pyannote.metrics, meeteval, torch) are imported inside the function` | **c-reword, FALSE** (no util imports any; ghost symbols, see decisions table) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| utils/README.md | 2 | :183 `Lazy heavy imports (torch, pyannote.metrics, meeteval)` | c-reword | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| utils/error_classification.py | 1 (1) | :40 `e.g. pyannote.ai speaker detection` | c-keep | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |
| utils/hf_hub_offline.py | 2 | :18 `as a side effect of importing torch/transformers`; :56 `pyannote.audio's` | c-reword (module is live; the trigger it describes no longer exists in-process) | BE-8a | confirmed (file exists; match count n and ai count re-run with the engine regex = same; quoted line text found at the stated line) |

#### Handoff to JOB-1 (12 files under `tasks/`; all class c, none imports a removed package)

- `tasks/CLAUDE.md` (3): :6-7 "Celery dispatch -> WhisperX transcription -> PyAnnote diarization" and :383 "torch/whisperx ... preload_models()" are FALSE; reword to the engine pipeline.
- `tasks/rediarize_task.py` (3, ai=3): :10 pyannote.ai post stage. Keep.
- `tasks/speaker_embedding_task.py` (1, ai=1): :346 pyannote.ai. Keep.
- `tasks/transcription/CLAUDE.md` (1, ai=1): :149 pyannote.ai no-key error. Keep.
- `tasks/transcription/cloud_asr.py` (5, ai=1): :51, :228 "WhisperX output convention/format" reword to "the segment dict shape"; :104, :325-327 keep.
- `tasks/transcription/embeddings.py` (3): :35, :43, :377 "PyAnnote centroids" reword to "engine centroids".
- `tasks/transcription/finalize.py` (3): :52 "WhisperX misinterpreting background noise" reword; :240-243 legacy-id history keep.
- `tasks/transcription/pipelines.py` (1): :71 "faster-whisper hotwords" reword to engine hotwords.
- `tasks/transcription/postprocess.py` (1): :541 "native PyAnnote centroids" reword.
- `tasks/transcription/requested_options.py` (1): :27 legacy `pyannote` choice. Keep.
- `tasks/transcription/speaker_processor.py` (3): :203 "segments from WhisperX", :229 "from faster-whisper", :273 "PyAnnote v4 diarization" reword.
- `tasks/transcription/storage.py` (2): :166 `"native" or "pyannote"), resolved after any fallback` FALSE (same as `engine/job.py:30`); :203 "WhisperX path" reword.

### Task 2: `backend/app/transcription/` (11 files incl. CLAUDE.md; 10 .py)

Importers: `rg -n 'app\.transcription(\.|\s+import)' backend/app backend/tests scripts --type py`, per module.

| File | Production importers (backend/app) | Test / tooling importers | Live with the Rust engine? | Recommendation | verified |
|---|---|---|---|---|---|
| `__init__.py` | `tasks/transcription/pipelines.py:21,32-33` (`from app.transcription import EngineConfig, TranscriptionConfig`) | tests import submodules | yes (re-export only) | Keep while package exists; if folded, delete (re-exports only). | confirmed (tasks/transcription/pipelines.py:21,32-33 import from app.transcription) |
| `config.py` (`TranscriptionConfig`, `LIGHTWEIGHT_MODELS`) | `engine/config.py`, `services/local_models/model_choice.py:18`, `services/pipeline_plan_inputs.py:164`, `tasks/transcription/pipelines.py:33` | `test_asr_settings`, `test_job_privacy_config`, `test_local_pipeline_vocabulary`, `test_unserved_local_models`; `scripts/speaker_bank/producers/v070_*.py` | **yes**: per-job settings + model-name resolution sent to the engine | Fold into `services/transcription_job/` (with `engine/config.py`) or keep as domain. | confirmed (importers: engine/config.py, services/local\_models/model\_choice.py:18, pipeline\_plan\_inputs.py:164, tasks/transcription/pipelines.py:33) |
| `engine/__init__.py` | via `__init__.py` | — | yes | Same as `__init__`. | confirmed (importers re-run with rg app.transcription) |
| `engine/config.py` (`EngineConfig`, `parse_alignment_languages`, `DEFAULT_BOUNDARY_ACOUSTIC_*`) | `api/endpoints/engine_settings.py`, `tasks/segment_realign_task.py`, `transcription/boundary_resolver.py`, `tasks/transcription/pipelines.py` | 7 unit tests | **yes**: the frozen job request snapshot | Belongs with `engine_client/` (it is the request's settings half; `engine_client/request_builder.py` consumes it). Move to `app/engine_client/job_config.py`. | confirmed (importers engine\_settings.py:32-34, segment\_realign\_task.py:27, boundary\_resolver.py:27-28, pipelines.py; job\_config.py is a proposed new path) |
| `engine/job.py` (`EngineResult`, `JobResult`) | `engine_client/mapping.py`, `tasks/transcription/engine_save.py` | `test_engine_contract_mapping`, `test_diarization_provenance_706`, `test_engine_job` | **yes**: engine result -> save handoff | Move to `app/engine_client/job_result.py` (it is the response half of the same contract). Fix :30 comment. | confirmed (importers re-run with rg app.transcription) |
| `engine/audio_loader.py` (`cleanup_shared_volume_wav`, 18 lines) | `tasks/transcription/engine_task.py` only | — | yes, but the name is stale (loads nothing) | Move the one function next to its only caller in `tasks/transcription/` (JOB-1) or `utils/scratch_volume.py`; delete the module. | confirmed (audio\_loader.py 18 lines; only tasks/transcription/engine\_task.py:69 imports it) |
| `speaker_assigner.py` (`assign_speakers`, `diarize_segments_to_frame`) | `tasks/transcription/cloud_asr.py`, `tasks/rediarize_task.py`, `services/diarization/engine_provider.py` | 5 tests + `scripts/vendor_sim`, `scripts/engine_fixtures/gen_assembly_goldens.py` | **yes**: cloud-ASR route and post-stage re-detection merge turns into words in Python | Fold into `services/diarization/assign.py` (it is the diarization domain's merge step). | confirmed (importers re-run with rg app.transcription) |
| `diarize_result.py` (`DiarizeResult`) | `speaker_assigner.py` only | `test_speaker_assigner`, golden generator | yes (input type of the assigner) | Fold with `speaker_assigner` into `services/diarization/` (or merge into `services/diarization/types.py`). Fix stale :15, :22. | confirmed (importers re-run with rg app.transcription) |
| `boundary_resolver.py` (`smooth_word_speakers`, `BoundarySmoothingConfig`) | `utils/segment_postprocess.py:135` (called by `tasks/transcription/finalize.py:187`, `tasks/rediarize_task.py:341`), `engine_client/request_builder.py`, `tasks/transcription/engine_task.py` | 6 tests + golden generator | **yes** (cloud route + re-detection; the engine has its own Rust copy for its route) | Fold into `services/diarization/boundary.py`. | corrected: boundary\_resolver is also imported directly by tasks/transcription/finalize.py:173 and tasks/rediarize\_task.py:332, and utils/segment\_postprocess.py:133 (not :135); request\_builder.py: |
| `segment_dedup.py` (584 lines: `clean_segments`, `split_sentences`, `deduplicate_segments`) | **none** (`rg -n 'segment_dedup\|clean_segments\|deduplicate_segments' backend/app --type py` = only the module itself) | `tests/unit/test_segment_dedup.py`; `backend/scripts/boundary_replay.py:29`; `scripts/engine_fixtures/gen_assembly_goldens.py:189` (the oracle that writes the Rust port's goldens, pinned by `tests/unit/test_engine_assembly_goldens_current.py`) | **production-unreachable**. It is the Python oracle of `engine/crates/ot-engine-assemble`. `test_segment_dedup.py:7` claims "clean_segments is called from the storage pipeline": false. | **Move out of `backend/app`** (e.g. `scripts/engine_fixtures/reference/segment_dedup.py`) while the goldens are generated from it; DELETE (with the golden check) once the owner freezes the goldens. Owner decision; execution BE-7. | confirmed (segment\_dedup.py 584 lines; only importers outside the module: backend/scripts/boundary\_replay.py:29, scripts/engine\_fixtures/gen\_assembly\_goldens.py:189, tests) |
| `CLAUDE.md` | — | — | mostly accurate | Stale `engine/progress.emit` (:72). Move/merge with whatever the package becomes. | confirmed (transcription/CLAUDE.md:72 names engine/progress.emit; no such module) |

**Overall verdict: do not keep `app/transcription/` as a domain.** What is left is two different things:
(1) the engine job contract (`engine/config.py`, `engine/job.py`, `config.py`) which belongs beside
`engine_client/` (request builder + mapping already live there), and (2) the Python diarization merge
(`speaker_assigner`, `diarize_result`, `boundary_resolver`) which belongs in `services/diarization/`.
`segment_dedup` is test/tooling-only and leaves `backend/app`. `engine/audio_loader` is one function for
one caller. Moving needs care because of the golden generator and `scripts/vendor_sim` importing these
paths (see task 3, loud breakage).

### Task 3: modules loaded from a string at run time (owner BE-6)

| path:line | Mechanism | String / how built | Can load | Breaks silently on a move? | verified |
|---|---|---|---|---|---|
| `services/protected_media_providers.py:31,60,70` | `importlib.import_module(PLUGIN_PACKAGE)` then `pkgutil.iter_modules(path, f"{PLUGIN_PACKAGE}.")` + `import_module(found.name)` | literal `PLUGIN_PACKAGE = "app.services.protected_media_plugins"` | `app.services.protected_media_plugins.*` (today: `mediacms`) | **YES in production.** If the package moves and the literal is not rewritten, `ImportError` is caught at :61 and logged at INFO "No protected-media plugin package available"; the registry is empty and MediaCMS imports stop working with no error. Caught in tests by `tests/unit/test_mediacms_source_resolution.py:373-377` (asserts the real package yields `MediacmsProvider`). Fix: derive it, `PLUGIN_PACKAGE = protected_media_plugins.__name__` from an import, so a move is a rename the tool follows. | confirmed (protected\_media\_providers.py:31 PLUGIN\_PACKAGE literal, :60 import\_module, :61 except ImportError, :70) |
| `services/tenant_stamp_backfill.py:41,61` | `importlib.util.spec_from_file_location(REVISION, _REVISION_PATH)` | `Path(__file__).resolve().parents[2] / "alembic" / "versions" / "v430_per_tenant_speaker_and_vocab_names.py"` | an alembic revision file | **YES**: depth-relative. Moving the module one level down (`services/<domain>/`) makes `parents[2]` = `backend/app`, the path does not exist, and `exec_module` raises only when `_revision()` is first called (backfill run), not at import. Fix: one helper `app.db.revision_files.revision_path(name)` anchored on `app.db`'s location (governance already has `revision_module`, reuse it). | confirmed (tenant\_stamp\_backfill.py:41 parents[2] path, :61 spec\_from\_file\_location) |
| `db/schema_detect/governance.py:36-46` | `spec_from_file_location` | `Path(__file__).resolve().parents[3] / "alembic" / "versions" / f"{revision}.py"` | alembic revisions (v434) | Same depth trap; `db/` is not planned to move. Make it the single helper the backfill reuses. | confirmed (db/schema\_detect/governance.py:36-46 revision\_module) |
| `utils/module_probe.py:15` | `importlib.util.find_spec(name)` | callers pass third-party literals: `"boto3"` (`asr/aws_provider.py:234`), `"speechmatics.batch"` (`asr/speechmatics_provider.py:63`), `"assemblyai"` (`asr/assemblyai_provider.py:55`), `"requests"` (`asr/gladia_provider.py:186`), `"watchdog.observers"` (`watch_sources/fs_events/observers.py:22`) | third-party packages only | No (no `app.` names). | confirmed (utils/module\_probe.py:15; callers pass boto3, speechmatics.batch, assemblyai, requests, watchdog.observers via module\_available at aws:234, speechmatics:63, assemblyai:55, gladia:186, |
| `core/inert_reach.py:189` | `importlib.import_module(module)` | names built from the AST of each route function's imports (`_absolute_module`, :237-247) under `APP_PACKAGES = ("app",)` | any `app.*` module | No: it follows the code's own imports, so it moves with them. | confirmed (core/inert\_reach.py:189 import\_module, :237-247 \_absolute\_module) |
| `services/opensearch_service/__init__.py:100` | PEP 562 `__getattr__` | serves `opensearch_client` from `app.services.opensearch_service.client` (absolute import in the body) | that one module | Loud (ImportError) if `opensearch_service` moves and the absolute path is not rewritten; a code-mod that rewrites imports catches it. | confirmed (opensearch\_service/\_\_init\_\_.py:100 def \_\_getattr\_\_) |
| `core/llm_providers.py:681` + 8 callers | **not dynamic import**: a function named `find_spec(provider)` returning a `ProviderSpec` | — | — | No. These are the 9 of the 13 regex hits that are not module loads. | confirmed (core/llm\_providers.py:681 def find\_spec; callers pricing.py, llm\_model\_discovery.py, llm\_stream.py and in-file: 9 of 13 hits) |
| `core/celery.py:88-177` | Celery `include=[...]` literals (`"app.tasks...."`) | literals | tasks | Handoff to JOB-1 (not services). | confirmed (core/celery.py:88 and :177 are app.tasks.\* include literals; JOB-1 file) |

Module paths named outside Python that a move breaks (all loud, listed so BE-6's tool covers them):
`docker-compose*.yml` (`-A app.core.celery` x22, `-m app.startup.migrate` x36, `-m app.internal_rpc`, `-m app.db.roles`; none in a moving layer),
`scripts/diagnose-file-integrity.sh:64` (`from app.services.minio_service import minio_client`),
`scripts/release/85-smoke.sh:189` (`app.engine_client.health`), `scripts/run-dev-tests.sh:442`, `scripts/lib/dev-test-quiesce.sh:248`,
`scripts/run-mutation-tests.sh:802-837` (`app.services.redaction.spans` mutant globs),
`backend/pyproject.toml:125-190` import-linter `ignore_imports` (loud: `unmatched_ignore_imports_alerting = "error"`),
`scripts/vendor_sim/transcript.py`, `scripts/engine_fixtures/gen_assembly_goldens.py`, `backend/scripts/boundary_replay.py` (import `app.transcription.*`),
and in tests **787 `patch("app.…")` + 675 `monkeypatch.setattr("app.…")` strings** (`rg -n 'patch\(\s*["'"'"']app\.' backend/tests | wc -l`).
Those fail loudly **unless a re-export shim is left at the old path**: then `patch("old.path.X")` patches the
shim and the test silently stops testing the code. BE-6 must not leave shims (CLAUDE.md "no compat shims").
Data/script files resolved relative to `__file__` that a move breaks: `services/privacy/notices.py:47`
(`parents[2] / "privacy_templates"`), `services/redaction/detectors/wordlist.py:18` (`parent.parent / "data"`),
and siblings via `with_name` (`services/embeddings/parity.py:51`, `services/search/derived_fields.py:33`; these move with their file if the data file moves too).

### Task 4: logger names

`getLogger(` in `backend/app`: **902 = 886 `__name__` + 16 others**. The 16:

| path:line | Name | Note | verified |
|---|---|---|---|
| middleware/observability.py:52 | `"access"` | fixed name, move-safe | confirmed (getLogger line numbers and names re-read) |
| auth/audit.py:111, auth/audit_query.py:32, :195 | `"audit"` | fixed name, move-safe | confirmed (getLogger line numbers and names re-read) |
| startup/migrate.py:32 | `"app.startup.migrate"` | deliberate (`__name__` is `__main__` under `python -m`); `startup/` does not move | confirmed (getLogger line numbers and names re-read) |
| core/db_metrics.py:128 | `"app.core.db_metrics"` | equals `__name__`; could be `__name__` (BE-8a) | confirmed (getLogger line numbers and names re-read) |
| core/logging_config.py:102 | `UVICORN_ACCESS_LOGGER = "uvicorn.access"` | third-party | confirmed (getLogger line numbers and names re-read) |
| core/logging_config.py:133 | root `getLogger()` | | confirmed (getLogger line numbers and names re-read) |
| scripts/backfill_tenant_stamps.py:49, scripts/sweep_orphan_voiceprints.py:34 | `"opensearch"` (setLevel) | third-party | confirmed (getLogger line numbers and names re-read) |
| scripts/build_password_blocklist.py:219 | `"httpx"` (setLevel) | third-party | confirmed (getLogger line numbers and names re-read) |
| services/transcript_document/pdf_renderer.py:205 | `"fpdf"` (setLevel) | third-party | confirmed (getLogger line numbers and names re-read) |
| scripts/fetch_backup.py:52, scripts/corpus_injection/__main__.py:28, scripts/reingest_minio.py:37, scripts/build_password_blocklist.py:44 | `"fetch_backup"`, `"corpus_injection"`, `"reingest_minio"`, `"build_password_blocklist"` | CLI names, move-safe | confirmed (getLogger line numbers and names re-read) |

No code filters on a logger name (`rg -n 'record\.name\|\.name\.startswith\|getChild\(\|loggerDict' --type py backend/app`: 0 logger hits).
`core/logging_config.py` configures only the root handler and `uvicorn.access`, no `app.*` names.

Outside Python:
- `monitoring/` (grafana dashboards x4, prometheus rules/tests, alertmanager): **0** `app.` names (`rg -n '\bapp\.(core|services|...)\b' monitoring` empty). Dashboards read Prometheus metrics, not logs; there is no loki/promtail/vector/fluent config in the repo (`rg --files | rg -i 'loki|promtail|vector|fluent|otel'`: none).
- `docker/`, `docker-compose*.yml`: only entry-point module paths (above), no logger names.
- `docs-site/docs`: **0** logger names (`rg -n -i 'logger|LOG_LEVEL|%\(name\)' docs-site/docs | rg 'app\.[a-z_]+'` empty; same for log-grep lines in docs/scripts).

**"None found in dashboards or log config": CONFIRMED.** The one consumer is `backend/tests`:
292 `caplog.at_level/set_level(logger=...)` calls. Most use `module.logger.name` / `module.__name__` (move-safe).
**103 lines use a literal `app.*` logger name** (44 distinct):
`app.auth.session` (13), `app.services.storage_presign_identity` (10), `app.utils.benchmark_timing` (7),
`app.auth.password_policy` (6), `app.services.media_revocation` (5), `app.auth` (5), `app.services.backup_service` (4),
`app.core.startup_validation` (4), `app.services.media_revocation_probe` (3), `app.api.endpoints.chat.messages` (3),
and 2 or 1 each: `app.services.user_deletion_service`, `app.services.redis_cache_service`, `app.services.redaction.spans`,
`app.services.protected_media_providers`, `app.services.opensearch_snapshot`, `app.services.asr.factory`, `app.core.db_metrics`,
`app.core.capabilities`, `app.core.auth_settings_checks`, `app.auth.ldap_directory`, `app.api.error_handlers`,
`app.utils.task_cancel`, `app.utils.encryption`, `app.tasks.search_indexing_task`, `app.services.youtube_rate_limiter`,
`app.services.watch_sources.processing`, `app.services.watch_sources.local_client`, `app.services.search.index_admin`,
`app.services.privacy.policy`, `app.services.platform_access`, `app.services.auto_label_service`, `app.schemas.media_source`,
`app.core.privacy_env`, `app.core.degradation`, `app.core.celery_worker_lifecycle`, `app.core.celery_metrics`,
`app.auth.lockout_store`, `app.auth.lockout_admin`, `app.auth.lockout`, `app.auth.header_trust`, `app.api.overload_response`,
`app.api.endpoints.tasks_recovery`, `app.api.endpoints.auth.login`, `app.api.endpoints.auth.dependencies`.
Command: `rg -o -N "(getLogger\(|logger\s*=|_LOGGER\s*=|LOGGER\s*=|LOG\s*=|\.name\s*==|name\s*==)\s*[\"']app\.[a-z_.]+[\"']" backend/tests | rg -o "app\.[a-z_.]+" | sort | uniq -c`.

**This is the one SILENT move hazard for loggers:** after a move, `caplog.at_level(level, logger="app.services.old")`
raises the level of a logger nobody writes to. A test asserting an INFO/DEBUG record then fails (loud), but a
test asserting a WARNING+ record, or asserting a record is **absent**, keeps passing while testing nothing.
Fix (BE-6): rewrite these literals to `module.logger.name` as part of the move, or include `backend/tests`
string literals in the move tool's rename map. The `app.services.*` ones are the 23 that BE-6's services moves touch.

### Negative results (investigated, not defects)

- No class (a) or (b) file in `backend/app`: zero imports and zero string loads of torch / pyannote(.audio) / whisperx / faster_whisper / ctranslate2 / speechbrain / torchaudio, at any indent.
- `services/diarization/pyannote_provider.py` and `services/asr/pyannote_provider.py` are pyannote.ai HTTP clients, live; not engine remnants.
- `services/asr/local_provider.py` is engine-backed (capacity probe), not a fallback; `transcribe()` raising `NotImplementedError` is by design.
- `_guard_local_allowed` (asr/factory.py) is live behaviour (lite = cloud-only), only its rationale text is stale.
- v3/v4 embedding-mode code is the live upgrade path, not dead.
- `utils/gpu_stats.py` uses `nvidia-smi`, no torch.
- `core/inert_reach.py`'s dynamic import follows code imports; move-safe.
- Alembic revisions import only `app.db*` (`rg -n '^\s*(from|import) app\.' backend/alembic`), so no revision breaks on a services move.
- `services/` holds no Celery task definitions (`rg -n '@(celery_app|shared_task)' backend/app --type py | rg -v '^tasks/'`: comments only), so a services move renames no task.

### Not verified / observations for the owner

- UNVERIFIED: whether the engine still downloads the Silero VAD file from `SYSTRAN/faster-whisper` (`legal/documents/data-flows-annex.md:82`).
- UNVERIFIED: that a test exercises `tenant_stamp_backfill._revision()` (would catch the path trap); not run (no pytest allowed).
- Observation: the **host venv** (`backend/venv`, used for pytest/mypy outside Docker) still has `torch`, `pyannote.audio`, `whisperx`, `faster_whisper`, `ctranslate2` installed (`backend/venv/bin/python -c "import importlib.util as u; ..."` -> True for all but speechbrain), although `requirements.txt` pins none. A future lazy import of any of them would pass host-venv tests and fail in the image. The speaker-bank host tools need `pyannote.audio` on purpose; owner decides whether that belongs in a separate tools venv. Guard tests named in docs: `tests/unit/test_local_adapter_absent.py`.
- Out of `backend/app` scope, dead: `scripts/speaker_bank/producers/v070_native.py:78` and `scripts/run_benchmark.py` import the deleted `app.transcription.diarizer_native`. `engine/config/profiles/rtx3080ti-12g.toml:137` and `docs/GPU_PIPELINE_OPTIMIZATION_PLAN.md` cite `python -m app.scripts.whisper_batch_diag`, and `docs/diarization-vram-profile/README.md:100` cites `app.scripts.diarization_diag`; neither module exists.
- `tests/unit/test_segment_dedup.py:7` docstring claims production use of `clean_segments`; false.

No security finding in this scope.

## 3. Layering: the 145 import-linter exceptions

### 3.1 The 105 planned exceptions, by edge kind

Fix kinds (plan 06, BE-1 step 3): **a** the importing module belongs to one domain and moves there (a ledger row; BE-6 deletes the ignore line in the move commit); **b** the shared function moves to the layer that owns what it uses, or the value is passed in (BE-2); **c** the import of a task module becomes a send by registered name (BE-2); **b+c** both, where the import names a helper that itself sends a task (the adversarial round found that sending by name alone leaves those edges); **owner** a decision only the owner can take.

| Edge kind | Lines | a | b | c or b+c | owner | verified |
|---|---|---|---|---|---|---|
| `utils -> services` | 30 | 20 | 10 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `utils -> models` | 20 | 16 | 4 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `core -> services` | 11 | 5 | 6 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `tasks -> api` | 8 | 0 | 6 | 2 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `services -> tasks` | 8 | 0 | 5 | 2 | 1 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `auth -> services` | 7 | 3 | 4 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `services -> api` | 6 | 0 | 2 | 4 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `core -> models` | 6 | 1 | 5 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `core -> auth` | 3 | 0 | 3 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `models -> services` | 2 | 0 | 2 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `schemas -> auth` | 2 | 0 | 2 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `schemas -> services` | 1 | 0 | 1 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| `utils -> transcription` | 1 | 1 | 0 | 0 | 0 | confirmed (python tomllib over backend/pyproject.toml ignore\_imports: counts by source->target layer and fix kind match the L rows) |
| **Total** | **105** | **46** | **50** | **8** | **1** | confirmed (105 planned = 46 a + 50 b + 7 b+c + 1 c + 1 owner; c or b+c = 8) |

One row per ignore line (an edge named in two contracts has two lines; one fix removes both).

| # | Contract | Edge | Fix | What to do | Owner | verified |
|---|---|---|---|---|---|---|
| L1 | layers | `app.utils.file_hash -> app.services.file_cleanup_service` | a | move `utils/file_hash.py` to `services/files/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L2 | utils | `app.utils.file_hash -> app.services.file_cleanup_service` | a | move `utils/file_hash.py` to `services/files/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L3 | layers | `app.utils.file_retry -> app.services.hold_guard` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L4 | utils | `app.utils.file_retry -> app.services.hold_guard` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L5 | layers | `app.utils.file_retry -> app.services.minio_service` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L6 | utils | `app.utils.file_retry -> app.services.minio_service` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L7 | layers | `app.utils.file_retry -> app.services.speaker_cleanup` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L8 | utils | `app.utils.file_retry -> app.services.speaker_cleanup` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L9 | layers | `app.utils.file_retry -> app.services.speaker_correction_carryover` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L10 | utils | `app.utils.file_retry -> app.services.speaker_correction_carryover` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L11 | layers | `app.utils.lite_mode -> app.services.pipeline_plan` | b | move the constant table `ISSUE_MESSAGES` to `core/pipeline_constants.py` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L12 | utils | `app.utils.lite_mode -> app.services.pipeline_plan` | b | move the constant table `ISSUE_MESSAGES` to `core/pipeline_constants.py` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L13 | layers | `app.utils.speaker_labels -> app.services.privacy.redact_view` | b | move `canonical_speaker_label_for_row` into `services/privacy/redact_view.py` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L14 | utils | `app.utils.speaker_labels -> app.services.privacy.redact_view` | b | move `canonical_speaker_label_for_row` into `services/privacy/redact_view.py` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L15 | layers | `app.utils.stats_helpers -> app.services.search.settings_service` | a | move `utils/stats_helpers.py` (and `gpu_stats.py`) to `services/system/` (ledger rows) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L16 | utils | `app.utils.stats_helpers -> app.services.search.settings_service` | a | move `utils/stats_helpers.py` (and `gpu_stats.py`) to `services/system/` (ledger rows) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L17 | layers | `app.utils.stuck_file_recovery -> app.services.system_settings_service` | a | move `utils/stuck_file_recovery.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L18 | utils | `app.utils.stuck_file_recovery -> app.services.system_settings_service` | a | move `utils/stuck_file_recovery.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L19 | layers | `app.utils.stuck_file_recovery -> app.services.takedown_service` | a | move `utils/stuck_file_recovery.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L20 | utils | `app.utils.stuck_file_recovery -> app.services.takedown_service` | a | move `utils/stuck_file_recovery.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L21 | layers | `app.utils.summary_settings -> app.services.system_settings_service` | a | move `utils/summary_settings.py` to `services/summaries/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L22 | utils | `app.utils.summary_settings -> app.services.system_settings_service` | a | move `utils/summary_settings.py` to `services/summaries/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L23 | layers | `app.utils.task_utils -> app.services.takedown_service` | b | split `utils/task_utils.py`: `update_media_file_status` and the task-row functions move to `services/jobs/task_status.py`; pure helpers stay. It cannot move whole: `core.task_replay` imports it | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L24 | utils | `app.utils.task_utils -> app.services.takedown_service` | b | split `utils/task_utils.py`: `update_media_file_status` and the task-row functions move to `services/jobs/task_status.py`; pure helpers stay. It cannot move whole: `core.task_replay` imports it | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L25 | layers | `app.utils.task_utils -> app.services.task_row_supersede` | b | split `utils/task_utils.py`: `update_media_file_status` and the task-row functions move to `services/jobs/task_status.py`; pure helpers stay. It cannot move whole: `core.task_replay` imports it | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L26 | utils | `app.utils.task_utils -> app.services.task_row_supersede` | b | split `utils/task_utils.py`: `update_media_file_status` and the task-row functions move to `services/jobs/task_status.py`; pure helpers stay. It cannot move whole: `core.task_replay` imports it | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L27 | layers | `app.utils.transcript_builders -> app.services.redaction.service` | a | move `utils/transcript_builders.py` to `services/transcripts/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L28 | utils | `app.utils.transcript_builders -> app.services.redaction.service` | a | move `utils/transcript_builders.py` to `services/transcripts/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L29 | layers | `app.utils.websocket_notify -> app.services.file_availability` | b | move `send_ws_event_for_file` (the one function that checks availability) into `services/notifications/`; the generic publisher stays in `utils` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L30 | utils | `app.utils.websocket_notify -> app.services.file_availability` | b | move `send_ws_event_for_file` (the one function that checks availability) into `services/notifications/`; the generic publisher stays in `utils` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L31 | layers | `app.utils.benchmark_timing -> app.models.media` | b | move the two MediaFile reads (`pipeline_task_id`, `capture_queue_depth`) into `services/transcription/`; the timing helpers stay in `utils` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L32 | layers | `app.utils.db_helpers -> app.models.media` | b | move only `file_has_transcript` (the one query) into `services/transcripts/transcript_segment_queries.py`; `org_stamp_is` and `owned_in_tenant` (SQL expression builders over `core.tenancy`, 16 importers) stay in `utils` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L33 | layers | `app.utils.file_hash -> app.models.media` | a | move `utils/file_hash.py` to `services/files/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L34 | layers | `app.utils.file_hash -> app.models.organization` | a | move `utils/file_hash.py` to `services/files/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L35 | layers | `app.utils.file_retry -> app.models.media` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L36 | layers | `app.utils.file_retry -> app.models.speaker` | a | move `utils/file_retry.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L37 | layers | `app.utils.prompt_manager -> app.models` | a | move `utils/prompt_manager.py` to `services/summaries/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L38 | layers | `app.utils.speaker_identity_source -> app.models.speaker` | b | move `cleared_suggestion_values` into `services/speakers/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L39 | layers | `app.utils.stats_helpers -> app.models.media` | a | move `utils/stats_helpers.py` (and `gpu_stats.py`) to `services/system/` (ledger rows) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L40 | layers | `app.utils.stats_helpers -> app.models.speaker` | a | move `utils/stats_helpers.py` (and `gpu_stats.py`) to `services/system/` (ledger rows) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L41 | layers | `app.utils.stats_helpers -> app.models.user` | a | move `utils/stats_helpers.py` (and `gpu_stats.py`) to `services/system/` (ledger rows) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L42 | layers | `app.utils.stuck_file_recovery -> app.models.media` | a | move `utils/stuck_file_recovery.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L43 | layers | `app.utils.summary_settings -> app.models.prompt` | a | move `utils/summary_settings.py` to `services/summaries/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L44 | layers | `app.utils.task_cancel -> app.models.media` | a | move `utils/task_cancel.py` to `services/jobs/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L45 | layers | `app.utils.task_utils -> app.models.media` | b | split `utils/task_utils.py`: `update_media_file_status` and the task-row functions move to `services/jobs/task_status.py`; pure helpers stay. It cannot move whole: `core.task_replay` imports it | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L46 | layers | `app.utils.tenant_sharing -> app.models.group` | a | move `utils/tenant_sharing.py` to `services/access/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L47 | layers | `app.utils.tenant_sharing -> app.models.organization` | a | move `utils/tenant_sharing.py` to `services/access/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L48 | layers | `app.utils.transcript_comparison -> app.models.media` | a | move `utils/transcript_comparison.py` to `services/transcription/` (ledger row; follows JOB-1's domain for `baseline_export`) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L49 | layers | `app.utils.transcript_comparison -> app.models.speaker` | a | move `utils/transcript_comparison.py` to `services/transcription/` (ledger row; follows JOB-1's domain for `baseline_export`) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L50 | layers | `app.utils.user_settings_helpers -> app.models.prompt` | a | move `utils/user_settings_helpers.py` to `services/accounts/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L51 | layers | `app.core.auth_settings -> app.services.auth_config_service` | b | the registration hook named for auth.approval | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L52 | layers | `app.core.backup_metrics -> app.services.backup_config` | a | move `core/backup_metrics.py` to `services/system/` (ledger row): it refreshes metrics from five services and has no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L53 | layers | `app.core.backup_metrics -> app.services.media_mirror_service` | a | move `core/backup_metrics.py` to `services/system/` (ledger row): it refreshes metrics from five services and has no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L54 | layers | `app.core.backup_metrics -> app.services.search.index_retry` | a | move `core/backup_metrics.py` to `services/system/` (ledger row): it refreshes metrics from five services and has no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L55 | layers | `app.core.backup_metrics -> app.services.system_settings_service` | a | move `core/backup_metrics.py` to `services/system/` (ledger row): it refreshes metrics from five services and has no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L56 | layers | `app.core.backup_metrics -> app.services.task_row_supersede` | a | move `core/backup_metrics.py` to `services/system/` (ledger row): it refreshes metrics from five services and has no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L57 | layers | `app.core.broker_orphans -> app.services.transcription_retry` | b | pass the recovery callables in: the worker start-up hook that calls `reclaim_orphaned_deliveries` hands it `recover_lost_runs`; `core` keeps the broker mechanics | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L58 | layers | `app.core.celery_worker_lifecycle -> app.services.redaction.detector_probe` | b | register the hook from the service: `services/redaction` connects its own `worker_process_init` handler (Celery signals) in a module the worker imports; `core` loses the import. BE-2 with JOB-2 (Celery wiring) | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L59 | layers | `app.core.celery_worker_lifecycle -> app.services.watch_sources.fs_events` | b | same as above for `start_supervisor` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L60 | layers | `app.core.process_auth_settings -> app.services.auth_config_service` | b | the registration hook named for auth.approval | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L61 | layers | `app.core.settings_cache -> app.services.system_settings_service` | b | invert: the cache takes its loader from a registration at start-up instead of importing the private `_db_get_setting`. ENV-1 owns `system_settings_service.py`: BE-2 changes only `settings_cache` and the start-up registration | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L62 | no-api | `app.tasks.rediarize_task -> app.api.endpoints.files.reprocess_dispatch` | b+c | move `dispatch_task_by_name` with `STAGE_DISPATCHERS` and its six `_dispatch_*` helpers into `services/transcription/`, and in the same commit turn each helper's `.delay` on an imported task (`search_indexing_task`, `analytics`, `speaker_tasks`, `summarization`, `topic_extraction`, `speaker_clustering`) into a send by registered name; moving it as it is adds six services -> tasks violations | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L63 | layers | `app.tasks.rediarize_task -> app.api.endpoints.files.reprocess_dispatch` | b+c | move `dispatch_task_by_name` with `STAGE_DISPATCHERS` and its six `_dispatch_*` helpers into `services/transcription/`, and in the same commit turn each helper's `.delay` on an imported task (`search_indexing_task`, `analytics`, `speaker_tasks`, `summarization`, `topic_extraction`, `speaker_clustering`) into a send by registered name; moving it as it is adds six services -> tasks violations | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L64 | no-api | `app.tasks.speaker_merge_task -> app.api.endpoints.speakers_merge` | b | move the merge helpers the task calls (`_clear_speaker_video_cache` and the merge steps) into `services/speakers/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L65 | layers | `app.tasks.speaker_merge_task -> app.api.endpoints.speakers_merge` | b | move the merge helpers the task calls (`_clear_speaker_video_cache` and the merge steps) into `services/speakers/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L66 | no-api | `app.tasks.speaker_update_task -> app.api.endpoints.speaker_update` | b | move `trigger_retroactive_matching` with the six helpers it calls (`_snapshot_trigger`, `_load_candidates`, `_score_candidates`, `_persist_and_commit`, `_load_suggestion_speaker_documents`, `_push_speaker_documents`) and the notifier `_send_bulk_update_notification` of `api/endpoints/speaker_match_notify.py` into `services/speaker_matching/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L67 | layers | `app.tasks.speaker_update_task -> app.api.endpoints.speaker_update` | b | move `trigger_retroactive_matching` with the six helpers it calls (`_snapshot_trigger`, `_load_candidates`, `_score_candidates`, `_persist_and_commit`, `_load_suggestion_speaker_documents`, `_push_speaker_documents`) and the notifier `_send_bulk_update_notification` of `api/endpoints/speaker_match_notify.py` into `services/speaker_matching/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L68 | no-api | `app.tasks.speaker_update_task -> app.api.endpoints.speakers_profile_workflow` | b | move all eight names the task imports (`_load_speaker_profile_sync_payload`, `_handle_speaker_labeling_workflow`, `_clear_video_cache_for_speaker`, `_handle_profile_embedding_updates`, `_load_profile_speaker_names`, `_push_speaker_display_names`, `_push_speaker_profile_info`, `_update_opensearch_speaker_name`) into `services/speakers/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L69 | layers | `app.tasks.speaker_update_task -> app.api.endpoints.speakers_profile_workflow` | b | move all eight names the task imports (`_load_speaker_profile_sync_payload`, `_handle_speaker_labeling_workflow`, `_clear_video_cache_for_speaker`, `_handle_profile_embedding_updates`, `_load_profile_speaker_names`, `_push_speaker_display_names`, `_push_speaker_profile_info`, `_update_opensearch_speaker_name`) into `services/speakers/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L70 | layers | `app.services.ai_insights_companion -> app.tasks.topic_extraction` | b+c | send `extract_topics_task` by its registered name (`ai.extract_topics`) and move the plain function `send_topic_extraction_notification` into `services/notifications/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L71 | layers | `app.services.group_file_index_service -> app.tasks.search_file_field_tasks` | c | send `update_file_access_index` by its registered name (module-level import today) | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L72 | layers | `app.services.media_download_metadata -> app.tasks.transcription.probe_metadata` | b | `technical_metadata` uses `parse_media_date` and `parse_iso6709` from the sibling task modules: move `probe_metadata.py`, `metadata_extractor.py` and `geo_location.py` whole into `services/media/` (they import only `core.enums` and `engine_client`). JOB-1 ledger rows | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L73 | layers | `app.services.notification_service -> app.tasks.transcription.notifications` | b | move `get_file_metadata` into `services/notifications/notification_service.py` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L74 | layers | `app.services.task_recovery_retry -> app.tasks.transcription.notifications` | b | move `send_notification_via_redis` and the other senders of `tasks/transcription/notifications.py` (a service module: it imports 9 services) into `services/notifications/`; JOB-1 has the ledger row for that module | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L75 | layers | `app.services.transcription_retry -> app.tasks.transcription.cancellation` | b | move `finalize_cancelled_run` into `services/transcription/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L76 | layers | `app.services.transcription_retry -> app.tasks.transcription.hooks` | owner | `tasks/transcription/hooks.py` is the cloud-edition seam (`CLOUD_SEAM_VERSION`): `fire_transcription_complete` reads the registry `register_*` writes, so moving only half splits the state and moving the module changes the path the closed edition imports. Owner decides: move it whole and record a seam version bump, or keep the edge with a reason | owner | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L77 | layers | `app.services.transcription_retry -> app.tasks.transcription.notifications` | b | the move named for task_recovery_retry | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L78 | layers | `app.auth.approval -> app.services.auth_config_service` | b | invert: `core/auth_settings` is the one reader of the stored auth config; `services/auth` registers the database reader at start-up and `auth.approval` reads through `core/auth_settings` (one design for the approval, core.auth_settings and core.process_auth_settings edges) | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L79 | layers | `app.auth.email_verification -> app.services.email_service` | a | move `auth/email_verification.py` to `services/auth/` (ledger row): a mail flow with no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L80 | layers | `app.auth.invitations -> app.services.email_service` | a | move `auth/invitations.py` to `services/auth/` (ledger row): a mail flow with no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L81 | layers | `app.auth.ldap_auth -> app.services.idp_group_mapping_service` | b | move `reconcile_user` and the resolve helpers of `idp_group_mapping_service` into `app/auth/group_mapping.py` (they use auth and models); pass in the two service calls it makes. One change fixes the LDAP, OIDC and proxy edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L82 | layers | `app.auth.oidc.provisioning -> app.services.idp_group_mapping_service` | b | move `reconcile_user` and the resolve helpers of `idp_group_mapping_service` into `app/auth/group_mapping.py` (they use auth and models); pass in the two service calls it makes. One change fixes the LDAP, OIDC and proxy edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L83 | layers | `app.auth.password_reset -> app.services.email_service` | a | move `auth/password_reset.py` to `services/auth/` (ledger row): a mail flow with no foundation importer | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L84 | layers | `app.auth.proxy.provisioning -> app.services.idp_group_mapping_service` | b | move `reconcile_user` and the resolve helpers of `idp_group_mapping_service` into `app/auth/group_mapping.py` (they use auth and models); pass in the two service calls it makes. One change fixes the LDAP, OIDC and proxy edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L85 | no-api | `app.services.pipeline_plan_inputs -> app.api.deps_context` | b | move the active-organization lookup that `_active_organization_id` takes from `api/deps_context` into `services/access/request_context`; the dependency and the service import it there | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L86 | layers | `app.services.pipeline_plan_inputs -> app.api.deps_context` | b | move the active-organization lookup that `_active_organization_id` takes from `api/deps_context` into `services/access/request_context`; the dependency and the service import it there | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L87 | no-api | `app.services.storage_recovery_service -> app.api.endpoints.files.upload_dispatch` | b+c | move `dispatch_upload_pipeline` into `services/files/upload_dispatch.py`; in the same commit send `generate_thumbnail_task` by name and replace the import of the helper `tasks.transcription.dispatch_transcription_pipeline` (moved to a service, or a send by name), else the move adds two services -> tasks edges. One change fixes both edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L88 | layers | `app.services.storage_recovery_service -> app.api.endpoints.files.upload_dispatch` | b+c | move `dispatch_upload_pipeline` into `services/files/upload_dispatch.py`; in the same commit send `generate_thumbnail_task` by name and replace the import of the helper `tasks.transcription.dispatch_transcription_pipeline` (moved to a service, or a send by name), else the move adds two services -> tasks edges. One change fixes both edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L89 | no-api | `app.services.watch_sources.processing -> app.api.endpoints.files.upload_dispatch` | b+c | move `dispatch_upload_pipeline` into `services/files/upload_dispatch.py`; in the same commit send `generate_thumbnail_task` by name and replace the import of the helper `tasks.transcription.dispatch_transcription_pipeline` (moved to a service, or a send by name), else the move adds two services -> tasks edges. One change fixes both edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L90 | layers | `app.services.watch_sources.processing -> app.api.endpoints.files.upload_dispatch` | b+c | move `dispatch_upload_pipeline` into `services/files/upload_dispatch.py`; in the same commit send `generate_thumbnail_task` by name and replace the import of the helper `tasks.transcription.dispatch_transcription_pipeline` (moved to a service, or a send by name), else the move adds two services -> tasks edges. One change fixes both edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L91 | layers | `app.core.capabilities -> app.models.user` | b | annotate with a `Protocol` in `core/capabilities.py` that names the two attributes it reads; drop the `TYPE_CHECKING` import | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L92 | layers | `app.core.celery_metrics -> app.models.media` | b | move the two counts (`_count_in_flight`, the lease count) into `services/jobs/` repository functions; the metrics refresh that calls them moves with `backup_metrics` to `services/system/` | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L93 | layers | `app.core.infra_requeue_reset -> app.models.media` | b | move `_collect` (a MediaFile query) into a `services/jobs/` repository function passed in by its caller | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L94 | layers | `app.core.security -> app.models.user` | b | move `authenticate_user` (`db.query(User)`, `local_password_allowed`) out of `core/security.py` into `app/auth/direct_auth.py`; `core.security` keeps hashing and JWT. One change fixes these two edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L95 | layers | `app.core.task_replay -> app.models.media` | b | move `_mark_task_row` and `_task_row_is_terminal` into `services/jobs/` repository functions; `core/task_replay` receives them from its caller | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L96 | layers | `app.core.tenant_limits -> app.models.organization_policy` | a | move `core/tenant_limits.py` to `services/organizations/` (ledger row) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L97 | layers | `app.core.security -> app.auth.audit` | b | move the audit write of `verify_token` (function-level imports at `core/security.py:464-466`) to its caller in `app/auth/token_service.py`, which already imports `core.security`; `verify_token` returns the outcome | BE-2 | confirmed (edge present; core/security.py:464-466 function-level audit imports not re-read) |
| L98 | layers | `app.core.security -> app.auth.audit_events` | b | move the audit write of `verify_token` (function-level imports at `core/security.py:464-466`) to its caller in `app/auth/token_service.py`, which already imports `core.security`; `verify_token` returns the outcome | BE-2 | confirmed (edge present; core/security.py:464-466 function-level audit imports not re-read) |
| L99 | layers | `app.core.security -> app.auth.utils` | b | move `authenticate_user` (`db.query(User)`, `local_password_allowed`) out of `core/security.py` into `app/auth/direct_auth.py`; `core.security` keeps hashing and JWT. One change fixes these two edges | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L100 | layers | `app.models.user_llm_settings -> app.services.bedrock_settings` | b | move the public-view rendering (`_bedrock_public`) out of the model into `services/llm/` where the response is built. `tests/unit/test_import_contracts.py::test_stale_ignore_fails_the_contract` uses this ignored edge as its fixture: re-point it to a kept edge (K1) in the same commit | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L101 | models | `app.models.user_llm_settings -> app.services.bedrock_settings` | b | move the public-view rendering (`_bedrock_public`) out of the model into `services/llm/` where the response is built. `tests/unit/test_import_contracts.py::test_stale_ignore_fails_the_contract` uses this ignored edge as its fixture: re-point it to a kept edge (K1) in the same commit | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L102 | layers | `app.schemas.invitation -> app.auth.roles` | b | move `ROLE_USER` and `VALID_ROLES` (a constant table with no imports) to `core/`; `auth.roles` and the schema import it there | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L103 | layers | `app.schemas.user -> app.auth.password_policy` | b | `validate_password` is not pure (blocklist, context words, an HTTP pwned-count call): drop the `model_validator` from `schemas/user.py` and validate in the service that creates or updates the user. A schema does no I/O | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L104 | layers | `app.schemas.media -> app.services.ingest_artifacts.recorded_date_service` | b | move the pure `provenance_from_columns` into the schema module (or `utils/`); the service imports it from there | BE-2 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |
| L105 | layers | `app.utils.segment_postprocess -> app.transcription.boundary_resolver` | a | move `utils/segment_postprocess.py` to `services/diarization/` beside `boundary_resolver` (ledger rows) | BE-6 | confirmed (edge present in pyproject.toml under the stated contract with "removal planned" comment) |

### 3.2 The 40 entries kept by design

| # | Contract | Edge | Comment in the file | Why the edge is by design today | What would remove it | verified |
|---|---|---|---|---|---|---|
| K1 | layers | `app.models.media -> app.services.media_revocation` | TYPE_CHECKING-only annotation import (v0.6.1 revocation report): no ru | Annotation-only import under `TYPE_CHECKING`: no run-time edge, no cycle | BE-2 may move `MediaRevocationReport` (a dataclass) to `schemas/` and drop the line; not required | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K2 | models | `app.models.media -> app.services.media_revocation` | TYPE_CHECKING-only annotation import (v0.6.1 revocation report): no ru | Annotation-only import under `TYPE_CHECKING`: no run-time edge, no cycle | BE-2 may move `MediaRevocationReport` (a dataclass) to `schemas/` and drop the line; not required | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K3 | layers | `app.services.auto_label_service -> app.tasks.search_file_field_tasks` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K4 | layers | `app.services.content_hold_service -> app.tasks.erasure_reconciliation` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `notify_hold_released`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K5 | layers | `app.services.erasure_receipt.flow -> app.tasks.erasure_receipt_reverify` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K6 | layers | `app.services.media_download_thumbnails -> app.tasks.thumbnail` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K7 | layers | `app.services.privacy.label_reindex -> app.tasks.ingest_artifacts_task` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_file_facts`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K8 | layers | `app.services.privacy.label_reindex -> app.tasks.privacy_label_resync_task` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_file_facts`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K9 | layers | `app.services.privacy.policy_admin -> app.tasks.privacy_purge_task` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K10 | layers | `app.services.redaction.llm_guard -> app.tasks.redaction_task` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K11 | layers | `app.services.redaction.service -> app.tasks.redaction_task` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K12 | layers | `app.services.search.model_switch -> app.tasks.chunk_rebuild_task` | deliberate late binding: Celery task lookup (#1232 Lane A) | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K13 | layers | `app.services.search.model_switch -> app.tasks.reindex_task` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K14 | layers | `app.services.search.reindex_dispatch -> app.tasks.search_indexing_task` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K15 | layers | `app.services.speaker_label_backfill -> app.tasks.ingest_artifacts_task` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_file_facts`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K16 | layers | `app.services.speaker_rename_tracker -> app.tasks.rename_propagation_task` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_speaker_rename`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K17 | layers | `app.services.tag_service -> app.tasks.search_file_field_tasks` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K18 | layers | `app.services.takedown_service -> app.tasks.erasure_reconciliation` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `notify_hold_released`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K19 | layers | `app.services.task_recovery_post_transcription -> app.tasks.analytics` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K20 | layers | `app.services.task_recovery_post_transcription -> app.tasks.search_indexing_task` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K21 | layers | `app.services.task_recovery_post_transcription -> app.tasks.speaker_tasks` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K22 | layers | `app.services.task_recovery_post_transcription -> app.tasks.summarization` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K23 | layers | `app.services.task_recovery_post_transcription -> app.tasks.topic_extraction` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K24 | layers | `app.services.task_recovery_retry -> app.tasks.transcription` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_transcription_pipeline`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K25 | layers | `app.services.task_recovery_retry -> app.tasks.youtube_processing` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_transcription_pipeline`, which send a task: a module-level import would be a cycle | Move the helper into a service that sends by registered name; fix c alone leaves the edge (adversarial round) | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K26 | layers | `app.services.trash_service -> app.tasks.trash` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K27 | layers | `app.services.watch_sources.fs_events.dispatcher -> app.tasks.watch_source_tasks` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Fix c (send by registered name, `celery_app.send_task`) removes it; BE-2 decides per line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K28 | layers | `app.utils.file_hash -> app.services.file_availability` | upward import, function level: the one availability rule decides what  | Issue #1101: one availability predicate decides what counts as a live file; a second copy in `utils` would drift | Ledger row: `app.utils.file_hash` moves to `services/` (BE-6), the edge becomes services -> services and BE-6 deletes the line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K29 | utils | `app.utils.file_hash -> app.services.file_availability` | upward import, function level: the one availability rule decides what  | Issue #1101: one availability predicate decides what counts as a live file; a second copy in `utils` would drift | Ledger row: `app.utils.file_hash` moves to `services/` (BE-6), the edge becomes services -> services and BE-6 deletes the line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K30 | no-tasks | `app.utils.file_retry -> app.tasks.search_file_field_tasks` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Ledger row: `app.utils.file_retry` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K31 | layers | `app.utils.file_retry -> app.tasks.search_file_field_tasks` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Ledger row: `app.utils.file_retry` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K32 | utils | `app.utils.file_retry -> app.tasks.search_file_field_tasks` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Ledger row: `app.utils.file_retry` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K33 | layers | `app.utils.stats_helpers -> app.services.file_availability` | upward import, function level: trashed-file counts through the one ava | Issue #1101: one availability predicate decides what counts as a live file; a second copy in `utils` would drift | Ledger row: `app.utils.stats_helpers` moves to `services/` (BE-6), the edge becomes services -> services and BE-6 deletes the line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K34 | utils | `app.utils.stats_helpers -> app.services.file_availability` | upward import, function level: trashed-file counts through the one ava | Issue #1101: one availability predicate decides what counts as a live file; a second copy in `utils` would drift | Ledger row: `app.utils.stats_helpers` moves to `services/` (BE-6), the edge becomes services -> services and BE-6 deletes the line | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K35 | no-tasks | `app.utils.stuck_file_recovery -> app.tasks.transcription` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_transcription_pipeline`, which send a task: a module-level import would be a cycle | Ledger row: `app.utils.stuck_file_recovery` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K36 | layers | `app.utils.stuck_file_recovery -> app.tasks.transcription` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_transcription_pipeline`, which send a task: a module-level import would be a cycle | Ledger row: `app.utils.stuck_file_recovery` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K37 | utils | `app.utils.stuck_file_recovery -> app.tasks.transcription` | deliberate late binding: Celery task lookup | Function-level import of the dispatch helper(s) `dispatch_transcription_pipeline`, which send a task: a module-level import would be a cycle | Ledger row: `app.utils.stuck_file_recovery` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K38 | no-tasks | `app.utils.task_cancel -> app.tasks.transcription.cancellation` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Ledger row: `app.utils.task_cancel` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K39 | layers | `app.utils.task_cancel -> app.tasks.transcription.cancellation` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Ledger row: `app.utils.task_cancel` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |
| K40 | utils | `app.utils.task_cancel -> app.tasks.transcription.cancellation` | deliberate late binding: Celery task lookup | Function-level import at call time to send (or look up) a Celery task: the task module imports services, so a module-level import would be a cycle | Ledger row: `app.utils.task_cancel` moves to `services/` (BE-6); the line then sits in the layers contract as services -> tasks. Then fix c | confirmed (edge present in pyproject.toml under the stated contract, not marked "removal planned") |

## 4. Layout: domains, the move ledger, the route table

### 4.1 The domain list

`inventory/domains.tsv`: **45 domains**, one word each, used for `services/`, `api/endpoints/`,
`tasks/` (JOB-1) and `backend/tests/unit/` (TST-8). Built from the 24 `services/` packages and the
imports of the 443 flat modules:

1. Seed: the 24 existing packages. Two are not domains: `services/notes/` holds four Markdown notes
   (each moves into the domain it documents) and `services/protected_media_plugins/` holds one
   module (joins `media_sources`, moved whole). `services/transcript_realign/` has two modules and
   joins `transcripts`, moved whole: it depends on `redaction.spans` for one check and on the engine
   client, but its concern is a segment edit; this departs from "joins the domain it depends on
   most", for that reason.
2. Each flat module got a domain by name and docstring (rule table), then the rule was checked
   against the import graph (`ast`, 15,702 first-party import edges): the domain distribution of what
   the module imports and of what imports it. 125 modules disagreed with the import majority; each
   was read. 19 were changed (for example `speaker_reviews` to `voiceprint_upgrade`,
   `admin_quarantine` and the three `media_revocation*` modules to `takedown`,
   `speaker_attribute_migration` to `embeddings`); the others disagree only because they import
   shared infrastructure (`access`, `system`, `storage`, the `auth` endpoints package). The
   adversarial round checked 63 assignments and moved four more (`llm_speaker_id` to `llm`,
   `email_service` to `auth`, `dispatch_priority` to `jobs`, `speaker_match_errors` to
   `speaker_matching`); it disagreed weakly on `post_processing_status` (kept in `files`: its
   concern is "is this file finished").
3. New domains for clusters of flat modules: `access`, `accounts`, `audit`, `auth`, `backup`,
   `files`, `holds`, `jobs`, `llm`, `media`, `media_collections`, `media_sources`, `notifications`,
   `organizations`, `scim`, `speakers`, `storage`, `summaries`, `system`, `tags`, `takedown`,
   `transcription`, `transcripts`, `trash`. The four `api/endpoints` packages (`auth`, `chat`,
   `files`, `scim`, `tags`) keep their names, which are domain words.
4. Every domain has at least three modules after the moves, counting `services/` and
   `api/endpoints/` together (smallest: `notifications` 3; `media_collections` has 2 service
   modules and 5 endpoint modules).

Names: `jobs` (not `tasks`) for job listing and recovery, so `services/jobs` never reads as the
`app.tasks` layer; `media_collections` (not `collections`) so no package shadows the standard
library module.

### 4.2 The move ledger

`inventory/move-map.backend.tsv`: one row for each of the **1,621** tracked paths under
`backend/app` outside `tasks/` (checked against `git ls-files`; no path twice as `old`, no `new`
equal to any `old` or to a tracked path, no base name changed).

| Row kind | Rows | verified |
|---|---|---|
| `keep` | 1,122 | confirmed (move-map.backend.tsv status=keep 1122) |
| Flat module of `services/` (289) or `api/endpoints/` (154) to its domain | 443 | confirmed (443 rows: services flat 289 + api/endpoints flat 154, all moved) |
| `core/settings_*.py` to `core/settings/` (L1) | 11 | confirmed (11 core/settings\_\*.py rows moved) |
| `core/` modules imported by exactly one domain (`chat_flag_registry`, `chat_metadata_budget` to `chat`; `live_streaming_catalog`, `local_asr_precision` to `local_models`; `search_model_baselines` to `search`) | 5 | confirmed (5 core rows: chat\_flag\_registry, chat\_metadata\_budget, live\_streaming\_catalog, local\_asr\_precision, search\_model\_baselines) |
| Layering fix (a), section 3, plus `utils/rttm.py` (follows its one importer): `auth/{email_verification,invitations,password_reset}`, `core/{backup_metrics,tenant_limits}`, `utils/{file_hash,file_retry,gpu_stats,prompt_manager,segment_postprocess,stats_helpers,stuck_file_recovery,summary_settings,task_cancel,tenant_sharing,transcript_builders,transcript_comparison,user_settings_helpers,rttm}` | 19 | confirmed (19 rows: 3 auth + core backup\_metrics, tenant\_limits + 14 utils incl. rttm) |
| `app/transcription/` folded (section 2, task 2) | 8 moves, 3 `DELETE` | confirmed (11 rows under app/transcription: 8 moves + 3 DELETE) |
| `services/notes/*.md`, `services/protected_media_plugins/*`, `services/transcript_realign/*` | 10 | confirmed (10 rows under services/notes, protected\_media\_plugins, transcript\_realign) |
| **Moves / DELETE** | **496 / 3** | confirmed (499 non-keep rows = 496 moves + 3 DELETE; 1621 old\_path set equals git ls-files minus tasks/) |

`core/` and `utils/` modules imported by more than one domain, or by a foundation layer, are `keep`.
Six were imported by one domain plus tasks: three move for layering (`prompt_manager`,
`stuck_file_recovery`, `gpu_stats`), and three are `keep` because the domain of a task is JOB-1's
call: `core/stage_timing` (transcription and search tasks),
`utils/download_names` (`files` and `tasks/media_download`), `utils/task_secret_handoff` (`files` and
`tasks/youtube_processing`). The entry points named in plan 06 (`app.core.celery`,
`app.startup.migrate`, `app.internal_rpc`, `app.scripts.*`, `app.db.roles`) are `keep`.

`self_paths = yes` on 12 rows (`rg -l '__file__'`). One of them moves:
`services/tenant_stamp_backfill.py` (`Path(__file__).resolve().parents[2]` to an Alembic revision):
one level deeper, the path stops existing and the backfill fails only when it runs. BE-6 fixes that
line in the move commit (section 4.4).

What BE-6 must know beyond the rows:

- Every new domain folder gets an empty `__init__.py`; the `services/notes/` folder disappears.
- `api/router.py` keeps the route order: the route table (`route-table.json`) must be equal after
  each commit.
- `app.transcription` is a layer name in the `layers` contract of `backend/pyproject.toml`
  (`"services : transcription"`): the commit that empties the package removes it from the contract.
- `app.transcription` is also in the no-api contract's `source_modules` and in
  `backend/tests/unit/test_import_contracts.py:175`; leaving either makes `lint-imports` fail
  (`Module 'app.transcription' does not exist`, reproduced by the adversarial round).
- `scripts/engine_fixtures/gen_assembly_goldens.py`, `scripts/vendor_sim/transcript.py` and
  `backend/scripts/boundary_replay.py` import `app.transcription.*`. `segment_dedup.py` stays in
  the `app` package (`services/diarization/`): it imports `app.engine_client.text`, and its three
  consumers (the golden generator, its test, `boundary_replay.py`) need a dotted path the move tool
  can rewrite. It has no production importer; the owner decides when it goes.
- Nine `api/endpoints/<x>.py` rows become `api/endpoints/<x>/<x>.py`: the old module path is the new
  package path, so the move tool must match the exact module, not a prefix (ROOT-2).
- `services/protected_media_providers.py` loads its plugins from the string literal
  `PLUGIN_PACKAGE`; the move commit rewrites it (or derives it from the package's `__name__`).
- The adversarial round replayed every ledger move on the import graph and ran import-linter with
  unmatched-ignore alerting: **6 contracts kept, 56 ignore lines become unneeded (the 46 fix-a lines
  and 10 kept lines), 89 remain, none stale.**

### 4.3 The route table

`inventory/route-table.json`: **706 rows** (method, path, name) in registration order, read from
`app.main:app.router.routes` imported with `TESTING=True`: GET 320, POST 243, PUT 73, DELETE 58,
PATCH 11, WEBSOCKET 1. Registration is unconditional (no route is added under a setting), so the
table does not depend on the environment. 675 handlers are `def`, 31 `async def`. For BE-6's
snapshot test.

## 5. Files over 700 lines: one concern or several

**Where the parts land.** A split writes its parts into the package the move ledger gives the file
(section 4.2), not into a package named in the split plan below. Where the plan below names another
package, the ledger wins: `services/erasure_ledger_service.py` and the privacy group stay in
`services/privacy/` (the plan below proposes a `services/erasure/` package; `erasure_receipt` stays
its own domain), `services/minio_service.py` goes to `services/storage/` (agrees),
`services/profile_embedding_service.py` to `services/speakers/`, `services/file_cleanup_service.py`
to `services/files/`, `api/endpoints/summarization.py` to `api/endpoints/summaries/`,
`api/websockets.py` stays at `api/` (a package `api/websockets/` is allowed: `api/` is not a
domain-only folder). Splits run after BE-6 (phase 3a), so their paths are the ledger's.

A split also renames each part's logger (`getLogger(__name__)`): 103 lines of `backend/tests` pass a
literal `app.*` logger name to `caplog` (section 2, task 4), and a test asserting that a WARNING is
absent keeps passing against a logger nobody writes to. The split commit re-points those literals.

Tree: `.claude/worktrees/be-1` at `317e394d8`. Read-only. Paths are today's. After BE-6 a module
keeps its base name inside its domain folder, and `inventory/move-map.backend.tsv` is the authority
for the package. Where this file says "the domain package of X", BE-6's folder wins.

### Measured counts and the commands that produced them

| What | Count | Command (run in the tree) | verified |
|---|---|---|---|
| Python files in `backend/app` over 700 lines | **32** (same as the plan) | `git ls-files backend/app \| rg '\.py$' \| xargs wc -l \| sort -rn \| awk '$1>700 && $2!="total"'` | confirmed (32 files over 700 lines) |
| of which generated | 1 (`engine_client/_gen/engine_pb2_grpc.py`, 1846; "DO NOT EDIT", excluded by `scripts/guards/check_file_size.py:78`) | `head -1` of the file | confirmed (engine\_pb2\_grpc.py 1846, "DO NOT EDIT", excluded at check\_file\_size.py:78) |
| of which `tasks/` (handoff to JOB-1, no split plan) | 5 | same list | confirmed (5 tasks files over 700) |
| `core/constants.py` (BE-3, shape only) | 1 | same list | confirmed (core/constants.py 989) |
| judged here | **25**: **13 split** (7 BE-4, 6 BE-5), **12 leave** | this file | confirmed (7 BE-4 and 6 BE-5 splits, 12 leave: counted from the importer table) |
| files over the 1,000-line hard cap | 0 hand-written (`check_file_size.py:55` `CODE_CAP = 1000`; no `backend/app` row in `scripts/guards/baselines/file_size.txt`) | `rg -n 'backend/app/' scripts/guards/baselines/file_size.txt` → nothing | confirmed (check\_file\_size.py:55 CODE\_CAP = 1000; no backend/app row in baselines/file\_size.txt) |

So every split below is a cohesion decision, never a size one (`docs/design/file_size_policy.md`:
"a single-purpose file may stay long; a mixed-concern file is split").

Symbol lists: (a BE-1 scratch script, not kept) (AST, every
top-level def, class, constant, line range, and which other top-level names each one uses).
Importer counts: (a BE-1 scratch script, not kept).
It walks the AST of every tracked `.py` under `backend/` and `scripts/` and resolves relative
imports. One file counts once if it holds `from app.x.y import …`, `import app.x.y`, or the parent
form `from app.x import y`. "test str" is a test file that names `app.x.y` inside a string (`patch("app.x.y…")`,
`monkeypatch.setattr("app.x.y…")`). The script reproduces the plan's 309 / 82 for `models/media.py`
and `services/minio_service.py`.

#### Importer counts (all 32)

| File | lines | app | tests | scripts | test str | Verdict | Owner | verified |
|---|---|---|---|---|---|---|---|---|
| `engine_client/_gen/engine_pb2_grpc.py` | 1846 | 4 | 6 | 1 | 0 | generated, out of scope | none | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `core/constants.py` | 989 | 189 | 142 | 1 | 0 | BE-3 (shape below) | BE-3 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `auth/password_policy.py` | 888 | 12 | 9 | 0 | 2 | **split** | BE-4 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `api/websockets.py` | 885 | 3 | 14 | 0 | 0 (+ module-object use, see split) | **split** | BE-4 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/minio_service.py` | 873 | 82 | 64 | 3 | 52 | **split, runs alone** | BE-4 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `models/media.py` | 867 | 309 | 548 | 8 | 0 | **split, runs alone** | BE-4 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/erasure_ledger_service.py` | 860 | 8 | 18 | 0 | 3 | **split** | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/gdpr_erasure_service.py` | 852 | 3 | 28 | 0 | 11 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/privacy/purge_voiceprints.py` | 840 | 2 | 9 | 0 | 0 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/privacy/purge.py` | 814 | 13 | 22 | 0 | 0 | **split** | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/topic_extraction_service.py` | 803 | 2 | 13 | 0 | 1 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/profile_embedding_service.py` | 802 | 5 | 17 | 0 | 18 | **split** | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `api/endpoints/chat/messages.py` | 791 | 1 | 4 | 0 | 2 | **split** | BE-4 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `auth/audit.py` | 790 | 102 | 64 | 0 | 12 | **split** (only 1 app + 14 test files touched, see below) | BE-4 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `tasks/speaker_identification_task.py` | 788 | 1 | 16 | 0 | 2 | JOB-1 handoff | JOB-1 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `core/llm_providers.py` | 788 | 17 | 9 | 0 | 0 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/privacy/policy.py` | 782 | 29 | 42 | 0 | 3 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/redaction/service.py` | 778 | 13 | 17 | 0 | 16 | **split** | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `core/local_asr_catalog.py` | 777 | 21 | 26 | 2 | 0 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `tasks/watch_source_tasks.py` | 767 | 3 | 5 | 1 | 2 | JOB-1 handoff | JOB-1 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `engine_client/client.py` | 760 | 20 | 22 | 3 | 2 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/auth_config_service.py` | 748 | 6 | 33 | 0 | 4 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `api/endpoints/summarization.py` | 748 | 1 | 4 | 0 | 6 | **split** | BE-4 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `tasks/rediarize_task.py` | 746 | 3 | 16 | 0 | 2 | JOB-1 handoff | JOB-1 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `tasks/cleanup.py` | 737 | 1 | 11 | 0 | 1 | JOB-1 handoff | JOB-1 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `tasks/opensearch_integrity_task.py` | 736 | 2 | 8 | 0 | 3 | JOB-1 handoff | JOB-1 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `core/broker_orphans.py` | 730 | 5 | 6 | 0 | 4 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/search/chunk_retrieval.py` | 724 | 13 | 58 | 0 | 9 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/opensearch_service/client.py` | 710 | 62 (+46 through the package `__init__` re-export) | 49 (+52) | 1 (+3) | 17 | **split, runs alone** | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/chat/service.py` | 710 | 2 | 15 | 0 | 0 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/file_cleanup_service.py` | 707 | 11 | 29 | 0 | 8 | **split** | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |
| `services/chat/context_prep.py` | 702 | 1 | 13 | 0 | 0 | leave | BE-5 | confirmed (line count by wc -l and app/tests/scripts/test-str importer counts re-run by AST script: equal) |

"Runs alone" means BE-4 (or BE-5) splits that file in a commit that touches nothing else, after
the work items that own `scripts/` (SCR-1) and the test files (TST-3). That is the plan's order.

### Rules every split below follows (read once)

1. **Move code verbatim into the final package, then delete the old module: no shim, no re-export.**
   Re-point every importer and every `patch("…")` string in the same commit with BE-3's
   `scripts/dev/split-module-imports.py`. Patch the module whose caller reads the name
   (`file_size_policy.md` step 3).
2. **Module globals that get rebound or patched** (the trap that breaks a verbatim split). A part
   that does `from <new>.client import minio_client` binds its own copy of the name. A later
   rebind, or a test's `patch("<new>.client.minio_client")`, never reaches that copy. Three files
   have such globals:
   - `api/websockets.py:367` `redis_client`, rebound by `setup_redis` (`global`, line 379) and read
     by `websocket_endpoint` (line 817).
   - `services/opensearch_service/client.py:71` `opensearch_client`, rebound by
     `get_opensearch_client`. Today the package already reads it as `client.opensearch_client`.
   - `services/minio_service.py:118` `minio_client`, patched by 7 test files.

   In each case every new part reads the global through the defining module
   (`from app.services.storage import client as storage_client` … `storage_client.minio_client`),
   so one patch point stays valid.
3. **Names one part imports from another lose their underscore** (`file_size_policy.md` step 5).
   The maps below list them.
4. **`logger = logging.getLogger(__name__)`**: each new module gets its own logger, which renames
   the logger. Step 11 of BE-1 found no reader of logger names outside Python, so confirm that and
   go on. The exception is `auth/audit.py`, which uses the named logger `"audit"` (kept, see its split).
5. **Tests that use a module object** (`from app.api import websockets as ws_module` and then
   `ws_module.X` / `monkeypatch.setattr(ws_module, "X", …)`) do not show up in an `rg 'patch\('`
   search. Repoint them by symbol, using the map.

---

### Splits

#### 1. `auth/password_policy.py` (888): SEVERAL. Owner BE-4

The file holds three concerns that change for different reasons:
- **What a password must contain**: the tier/profile resolution, the composition, blocklist and
  breach checks (NIST SP 800-63B).
- **When a password may or must change**: minimum age and expiry (FedRAMP IA-5(1)(d)). The
  callers are `login_completion`, `users_self_service` and `admin_audit_logs`.
- **The reuse check**: its only production caller is `auth/password_history.py:107`, which
  already owns the DB side of history.

The three concerns share the settings properties on the `PasswordPolicy` singleton. That object
stays the single place settings are read, and both new parts read `password_policy.<property>`.
Package: `app/auth/`.

| New module | Top-level symbols | verified |
|---|---|---|
| `auth/password_policy.py` (kept) | `logger`, `SPECIAL_CHARACTERS`, `SPECIAL_CHARS_DISPLAY`, `PROFILE_BASIC`, `PROFILE_STANDARD`, `PROFILE_HARDENED`, `PROFILE_CUSTOM`, `VALID_PROFILES`, `PROFILE_ALIASES`, `canonical_profile`, `NIST_MIN_LENGTH`, `NIST_MIN_LENGTH_WITH_MFA`, `BASIC_MIN_LENGTH`, `NIST_MIN_ACCEPTED_MAX_LENGTH`, `NIST_DEFAULT_MAX_LENGTH`, `PRODUCT_CONTEXT_WORDS`, `DEFAULT_PASSWORD_MIN_AGE_HOURS`, `PasswordValidationResult`, `PasswordPolicy` (every property, `_COMMON_PATTERNS`, `_check_character_requirements`, `_check_personal_info`, `_check_common_patterns`, `_check_blocklist`, `_check_online_breach`, `validate_password`, `get_policy_requirements`), `password_policy`, `validate_password`, `get_policy_requirements` | confirmed (top-level names and PasswordPolicy members \_COMMON\_PATTERNS, \_check\_\* exist in password\_policy.py) |
| `auth/password_aging.py` (new) | `logger`. The methods `PasswordPolicy.min_age_remaining` (586-629), `expiry_cutoff` (631-655), `is_password_expired` (657-684) and `get_days_until_expiration` (686-718) become module functions. Their bodies stay verbatim except `self.` → `password_policy.`. Each merges with its same-named wrapper: `password_min_age_remaining` (842), `password_expiry_cutoff` (862), `is_password_expired` (802), `get_days_until_expiration` (821). That leaves one function per name and no method + wrapper pair. | confirmed (PasswordPolicy.min\_age\_remaining :586, expiry\_cutoff :631, is\_password\_expired :657, get\_days\_until\_expiration :686; wrapper password\_min\_age\_remaining :842) |
| `auth/password_history.py` (existing) | `PasswordPolicy.check_password_history` (501-584) becomes the module function `check_password_history(plain_password, password_history, verify_func)`. The wrapper `check_password_history` (776-799) merges into it. The unused `new_password_hash` parameter goes, and so do the two `# nosec B106` placeholder lines it needed (`password_policy.py:794`, `password_history.py:107`): one suppression and one dead parameter fewer. | confirmed (check\_password\_history method :501, wrapper :776, new\_password\_hash param :503, nosec placeholder :795) |

- Shared private helpers: none. Both new parts import the public singleton `password_policy`.
- Dependencies: `password_aging` → `password_policy`; `password_history` → `password_policy`
  (an existing edge). `password_policy` imports neither, so there is no cycle.
- Test-only today: the wrapper `check_password_history` (password_policy.py:776) has no app
  importer. Tests call it at `test_password_policy_controls.py:219` and
  `test_password_policy_mutants.py:310`. The merge above removes that test-only wrapper.
- Side effect: `scripts/run-mutation-tests.sh:127` maps `[password_policy]` to this file, and
  `scripts/mutation-baselines.tsv:87` records its survivor baseline. The two wrapper mutants
  (`mutmut_1`, `_9`) disappear with the wrapper, so the baseline must be re-measured. That row is
  owned by SCR-1 / the mutation lane: hand it over.

#### 2. `api/websockets.py` (885): SEVERAL. Owner BE-4

The file holds four concerns:
- the in-process socket registry and fan-out;
- the Redis pub/sub bridge that carries worker events to the sockets;
- handshake authentication and the origin policy;
- the `/ws` route itself.

Package: `app/api/websockets/`, with an empty `__init__.py`, unless BE-6 puts it elsewhere.
`api/router.py:6` changes from `from . import websockets` to `from .websockets import endpoint`
and `endpoint.router`. Route order is unchanged: it is one router.

| New module | Top-level symbols | verified |
|---|---|---|
| `connection_manager.py` | `logger`, `SESSION_REVOKED_CLOSE`, `SocketAuth`, `_socket_auth`, `WS_SEND_TIMEOUT_S`, `_Outbox`, `_new_send_queue`, `_close_quietly`, `ConnectionManager`, `manager` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `redis_bridge.py` | `logger`, `ADMIN_ONLY_EVENT_TYPES`, `redis_client`, `_subscriber_task`, `setup_redis`, `_dispatch_notification`, `redis_subscriber`, `publish_notification` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `handshake.py` | `logger`, `_try_authenticate_token`, `_local_claims`, `_normalize_origin`, `_request_origin`, `_may_receive_host_telemetry`, `_origin_is_allowed`, `_authenticate_in_session`, `_close_busy`, `_authenticate_in_pool`, `_BusyError`, `_authenticate_handshake` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `endpoint.py` | `logger`, `router`, `websocket_endpoint`, `_serve_authenticated`, `_receive_until` | confirmed (every named top-level symbol exists in the source file; AST check) |

- Names that cross modules and become public: `_authenticate_handshake`, `_local_claims`,
  `_may_receive_host_telemetry` and `_origin_is_allowed` (handshake → endpoint). `manager`,
  `SESSION_REVOKED_CLOSE` and `setup_redis` are already public.
- Dependencies: `endpoint` → `handshake`, `connection_manager`, `redis_bridge`; `redis_bridge` →
  `connection_manager`; `handshake` and `connection_manager` → none. No cycle.
- Global trap: `websocket_endpoint` reads `redis_client` (websockets.py:817), which `setup_redis`
  rebinds. It must read `redis_bridge.redis_client`.
- Importers: `main.py:97` (`manager`) and `api/endpoints/speaker_match_notify.py:32`
  (`publish_notification`). In 14 test files the module object is used as `ws_module.X` /
  `monkeypatch.setattr(ws_module, …)`, 22 setattr sites in all, and `rg patch(` finds none of
  them. `test_request_paths_use_one_session.py:81` keys the string
  `"app.api.websockets::_authenticate_in_session"`, which must become `…handshake::…`.
  `docs`/`CLAUDE.md` mentions: `api/CLAUDE.md:25,362,378`, `utils/websocket_notify.py:16`,
  `services/redis_cache_service.py:230`.

#### 3. `services/minio_service.py` (873): SEVERAL. Owner BE-4. Runs alone

The file holds six concerns:
- client construction (CA bundle, pool, probe and takedown clients);
- the storage error taxonomy;
- object read and write;
- presigned URLs (browser and server);
- the object-level compliance controls (legal hold, quarantine tag, reported removal);
- temporary preprocessing audio.

Package: `app/services/storage/`, the storage domain, together with `storage_backend`,
`storage_presign_identity` and `storage_versions` (BE-6).

| New module | Top-level symbols | verified |
|---|---|---|
| `storage/client.py` | `logger`, the statement `urllib3.disable_warnings(...)` (line 82), `_ca_bundle_path`, `shared_http_pool`, `minio_client`, `get_probe_client`, `get_takedown_client` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `storage/errors.py` | `STORAGE_CLIENT_ERRORS`, `STORAGE_UNAVAILABLE_ERRORS`, `storage_failure`, `refuse_no_media_key` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `storage/objects.py` | `logger`, `ensure_bucket_exists`, `upload_file`, `download_file`, `delete_file`, `delete_prefix`, `PRESIGNED_PUT_PART_SIZE`, `upload_file_tuned`, `object_exists_and_size`, `open_object_stream`, `_drain`, `range_read` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `storage/presigned.py` | `logger`, `get_file_url`, `get_presigned_download_url`, `get_internal_presigned_url`, `presigned_put_url` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `storage/object_controls.py` | `logger`, `set_object_legal_hold`, `TAG_READ_ACTION`, `TAG_WRITE_ACTION`, `QuarantineTagWrite`, `write_object_quarantine_tag`, `_TAG_WRITE_ATTEMPTS`, `_tags_with_quarantine`, `_carries_quarantine_tag`, `DELETE_ACTION`, `LIST_ACTION`, `remove_object_reported` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `storage/temp_audio.py` | `TEMP_PREPROCESS_PREFIX`, `_temp_audio_object_name`, `upload_temp_audio`, `download_temp_audio`, `cleanup_temp_audio` | confirmed (every named top-level symbol exists in the source file; AST check) |

- Shared private helpers: none cross modules. `_drain`, `_TAG_WRITE_ATTEMPTS`,
  `_tags_with_quarantine`, `_carries_quarantine_tag` and `_temp_audio_object_name` each stay with
  their only reader.
- Dependencies: `errors` and `client` are leaves. `objects` → `client`, `errors`. `presigned` →
  `objects` (`ensure_bucket_exists`), `client`, `errors`. `object_controls` → `client`.
  `temp_audio` → `client`, `objects` (`PRESIGNED_PUT_PART_SIZE`), `errors`. No cycle.
- Global trap: `minio_client` is read through `storage_client.minio_client` (rule 2). The test
  patch targets are `object_exists_and_size` ×18, `delete_file` ×13, `set_object_legal_hold` ×9,
  `range_read` ×7, `minio_client` ×7, `cleanup_temp_audio` ×6, `get_presigned_download_url` ×5,
  `get_internal_presigned_url` ×4, `get_file_url` ×4, `write_object_quarantine_tag` ×3,
  `get_probe_client` ×3, `download_temp_audio` ×2, `upload_temp_audio` ×1 and
  `presigned_put_url` ×1 (`rg -o 'app\.services\.minio_service\.\w+' backend/tests`). When a
  test patches the *reading* module instead (`patch("app.services.x.delete_file")`), its target
  is unchanged.
- `services/media_revocation_cache.py:115` imports `LIST_ACTION` and `QuarantineTagWrite`; both
  are in `object_controls`.
- Nit (fix while moving, separate commit): `range_read` builds a second logger
  `_logger = logging.getLogger(__name__)` inside the function (minio_service.py:833) beside the
  module `logger`.

#### 4. `models/media.py` (867): SEVERAL. Owner BE-4. Runs alone

`MediaFile` is one table of 607 lines of columns with no methods, and it stays whole. The other
four tables are their own entities. This package already gives per-file child tables their own
module (`file_facts.py`, `topic.py`, `pipeline_timing.py`, `pipeline_stage_record.py`,
`hidden_media.py`). `Task` is pipeline bookkeeping keyed by the Celery task id, not media.
Package: `app/models/`. Table and column definitions do not change. `models/__init__.py` must
import every new module (it already exports all five names; only the source lines change).

| New module | Top-level symbols | verified |
|---|---|---|
| `models/media.py` (kept) | `VOICEPRINT_CONSENT_STATES`, `TRASH_ORIGINS`, `MediaFile`, `exclude_open_live_files`, the statement `_register_infra_requeue_reset()` (line 867; it clears requeue counts on MediaFile status writes), and the `FileStatus` import, which `MediaFile.status` needs (line 109) | confirmed (every named top-level symbol exists in the source file; AST check) |
| `models/transcript_segment.py` | `TranscriptSegment`. It needs the `from sqlalchemy import text as sa_text` alias and its comment (media.py:22-25), because the class has a column named `text`. | confirmed (every named top-level symbol exists in the source file; AST check) |
| `models/comment.py` | `Comment` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `models/task.py` | `TASK_ACTIVE_INDEX`, `Task` (`__table_args__` uses plain `sqlalchemy.text`) | confirmed (Task, TASK\_ACTIVE\_INDEX exist; \_\_table\_args\_\_ is a class attribute) |
| `models/analytics.py` | `Analytics` | confirmed (every named top-level symbol exists in the source file; AST check) |

- Dependencies: every relationship is a string (`relationship("MediaFile", …)`) resolved through
  the mapper registry, and every `Mapped["X"]` annotation needs only a `TYPE_CHECKING` import.
  None of the five modules imports another at run time. `exclude_open_live_files` keeps its lazy
  `LiveSession` import, because `live_session` imports media.
- Importers touched: the files that import a moved class from `app.models.media` are 95 app + 204
  tests + 4 scripts. `from app.models import X` keeps working. The 283 app / 498 test importers of
  `MediaFile` are untouched.
- Re-export to end in the same lane (plan: no re-export). `media.py:35` re-exports `FileStatus`
  ("re-exported for backward compat"). Its importers are 71 app + 70 tests + 3 scripts. Repoint
  them to `app.core.enums` and update `models/CLAUDE.md` ("it still re-exports `FileStatus` (98
  importers)").
- Check: `test_schema_drift.py` (pending the wave run).
- Note for BE-9c, not part of this split: `exclude_open_live_files` is a query criterion inside
  a models module. `models/CLAUDE.md` says "Table/relationship definitions only".

#### 5. `services/erasure_ledger_service.py` (860): SEVERAL. Owner BE-5

The file holds three concerns:
- **The off-database journal**: file and object-storage backends, append and read, which the
  module docstring calls the copy a restore cannot roll back.
- **Ledger row writes**: request, outcome, resurrection, cancel, block, reopen and
  restore-from-journal.
- **Ledger read queries** for sweeps and the permission layer.

`restore_from_journal` stays with the writes because it inserts ledger rows. That keeps the
docstring's invariant true ("the only module that writes the erasure ledger"). Package: the
erasure domain package (`services/erasure/`, with `gdpr_erasure_*`, `erasure_*`, `erasure_receipt/`).

| New module | Top-level symbols | verified |
|---|---|---|
| `erasure/ledger_journal.py` | `logger`, `_JOURNAL_IO_ERRORS`, `JOURNAL_RELATIVE_PATH`, `journal_path`, `_journal_record`, `RECEIPT_JOURNAL_DIR`, `_journal_backend`, `journal_object_name`, `_journal_storage`, `_append_journal`, `_file_journal_records`, `_object_journal_records`, `append_receipt_line` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `erasure/ledger.py` | `logger`, `ERASURE_SLA_DAYS`, `reopen_entry`, `_iso`, `_restored_state`, `restore_from_journal`, `_numeric_counters`, `record_request`, `_completion_time`, `record_outcome`, `record_resurrection`, `cancel_request`, `block_request`, `_audit` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `erasure/ledger_queries.py` | `ADMIN_ACTOR_KINDS`, `owners_pending_removal`, `_is_open_grace`, `open_entries`, `due_grace_entries`, `completed_entries`, `index_check_entries`, `overdue_entries` | confirmed (every named top-level symbol exists in the source file; AST check) |

- Names that cross modules and become public: `_append_journal` (used by `record_request`,
  `cancel_request`, `block_request`), `_journal_backend`, `_file_journal_records` and
  `_object_journal_records` (used by `restore_from_journal`).
- Dependencies: `ledger` → `ledger_journal`; `ledger_queries` → models only. No cycle.
- Importers use the module-alias form `from app.services import erasure_ledger_service as ledger`
  and then `ledger.<name>`, in 7 modules: `removed_member_service`, `erasure_index_reconcile`,
  `gdpr_erasure_service`, `scheduled_erasure_service`, `erasure_receipt/receipt.py`, and the
  tasks `erasure_reconciliation` and `erasure_receipt_reverify`. `permission_queries.py:45`
  imports `owners_pending_removal`. The split tool must rewrite `ledger.X` attribute use. Test
  string refs: `audit_logger` ×3, which follows `_audit` into `ledger.py`.
- `gdpr_erasure_service.py:139` `ERASURE_SLA_DAYS = ledger.ERASURE_SLA_DAYS` is an alias, not a
  second value. It is not a defect; repoint it.

#### 6. `services/privacy/purge.py` (814): SEVERAL. Owner BE-5

The file holds three concerns:
- **The purge vocabulary and scope model**: `PurgeScope`, targets, reasons, per-store outcome.
  Ten modules read it, and five of them (`purge_voiceprints`, `purge_residual`,
  `purge_profile_scope`, `purge_file_guard`, `purge_pending`) can import `PurgeScope` only under
  `TYPE_CHECKING` or lazily, because `purge.py` imports them.
- **Running one purge pass**.
- **Reporting a purge**: the audit event and the Redis status record the UI reads.

Package: `app/services/privacy/`.

| New module | Top-level symbols | verified |
|---|---|---|
| `privacy/purge_scope.py` (leaf) | `VOICEPRINTS`, `INFERRED_GENDER`, `PURGE_TARGETS`, `ScopeKind`, `_SCOPE_KINDS`, `RETENTION`, `OPT_OUT`, `WITHDRAWAL`, `PROFILE_DELETE`, `PURGE_REASONS`, `PurgeScope`, `_id_chunks`, `POSTGRES`, `OPENSEARCH`, `TargetOutcome`, `SECOND_PASS_DELAY_SECONDS` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `privacy/purge.py` (kept) | `logger`, `_SPEAKER_BATCH`, `targets_still_enabled`, `_rowcount` (see dedupe), `purge_inferred_gender_postgres`, `refresh_cleared_speakers`, `_queue_reindexes`, `PassResult`, `run_purge_pass`, `_protection_counts`, `recompute_profiles` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `privacy/purge_report.py` | `logger`, `_EVENT_FOR_TARGET`, `audit_purge`, `purge_audit_event_types`, `_RECORD_KEY`, `_RECORD_TTL_SECONDS`, `write_record`, `read_record` | confirmed (every named top-level symbol exists in the source file; AST check) |
| delete, do not move | `RESIDUAL_KEYS` (purge.py:700): no reader anywhere. `rg -n '\bRESIDUAL_KEYS\b' backend scripts` → that line only. Owner BE-7. | confirmed (RESIDUAL\_KEYS at purge.py:700; rg -w RESIDUAL\_KEYS over backend and scripts finds that line only) |

- `SECOND_PASS_DELAY_SECONDS` goes in the leaf so that `purge_pending` can import its three needs
  (`purge_scope`, `purge_report`, and this constant) at the top level. Its lazy
  `from app.services.privacy import purge` (purge_pending.py:161, 232) then goes away, and with
  it the purge ↔ purge_pending cycle. `PurgeScope`'s own lazy imports of `purge_profile_scope`,
  `purge_file_guard` and the models (inside methods) stay as they are. They run at call time, not
  import time, so the leaf has no import-time edges.
- Dependencies: `purge` → `purge_scope`, `purge_voiceprints`, `purge_residual`, `purge_pending`;
  `purge_report` → `purge_scope`; `purge_pending` → `purge_scope`, `purge_report`. No cycle.
- Importers use both forms: `from app.services.privacy import purge` + `purge.X` (in
  `tasks/privacy_purge_task.py`, `tasks/voiceprint_retention.py`, `privacy/profile_lifecycle.py`,
  `privacy/purge_pending.py`) and direct imports (in `api/endpoints/privacy.py`,
  `api/endpoints/org_admin_policy.py`, `privacy/policy_admin.py`, `privacy/file_consent.py`,
  `privacy/identity_reverify.py`). The two task modules belong to JOB-3, which follows BE-5 in
  the plan's order.
- Duplicate to merge (BE-7, or BE-5 in the same lane, separate commit): `_rowcount` exists twice
  with an identical body, at `purge.py:374` and `purge_voiceprints.py:123`. Keep one public
  `rowcount` in `purge_voiceprints.py`, which `purge.py` already imports.

#### 7. `services/profile_embedding_service.py` (802): SEVERAL. Owner BE-5

The file holds two concerns:
- **Maintaining a profile's averaged voiceprint**: recompute, store, batch, policy gate.
- **Searching profiles by similarity**: kNN against the profile index. Its callers are
  `speaker_matching/match_queries.py:143` and `api/endpoints/speaker_profiles_matching.py:217`.

Package: the speakers domain package that BE-6 gives this file (same package, new module).

| New module | Top-level symbols | verified |
|---|---|---|
| `profile_embedding_service.py` (kept) | `logger`, `ProfileEmbeddingRecomputeError`, `_clear_profile_embedding_from_opensearch`, `_store_profile_embedding_to_opensearch`, `_collect_speaker_embeddings`, `_calculate_average_embedding`, `_profile_embedding_decision`, `_ProfileState`, `_MemberRef`, `_process_profile_with_no_speakers`, `_mark_emptied`, `_process_profile_with_embeddings`, `_not_recomputed`, `_consenting_member_speakers`, `_member_embeddings`, `_discard_orphaned_profile_document`, `_write_profile_embedding_state`, `ProfileEmbeddingService` (methods `update_profile_embedding`, `_group_speakers_by_profile`, `_process_single_profile_in_batch`, `profiles_off_by_policy`, `batch_update_profile_embeddings`) | confirmed (ProfileEmbeddingService methods update\_profile\_embedding :457, \_group\_speakers\_by\_profile :566, batch\_update\_profile\_embeddings :630 etc. exist) |
| `profile_similarity.py` (new) | `logger`, `_check_opensearch_profile_prerequisites`, `_check_profiles_exist_in_opensearch`, `_execute_knn_search`, `_extract_matches_from_response`, and `ProfileEmbeddingService.calculate_profile_similarity` (733-802), which becomes the module function `calculate_profile_similarity` | confirmed (calculate\_profile\_similarity :733) |
| shared, moves down | `_OPENSEARCH_ERRORS` (line 46, `(*CLUSTER_UNAVAILABLE_ERRORS, OpenSearchUnavailableError)`) is used by both parts. It becomes a public `OPENSEARCH_CALL_ERRORS` in `opensearch_service/client.py`, beside `CLUSTER_UNAVAILABLE_ERRORS`, and both parts import it. It is the only such tuple in `backend/app` (`rg` → 1 hit). | corrected: the identical tuple (\*CLUSTER\_UNAVAILABLE\_ERRORS, OpenSearchUnavailableError) is unique (profile\_embedding\_service.py:46), but a different \_OPENSEARCH\_ERRORS tuple also exists at tasks |
| delete, do not move | `ProfileEmbeddingService.get_profile_embedding` (702-730). No caller in `backend/` or `scripts/`: the only `get_profile_embedding` references in tests patch `app.services.opensearch_service.get_profile_embedding`, a different function. Owner BE-7. | confirmed (get\_profile\_embedding method at :702; no ProfileEmbeddingService.get\_profile\_embedding caller; tests patch app.services.opensearch\_service.get\_profile\_embedding) |

- Dependencies: `profile_similarity` → `opensearch_service`; `profile_embedding_service` →
  `opensearch_service`. Neither imports the other, so there is no cycle.
- Test string refs (18 files): `ProfileEmbeddingService` ×11 (repoint the
  `calculate_profile_similarity` ones), `get_speaker_embedding` ×4,
  `_process_profile_with_embeddings`, `file_ids_in_scope`, `declined_file_ids`,
  `_clear_profile_embedding_from_opensearch`.

#### 8. `api/endpoints/chat/messages.py` (791): SEVERAL. Owner BE-4

The file holds two concerns:
- **Message turns**: list, send, regenerate, edit, cancel.
- **Pre-flight budget estimates**: `POST /context/estimate`, `GET /answer-budget`. They advise
  the picker and the settings panel and touch no message.

Package: `app/api/endpoints/chat/`.

| New module | Top-level symbols | verified |
|---|---|---|
| `chat/messages.py` (kept) | `logger`, `router`, `STREAM_HEADERS`, `CHAT_TURN_LIMIT`, `CHAT_CANCEL_LIMIT`, `_serialize_message`, `_history_for_prompt`, `list_messages`, `_apply_source_policy`, `_drop_invalid_citations`, `_prepare_turn`, `_streaming_response`, `send_message`, `regenerate`, `MessageEdit`, `edit_message`, `cancel_message` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `chat/budget.py` (new) | `logger`, `router`, `_ESTIMATED_TOKENS_PER_FILE`, `_estimate_warning_level`, `estimate_context`, `answer_budget` | confirmed (every named top-level symbol exists in the source file; AST check) |
| shared, moves to `chat/common.py` (existing) | `_resolve_chat_llm` (656-673), used by `_prepare_turn` and `answer_budget`, becomes public `resolve_chat_llm` beside `resolve_llm_config_id` | corrected: \_resolve\_chat\_llm def starts at messages.py:658 and ends near :672 (stated 656-673); used by \_prepare\_turn (:299) and answer\_budget (:775) |

- Dependencies: `messages` → `common`; `budget` → `common`. No cycle.
- Route order: `chat/__init__.py` includes `messages.router`. Include `budget.router` right
  after it, and the two budget routes keep their place at the end of the messages block. The
  route-table snapshot is then equal.
- Test string refs: `count_scope_files` ×1, read by `estimate_context`, so it moves to `budget`.

#### 9. `auth/audit.py` (790): SEVERAL. Owner BE-4

The file holds two concerns:
- **What an audit event is and where its line goes**: the AU-3 fields, actor and target, JSON
  or CEF, the `log_*` helpers.
- **The OpenSearch sink**: client construction, index mapping, ensure-index, single-document
  and bulk delivery with retry classes, the fallback file. Both the request path (`log` →
  `_record_in_sink`) and the outbox relay (`deliver_many`) use it.

Package: `app/auth/`.

| New module | Top-level symbols | verified |
|---|---|---|
| `auth/audit.py` (kept) | `AuditLogger`, keeping `__init__` (logger and handler setup, `async_recorder`, and the `sink` it builds), `log`, `_record_in_sink`, `build_event`, `_format_json`, `_format_cef`, `_write_line`, `deliver_many`, `log_login_success`, `login_success_event`, `log_login_failure`, `log_logout`, `log_mfa_event`, `log_password_change`, `log_account_lockout`, `log_token_refresh`, `log_admin_action`; plus `audit_logger` and `request_org_id` | confirmed (AuditLogger methods exist; async\_recorder attr :118; logger "audit" :111) |
| `auth/audit_sink.py` (new) | `_AUDIT_WRITE_TIMEOUT_SECONDS`, `_AUDIT_BULK_TIMEOUT_SECONDS`, `_RETRYABLE_ITEM_STATUSES`, `_audit_index_name`, `DeliveryResult`, `AuditSinkUnavailableError`, `_TYPED_FIELDS`, `_AUDIT_PROPERTIES`, `_event_time`, and a new class `AuditSink` that holds the AuditLogger methods `_build_client`, `_get_opensearch_client`, `_get_drain_client`, `_write_fallback_log`, `_index_to_opensearch`, `_ensure_index`, `_add_typed_fields`, `_bulk_create` and the state `_opensearch_client`, `_drain_client`, `_known_indices` | corrected: the sink-method list exists on AuditLogger (\_build\_client :131, \_get\_opensearch\_client :147, \_get\_drain\_client :155, \_write\_fallback\_log :201, \_index\_to\_opensearch :221, \_ensure\_index |

- Measured method dependencies (AST): no sink method calls an event method. The event side calls
  the sink only from `_record_in_sink` (→ `_index_to_opensearch`) and from `deliver_many` (→
  `_bulk_create`). That is a clean seam.
- Named logger: `AuditSink` uses `logging.getLogger("audit")`, the handler `AuditLogger.__init__`
  configures. It does not use `__name__`.
- Names that cross modules and become public: `_audit_index_name` (also imported by
  `services/audit_index_retention.py:5` and by 4 tests) and `_AUDIT_PROPERTIES` (2 integration
  tests).
- Dependencies: `audit` → `audit_sink`; `audit_sink` → `audit_events`, settings. No cycle.
- Touched: most of the 102 app importers use `audit_logger`, which stays. The split itself
  touches `services/audit_outbox` (`AuditSinkUnavailableError`, `DeliveryResult`),
  `audit_index_retention.py`, and 14 test files with 39 sites that reach sink internals on
  `audit_logger` (`_opensearch_client`, `_known_indices`, `_index_to_opensearch`, `_bulk_create`,
  …). Those become `audit_logger.sink.X`.
- Re-export to end in the same lane: `audit.py:24-25` re-exports `AuditEventType` and
  `AuditOutcome` from `audit_events`. 6 + 9 app and 14 + 4 test importers take them from
  `app.auth.audit`. Repoint them to `app.auth.audit_events`.

#### 10. `api/endpoints/summarization.py` (748): SEVERAL. Owner BE-4

The file holds two concerns:
- **Summaries** of a file: trigger, read, export (redacted), delete.
- **LLM speaker-identification suggestions**: `POST /files/{file_uuid}/identify-speakers`, which
  starts `identify_speakers_llm_task`. It shares no helper with the summary handlers.

Package: `app/api/endpoints/` (BE-6's domain for speakers / LLM suggestions).

| New module | Top-level symbols | verified |
|---|---|---|
| `summarization.py` (kept) | `logger`, `router`, `trigger_summarization`, `_summarize_preconditions`, `_start_summarization`, `_queue_topic_companion`, `get_file_summary`, `export_summary`, `_redacted_summary`, `delete_summary` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `speaker_identification.py` (new) | `logger`, `router`, `identify_speakers`, `_identify_speakers_preconditions` | confirmed (every named top-level symbol exists in the source file; AST check) |

- Mount: `api/router.py:467` mounts summarization with `prefix="/files", tags=["summarization"]`.
  Mount the new router with the same prefix and tags, so the OpenAPI document is equal, and on
  the line right after. The route-table order then moves `POST
  /files/{file_uuid}/identify-speakers` from before `DELETE /files/{file_uuid}/summary` to after
  it. The two differ in method and path and cannot shadow each other. Accept the one-line
  snapshot diff with that reason.
- Test patch strings: `is_llm_available` ×5 (`test_auto_llm_optouts.py:213` patches it for
  identify-speakers, so repoint it to the new module) and `identify_speakers_llm_task.delay` ×1
  (`test_auto_llm_optouts.py:216`) move. `summarize_transcript_task`, `summary_in_flight`,
  `mark_summary_*` and `_queue_topic_companion` stay.
- **LIVE DEFECT found while mapping.** It is a separate commit, before the split, owner BE-4.
  `summarization.py:623`: `identify_speakers` health-checks
  `is_llm_available(user_id=user_id, task=LLMTask.SUMMARY)`, but the task it starts resolves
  `LLMTask.SPEAKER_SUGGESTIONS` (`tasks/speaker_identification_task.py:275`), and
  `api/endpoints/files/bulk_action_handlers.py:283` checks `SPEAKER_SUGGESTIONS` for the same job.
  - When it happens: only with a per-task LLM assignment (`llm_task_assignment`, v490) that
    differs between `summary` and `speaker_suggestions`. With the default (no assignments) both
    fall back to the same connection.
  - Effect: a false 503 when the summary connection is down and the speaker one is fine, or a
    task queued against a dead connection in the opposite case.
  - Fix: `task=LLMTask.SPEAKER_SUGGESTIONS`, plus a test that assigns two connections and fails
    before the fix.
  - Repro: `rg -n 'LLMTask\.' backend/app/api/endpoints/summarization.py backend/app/tasks/speaker_identification_task.py`.

#### 11. `services/file_cleanup_service.py` (707): SEVERAL. Owner BE-5

The file holds two concerns:
- **The canonical destroy of one media file**, `purge_media_file` and its phases.
- **Scrubbing chat citations** that name destroyed files. That is a chat concern, called from
  six places: `file_cleanup_cycle.py:29`, `gdpr_erasure_steps.py:28`,
  `user_deletion_service.py:419`, `trash_purge.py:174`, `tasks/cleanup.py:541`,
  `tasks/chat_retention.py:46`.

Package: `app/services/chat/` (chat domain).

| New module | Top-level symbols | verified |
|---|---|---|
| `file_cleanup_service.py` (kept) | `logger`, `delete_file_storage_artifacts`, `_refresh_surviving_centroids`, `_load_purge_plan`, `_speaker_impact_of_file`, `_purge_external_copies`, `forget_engine_state`, `_clear_reindex_coordination_keys`, `PURGE_ABORTED_AFTER_DESTROY`, `_lock_and_recheck`, `purge_media_file`, `_apply_chat_policy`, `_stopped`, `auto_delete_media_file` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `chat/citation_scrub.py` (new) | `scrub_chat_citations`, `_CITATION_PROBE_CHUNK`, `_rewrite_citations`, `scrub_orphaned_citations`, `scrub_deferred_citations` | confirmed (every named top-level symbol exists in the source file; AST check) |

- Dependencies: `file_cleanup_service` → `chat/citation_scrub`. Nothing under `services/chat/`
  imports `file_cleanup_service` today (`rg -n file_cleanup_service backend/app/services/chat/`
  → nothing), and the scrub functions use no purge helper (AST). No cycle.
- Tests: the 8 `patch("app.services.file_cleanup_service._cleanup_opensearch_for_file")`
  targets stay valid. That name is imported at line 25 and read by `_purge_external_copies`,
  which stays. The CLAUDE.md mentions to update are `db/CLAUDE.md:143` and `db/chat_indexes.py:7`
  ("the probe `scrub_chat_citations` runs").

#### 12. `services/opensearch_service/client.py` (710): SEVERAL. Owner BE-5. Runs alone

The file holds three concerns:
- **The client and its low-level index primitives**, as its docstring says.
- **Tenant scoping for speaker kNN reads**: a Postgres-backed, TTL-cached org-file lookup.
- **kNN health**: error classification, the probe and its cache.

Package: `app/services/opensearch_service/`, which is already split by concern into 15 modules.

| New module | Top-level symbols | verified |
|---|---|---|
| `client.py` (kept) | `logger`, `OpenSearchUnavailableError`, `CLUSTER_UNAVAILABLE_ERRORS`, `OPENSEARCH_CALL_ERRORS` (new, from split 7), `opensearch_client`, the `if not settings.OPENSEARCH_ENABLED:` block (line 72), `get_opensearch_client`, `call_idempotent_write`, `_is_alias`, `_get_alias_target`, `_safe_index_exists`, `_get_index_embedding_dimension`, `query_embedding_dimension_mismatch`, `_resolve_concrete_index`, `_supports_ann_search` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `speaker_tenancy.py` (new) | `logger`, `_ORG_FILES_TTL_SECONDS`, `_ORG_FILES_CAP`, `_ORG_FILES_CACHE_MAX_ENTRIES`, `_org_files_cache`, `_org_files_cache_lock`, `_org_file_ids_of`, `_speaker_org_filter_clauses` | confirmed (every named top-level symbol exists in the source file; AST check) |
| `knn_health.py` (new) | `logger`, `_ANN_UNSUPPORTED_MARKER`, `_CORRUPTION_ERROR_TYPES`, `_WRONG_MAPPING_REASON`, `_error_types_and_reasons`, `_is_index_corruption_error`, `_is_unhealthy_index_error`, `KnnProbeResult`, `probe_knn_health`, `_knn_health_cache`, `KNN_HEALTH_CACHE_TTL_SECONDS`, `probe_knn_health_cached`, `reset_knn_health_cache` | confirmed (every named top-level symbol exists in the source file; AST check) |

- Names that cross modules and become public: `_speaker_org_filter_clauses` (5 app + 3 test
  importers, plus the package re-export), `_is_index_corruption_error` (4 app),
  `_is_unhealthy_index_error` (1), and the client primitives that `knn_health` calls:
  `_safe_index_exists`, `_resolve_concrete_index`, `_supports_ann_search`,
  `_get_index_embedding_dimension`.
- Dependencies: `knn_health` → `client`; `speaker_tenancy` → models and the shared search-plane
  tenancy helper, not `client`. No cycle.
- Global trap: every part reads `client.opensearch_client` through the module (rule 2). The 20
  test patches of `app.services.opensearch_service.client.opensearch_client` then stay valid. The
  2 patches of `…client.time.sleep` (`test_search_index_retry_1182.py:110,121`) belong to
  `call_idempotent_write`, which stays in `client`: unchanged.
- Package facade: `opensearch_service/__init__.py:36-46` re-exports eleven names from `client`.
  Its source lines must change in the same commit, and 46 app + 52 test + 3 script files import
  client names through it. Deleting the facade is a separate decision, not part of this split.

#### 13. `services/redaction/service.py` (778): SEVERAL. Owner BE-5

The file holds two concerns:
- **Detection orchestration** (`RedactionService`): run the detectors, cache the spans, defer to
  the engine or the LLM, mark stale, rescan. It uses the DB, Celery and the engine.
- **The read-time mask**: `mask_segment` and `is_segment_toxic`. These are pure functions of
  (text, cached spans, config) with no DB, called at 16 display and export sites in 13 app
  modules.

Package: `app/services/redaction/`. Its `__init__` docstring already names "the read-time
masker" (`spans.apply_redactions`) as a separate part.

| New module | Top-level symbols | verified |
|---|---|---|
| `redaction/service.py` (kept) | `logger`, the statement `logger.addFilter(MessageFreeTracebackFilter())` (line 41), `RedactionService` without `mask_segment` and `is_segment_toxic` | confirmed (rg: logger.addFilter at service.py:41) |
| `redaction/read_mask.py` (new) | `RedactionService.mask_segment` (732-771) and `RedactionService.is_segment_toxic` (774-778), which become module functions (they are `@staticmethod` today) | confirmed (mask\_segment def at 732, is\_segment\_toxic 774-778 in redaction/service.py; both staticmethod) |

- Dependencies: `read_mask` → `spans`, `detectors` (wordlist), `core.redaction_config`.
  `service.py` does not call either function (`rg` → definitions only). No cycle.
- Touched: 13 app files and 16 test files (`rg -l 'mask_segment|is_segment_toxic'`). Of the 72
  `patch("…redaction.service.RedactionService…")` strings, only those on the two moved methods
  change.

---

### Leave (one concern each)

| File | The one concern | Owner if reopened | verified |
|---|---|---|---|
| `services/gdpr_erasure_service.py` | The **order** of the erasure steps for each subject kind: user, org member, organization, file. The steps themselves already live in `gdpr_erasure_steps` / `gdpr_voiceprint_erasure`. The docstring ("Layout") records that the order is defined only here, and that tests patch the steps through this module's globals. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `services/privacy/purge_voiceprints.py` | The voiceprint half of a privacy purge: choose the targets from Postgres, revert or delete the rows, then delete the matching OpenSearch documents. The 50-line OpenSearch tail consumes `VoiceprintTargets` and is not a second concern. (`_rowcount` duplicate: see split 6.) | BE-5 | confirmed (file exists; docstring fact re-read) |
| `services/topic_extraction_service.py` | LLM tag and collection suggestions for one file: read, provider round trip with no session open, persist, apply the accepted ones. The three-phase shape is documented as load-bearing in the class docstring. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `core/llm_providers.py` | The LLM provider registry: one `ProviderSpec` per provider plus tiny accessors, pure data. The docstring says "a new provider is one entry here". | BE-5 | confirmed (file exists; docstring fact re-read) |
| `services/privacy/policy.py` | THE privacy decision (`privacy/CLAUDE.md:9`): layers ANDed, file and profile layers, and its three enforcement tiers, including the cached write backstop. The docstring lists the tiers as one design. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `core/local_asr_catalog.py` | The one catalog of local ASR models plus lookup. Stdlib only on purpose (docstring), and the engine catalog generator reads it. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `engine_client/client.py` | The gRPC client of ot-engine: one channel per process and per target, bounded calls, typed failures. Fleet routing already lives in `dispatch.py`. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `services/auth_config_service.py` | The `auth_config` store: typed read, encrypted write, audit, bulk-by-category, env import, status. SQL placement is BE-9's matter, not a split. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `core/broker_orphans.py` | Find and recover transcription deliveries held by a dead worker (Redis `unacked` vs liveness leases). It is not one of JOB-1's five Celery modules. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `services/search/chunk_retrieval.py` | Chunk-plane retrieval for RAG: pool sizing, the hybrid body, chunk and digest retrieval, and the per-file diversity pass over the retrieved hits. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `services/chat/service.py` | One chat turn's stream: `stream_reply` plus its keepalive and teardown helpers. The SSE frame names are a frozen contract. | BE-5 | confirmed (file exists; docstring fact re-read) |
| `services/chat/context_prep.py` | Preparing one turn's context: rewrite, route, retrieve, mask. The phases are implemented in the siblings, and the docstring says so. | BE-5 | confirmed (file exists; docstring fact re-read) |

### `core/constants.py` (989): BE-3

Not mapped here, as the brief says. Shape: about 365 top-level names (AST count of
assignments, defs and classes: 365). They go to `core/constants/<domain>.py`, by the domain words
of `inventory/domains.tsv`, with an empty `__init__.py`, as in BE-3's plan. The file's own section
headers already name the seams:
- upload, thumbnails, avatar;
- speaker matching and clustering;
- health/readiness and dependency bounds;
- storage and takedown;
- recording;
- OpenSearch, search and RAG, did-you-mean;
- content-access audit;
- playback;
- reindex debounce;
- WebSocket notification types (search, embedding migration, clustering, attributes, integrity,
  sharing, trash);
- progress and post-processing states;
- LLM tokens and stream;
- the transcription defaults.

### Handoff to JOB-1 (`tasks/`, no split plan)

| File | lines | app | tests | scripts | test str | verified |
|---|---|---|---|---|---|---|
| `tasks/speaker_identification_task.py` | 788 | 1 | 16 | 0 | 2 | confirmed (lines, app, tests, scripts importer counts re-run by AST: exact; 'test str' column not reproduced) |
| `tasks/watch_source_tasks.py` | 767 | 3 | 5 | 1 | 2 | confirmed (lines, app, tests, scripts importer counts re-run by AST: exact; 'test str' column not reproduced) |
| `tasks/rediarize_task.py` | 746 | 3 | 16 | 0 | 2 | confirmed (lines, app, tests, scripts importer counts re-run by AST: exact; 'test str' column not reproduced) |
| `tasks/cleanup.py` | 737 | 1 | 11 | 0 | 1 | confirmed (lines, app, tests, scripts importer counts re-run by AST: exact; 'test str' column not reproduced) |
| `tasks/opensearch_integrity_task.py` | 736 | 2 | 8 | 0 | 3 | confirmed (lines, app, tests, scripts importer counts re-run by AST: exact; 'test str' column not reproduced) |

Splits 6, 11 and the ledger split touch these task modules as importers:
- `tasks/privacy_purge_task.py` and `tasks/voiceprint_retention.py` use `purge.X`.
- `tasks/cleanup.py:541` and `tasks/chat_retention.py:46` import the scrub functions.
- `tasks/erasure_reconciliation.py` and `tasks/erasure_receipt_reverify.py` use `ledger.X`.

So JOB-3 follows BE-5, as planned.

### Incidental findings (each with owner)

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `api/endpoints/summarization.py:623` | `identify_speakers` LLM availability check | LIVE DEFECT (non-default config: different per-task LLM assignments for `summary` and `speaker_suggestions`) | `rg -n 'LLMTask\.' backend/app/api/endpoints/summarization.py backend/app/tasks/speaker_identification_task.py backend/app/api/endpoints/files/bulk_action_handlers.py`: 623 uses `SUMMARY`, while the task (275) and the bulk path (283) use `SPEAKER_SUGGESTIONS` | `task=LLMTask.SPEAKER_SUGGESTIONS`, plus a red-then-green test with two assigned connections | BE-4 (separate commit before split 10) | confirmed (fixed on phase-0 by ccadc7aa7) |
| `services/privacy/purge.py:700` | `RESIDUAL_KEYS` | dead (no reader) | `rg -n '\bRESIDUAL_KEYS\b' backend scripts` → only the definition | delete | BE-7 | confirmed (rg -nw RESIDUAL\_KEYS = definition only, purge.py:700) |
| `services/profile_embedding_service.py:702` | `ProfileEmbeddingService.get_profile_embedding` | dead (no caller in app, tests or scripts) | `rg -n '\.get_profile_embedding\b' backend scripts`: every hit is the `opensearch_service` function, a different one | delete | BE-7 | confirmed (def at profile\_embedding\_service.py:702; no caller; other hits are opensearch\_service fn) |
| `auth/password_policy.py:776` | module-level `check_password_history` | test-only (production calls the method via `password_history.py:107`) | AST importer scan: no app importer; tests at `test_password_policy_controls.py:219`, `test_password_policy_mutants.py:310` | merged by split 1 | BE-4 | confirmed (def at password\_policy.py:776; password\_history.py:107 calls the method; tests at :219 and :310) |
| `services/privacy/purge.py:374` / `purge_voiceprints.py:123` | `_rowcount` | duplicate (identical body) | `rg -n 'def _rowcount' -A3 backend/app/services/privacy/` | keep one public `rowcount` in `purge_voiceprints` | BE-7 (or BE-5 in split 6) | confirmed (purge.py:374 and purge\_voiceprints.py:123 identical bodies) |
| `models/media.py:35` | `FileStatus` re-export | re-export (plan: none) | comment "re-exported for backward compat"; 71 app + 70 test + 3 script importers | repoint to `app.core.enums` | BE-4 (split 4) | confirmed (media.py:35; AST importers 70 app + 1 relative, 70 test, 3 script) |
| `auth/audit.py:24-25` | `AuditEventType`, `AuditOutcome` re-export | re-export | AST: 6 + 9 app, 14 + 4 test importers via `app.auth.audit` | repoint to `app.auth.audit_events` | BE-4 (split 9) | confirmed (audit.py:24-25; AST 6+9 app, 14+4 test importers) |
| `services/minio_service.py:833` | `range_read` local `_logger` | nit (second logger beside the module one) | `sed -n 826,840p` | use the module `logger` | BE-4 (split 3) | confirmed (minio\_service.py:833) |

### Negative results (investigated, correct)

- **No hand-written file is over the 1,000-line hard cap**, and none has a baseline row. Every
  verdict above is a cohesion decision.
- **`gdpr_erasure_service.py:139` `ERASURE_SLA_DAYS`** is `= ledger.ERASURE_SLA_DAYS`: one
  value, not a duplicate.
- **The `patch("app.services.file_cleanup_service._cleanup_opensearch_for_file")` targets**
  (8 test files) are valid. The name is imported at `file_cleanup_service.py:25` and read in that
  module.
- **`ChatService` imported through the `services/chat` package**: 0 importers use that path, so
  the chat package facade adds no hidden importers.
- **The `engine_pb2_grpc.py` generated file** is excluded from the size guard
  (`check_file_size.py:78`) and regenerated by `scripts/gen-engine-proto.sh`. It is not a split
  candidate.

### Not verified

- **No import cycle**: the claim comes from AST name-dependency graphs inside each file plus `rg`
  of cross-package imports. No split was built and imported. Each split commit must prove it by
  importing `app.main` (`TESTING=True …`) and collecting the unit suite.
- **Route-order consequences** (splits 8 and 10) were reasoned from `api/router.py` and the
  routers' declarations. The route-table snapshot was not run.
- **The test-site counts for module-object use** (websockets: 22 setattr sites in 14 files;
  audit: 39 sites in 14 files) come from regex. Some sites could be missed where a test uses a
  different alias.
- **The final package names** (`services/storage/`, `services/erasure/`, the speakers domain,
  `api/websockets/`) are proposals. BE-6's `inventory/move-map.backend.tsv` and
  `inventory/domains.tsv` were not available to this pass.
- **The LIVE DEFECT** in summarization.py:623 was read from code, not reproduced against a stack
  (no DB or stack allowed in this lane).

## 6. Standing rules with no guard; endpoint usage

Tree: `.claude/worktrees/be-1` at 317e394d8, read-only. Scratch scripts: (a BE-1 scratch script, not kept).
Rule source: FastAPI "Concurrency and async / await" (https://fastapi.tiangolo.com/async/): an `async def`
path operation runs ON the event loop, and a plain `def` path operation runs in the threadpool. FastAPI
"Custom Response" and "Additional Responses in OpenAPI" cover task 2.

### Measured counts and the commands that produced them

| What | Count | Command (cwd `backend/`, scripts in (a BE-1 scratch script, not kept)) | verified |
|---|---|---|---|
| Routes | 706 | `routes_full.json` (input) | confirmed (route-table.json has 706 routes) |
| `async def` route handlers (unique functions) | 31 routes / 30 functions (saml_sls is registered for GET and POST) | `python3 c_async_calls.py` and `python3 c_awaited.py` | confirmed (AST: 30 async route functions; saml\_sls has 2 methods = 31 routes) |
| `async def` FastAPI dependencies in `api/` or `auth/` | **0**. Every `Depends()` target is sync, so FastAPI runs it in the threadpool. | `rg -n "^async def\|^    async def" app/api app/auth app/middleware` (full list reviewed) | confirmed (AST: 0 async def used in Depends; R2 notes FastAPI OAuth2PasswordBearer.\_\_call\_\_ is async, no I/O) |
| Async handlers with a blocking call on the loop in the DEFAULT config | **5** (upload_media_file, get_ollama_models, get_openai_compatible_models, get_local_endpoints, test_auth_connection) plus 1 SSE generator (chat turn teardown) | per-function lists from `c_fn_calls.py path:func` | confirmed (B1-B5 refs re-read: upload, ollama/openai models, local-endpoints, auth test, chat SSE teardown) |
| Same, config-gated (LATENT) | 3 (benchmark timing in two upload handlers; OIDC discovery/JWKS cache miss) | same | confirmed (B6-B8 refs re-read) |
| Existing guards | `tests/api/test_async_handler_session_use.py` covers Session use in async handlers. `tests/api/test_handler_blocking_io.py` covers await-less async handlers and the SSE generators. **Not guarded: Redis, DNS and other sync I/O inside an async handler that also awaits.** | read | confirmed (both test files exist) |
| Operations with no 2xx response schema | 82. **15 need a response_model**, 34 declare the wrong media type (19 app + 15 SCIM), 33 are fine (28 x 204, 5 downloads) | Task 2: `c2_handlers.py`; live `app.openapi()` equals `backend/openapi.json` | confirmed (backend/openapi.json: 701 ops, 82 with a 2xx lacking a schema) |
| Integer ids on the wire: schema fields | 5 fields (AuthConfigResponse.id, AuthConfigAuditResponse.id, Citation.id, StorageOrphanFile.file_id, .user_id). 1 of them is NOT a PK (Citation.id). | `PYTHONPATH=$PWD TESTING=True TEMP_DIR=… DATA_DIR=… MODELS_DIR=… venv/bin/python -W ignore c_schema_ints.py` | confirmed (5 fields verified individually: auth\_config.py:51,66; chat.py:198; admin\_storage\_integrity.py:45-46) |
| Integer ids on the wire: path/query params | 11 (term_id x2, user_id/target_user_id x6, admin timing user_id, collection_id x2). This matches the card exactly. | `c_param_ints.py` (same env) | n/a: count comes from a scratch script not kept; R2 re-derived 11 in the file itself |
| Integer ids on the wire: request body fields | **0** | `c_body_ints.py` (same env) | n/a: scratch-script count not reproducible here |
| Integer ids on the wire: untyped dict bodies | 101 `"…id": x.id`-shaped dict literals in `api/`; triaged by hand to **11 wire leaks** (9 new for BE-10) | `python3 c_int_ids.py api` then `c_ctx.py` | n/a: scratch-script count not reproducible here |

---

### Task 1: blocking calls in `async def` handlers

Method:
1. For each async handler, list every call that is neither awaited nor the argument of
   `run_in_threadpool`/`to_thread.run_sync`/`asyncio.to_thread` (`c_async_calls.py`).
2. Follow each awaited in-app coroutine one or two levels (`c_fn_calls.py`).
3. Follow each sync call into `services/` and `utils/` by reading the code.

#### 1a. Findings (blocking I/O on the event loop)

| # | Route(s) | path:line | Blocking call (quoted) | Class | Fix | Owner | verified |
|---|---|---|---|---|---|---|---|
| B1 | POST /api/files (legacy multipart upload) | `app/api/endpoints/files/__init__.py:170` → `app/services/redis_cache_service.py:191-193`, `:175`, `:239-256` | `redis_cache.invalidate_user_files(user_id)`. This makes two sync `SCAN` walks of Redis db 1: `client.scan_iter(match=pattern, count=_SCAN_BATCH)` :175, with batched `DELETE`. It then opens **a brand-new sync `redis.Redis(...)` connection** for one `PUBLISH`: `notify_client = sync_redis.Redis(host=…, db=0, socket_timeout=2, …)` :239. That client sets no `socket_connect_timeout`. | **LIVE DEFECT** in the default config: Redis is always present, and the route is called by the SPA's legacy upload path. Cost: a few round trips, plus one TCP connect per upload. Each read is bounded at 2 s, but the connect is unbounded. | Wrap it: `await run_in_threadpool(redis_cache.invalidate_user_files, user_id)`. Root fix in the service: reuse one pooled client for the publish instead of a connection per call, and set `socket_connect_timeout`. | BE-8b (call site); the service fix goes to BE-8c/8d | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B2 | GET /api/llm-settings/ollama/models, GET /api/llm-settings/openai-compatible/models | `app/api/endpoints/llm_model_discovery.py:63`, `:285` → `llm_endpoint_safety.py:78` → `app/utils/url_validation.py:219` | `target = _pin_llm_endpoint(models_url, …)` → `resolve_pinned_target(url, …)` → `socket.getaddrinfo(hostname, port)`. This is a **sync DNS lookup of a caller-supplied `base_url`**, on the loop. | **LIVE DEFECT**, default config, any authenticated user (limited by `get_llm_outbound_rate_limit`). | Resolve off the loop: `target = await run_in_threadpool(_pin_llm_endpoint, models_url, "…")`. The alternative is an async resolver (`await loop.getaddrinfo(...)`) inside an async variant of `resolve_pinned_target`. That keeps the pin-once semantics the SSRF fix needs. | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B3 | GET /api/llm-settings/local-endpoints | `app/api/endpoints/llm_local_endpoints.py:142` (called through `asyncio.gather` at :189) | `target, _reason = resolve_pinned_target(probe_url, allow_private=True)` → `socket.getaddrinfo`, for the 3 fixed compose names `llm-test-vllm`, `llm-test-ollama`, `mock-llm` (:69, :77, :91). `gather` does not parallelise these: each sync lookup blocks the loop before the coroutine reaches its first `await`. | **LIVE DEFECT**: mounted unconditionally (`llm_settings.py:492`). In production those names never exist, so every call pays 3 NXDOMAIN/EAI_AGAIN lookups. Measured on this host (outside docker): 8.6 / 2.0 / 1.1 ms, EAI_AGAIN. Worst case (air-gapped resolver, default resolv.conf timeout 5 s x 2 attempts): UNVERIFIED. | Same as B2: `await run_in_threadpool(resolve_pinned_target, probe_url, allow_private=True)` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B4 | POST /api/admin/auth-config/{category}/test (OIDC branch) | `app/api/endpoints/auth_config_connection_tests.py:354` (in `async def _test_oidc_connection` :305, awaited at :75) | `assert_safe_outbound_url(well_known_url, purpose=…, allow_private=True)` is a sync DNS lookup of an admin-typed URL. | **LIVE DEFECT**, admin-only, default config. Low impact. | `await run_in_threadpool(assert_safe_outbound_url, …)`. Also, the check-then-fetch here leaves the rebinding window that `resolve_pinned_target` closes elsewhere (`url_validation.py:23-29`); use the pinned target. | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B5 | Every chat turn SSE (POST …/messages, …/edit, …/regenerate; the handlers are `def`, but the generator runs on the loop) | `app/services/chat/service.py:410` (inside `async def _teardown_turn`, under `anyio.CancelScope(shield=True)` at :689) and `app/api/endpoints/chat/messages.py:502` (`finally` of `async def guarded`) → `messages.py:476` → `app/services/chat/limits.py:235-238` | `on_teardown()` → `_release_once()` → `limits.release_stream_slot(user_id, slot_id)` → `client.zrem(key, slot_id)`; `client.zrem(_GLOBAL_ACTIVE_KEY, slot_id)`. These are two sync Redis round trips on the loop at the end of every turn. | **LIVE DEFECT**, default config with chat enabled. Bounded by `REDIS_REQUEST_SOCKET_TIMEOUT_SECONDS=2.0` (`core/settings_capacity.py:68`) per op. It breaks the package's own rule: "A new blocking call in this package goes through those helpers" (`services/chat/CLAUDE.md:367-371`). | In `_teardown_turn`: `await run_in_chat_thread(on_teardown)`, which is still under the shield. In `guarded`'s `finally`: `with anyio.CancelScope(shield=True): await run_in_threadpool(_release_once)`. | BE-8c/8d (service.py), BE-8b (messages.py) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B6 | GET /api/auth/oidc/login, GET /api/auth/oidc/callback (and federated logout in POST /api/auth/logout, /logout/all) | `app/auth/oidc/discovery.py:80` (in `async def _fetch_json`, reached through `resolve_endpoints`, `fetch_jwks`) | `target, reason = resolve_pinned_target(url, allow_private=True)` is a sync DNS lookup of the IdP host. | **LATENT**: only when OIDC is enabled, and only on a discovery/JWKS cache miss (`discovery.py:129-146` cache). The host is admin-configured. | `await anyio.to_thread.run_sync(partial(resolve_pinned_target, url, allow_private=True))` | BE-8a (auth) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B7 | POST /api/files and POST /api/files/prepare | `app/api/endpoints/files/upload.py:436, 503, 512, 525, 529, 534, 549, 578, 607`; `prepare_upload.py:310-311` | `benchmark_timing.mark(...)` / `.stage(...)` / `.set_context(...)` → `app/utils/benchmark_timing.py:89-96`: `client = get_redis(); pipe = client.pipeline(...); … pipe.execute()`. Up to 9 sync Redis pipelines per upload, through `get_redis()` (not the bounded request client). | **LATENT**: no-op unless `ENABLE_BENCHMARK_TIMING=true` (default False, `benchmark_timing.py:61`). When it is on, it distorts the timing it measures. | Move the marks into the threadpool hops that already exist next to them (`run_in_threadpool`), or make `benchmark_timing` buffer in memory and flush once in `_finish_upload_record`. | BE-8b (call sites), BE-8a (utils) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B8 | POST /api/files | `app/api/endpoints/files/upload.py:526-528` | `file_content.seek(0); imohash = compute_from_stream(file_content, size=file_size); file_content.seek(0)` reads 3 x 16 KiB from Starlette's spool. The spool is a disk file above its threshold. | LATENT, minor. A bounded 48 KiB read, normally from page cache. | Fold it into the adjacent `run_in_threadpool(upload_file_to_storage, …)` hop, or give it its own `run_in_threadpool(compute_from_stream, file_content)`. | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |

Note on slowapi. Every `@limiter.limit`-decorated `async def` handler runs `self._check_request_limit(...)`
synchronously before the handler body (`venv/.../slowapi/extension.py`, `async_wrapper`). That is
one Redis INCR/EXPIRE round trip on the loop for 10 async routes:
- oidc_login and oidc_callback;
- saml_login, saml_acs, and saml_sls (GET and POST);
- import_transcript and get_local_endpoints;
- the ollama and openai-compatible model lists.

**NOT A NEW DEFECT**: it is documented and bounded. `api/rate_limit.py:189-202` sets a 2 s
socket/connect timeout for exactly this reason, and `in_memory_fallback_enabled=True` (:218)
degrades rather than stalls. Listed so it is not re-litigated.

#### 1b. Per handler (all 31)

The verdict is "clean" when every blocking step is already offloaded. Offloads are listed with the
line of the `await run_in_threadpool(...)` / `to_thread.run_sync(...)` / `asyncio.to_thread(...)`.

| Route | Handler path:line | Offloaded / awaited I/O | Verdict | Owner | verified |
|---|---|---|---|---|---|
| GET /api/auth/oidc/login | `api/endpoints/auth/oidc.py:66` | config :85, state store :109; `await get_authorization_url` → httpx.AsyncClient | clean, except B6 (DNS on cache miss) and the slowapi note | BE-8a for B6 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/auth/oidc/callback | `oidc.py:181` | config :209, state :217, refusals :220/234/241/260/275, login completion :283; token exchange and validation via httpx.AsyncClient | clean, except B6 | BE-8a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/auth/saml/metadata | `auth/saml.py:135` | `await request.form()` (`api/saml_request.py:27`), `_saml_metadata` :146 | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/auth/saml/login | `saml.py:169` | :173, :175 | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/auth/saml/acs | `saml.py:186` | :195, :197 | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET+POST /api/auth/saml/sls | `saml.py:333` | :349, :351 | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/auth/logout | `auth/sessions.py:382` | :429, :441; `_end_federated_session` :331 offloads every DB step (:337/340/347); the logout POST is via httpx.AsyncClient (`oidc/flow.py:276`) | clean, except B6 | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/auth/logout/all | `sessions.py:473` | :512, :515, :533, :536, :534 | clean, except B6 | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/prepare | `files/prepare_upload.py:184` | :202, :208, :218, :226, :254, :255, :257, :284, :298 | clean, except B7 | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{file_uuid}/hls/{token}/release | `files/playback.py:223` | `engine_playback.close_session` :238 | clean (`tokens.verify` is HMAC only) | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET …/hls/{token}/main.m3u8, init.mp4, seg/{n}.m4s | `playback.py:243, 251, 259` → `_proxy` :150 | authorize :159, reregister :170, `pre_render_storage.open_part` :188; engine stream via `await engine_playback.open_stream` (async), relayed with `aiter_raw` | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/files/{file_uuid}/summary-status | `files/summary_status.py:35` | :56; `is_llm_available` (`services/llm_service.py:331`) runs its check in `asyncio.to_thread` :359 | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{file_uuid}/retry-summary | `summary_status.py:177` | :189; `is_llm_available`; `retry_summary_if_available` (`tasks/summary_retry.py:169`) offloads :192/:208 | clean. See handoff H1 (double provider probe). | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files | `files/__init__.py:128` → `upload.py:402` | :138; `process_file_upload` offloads :455/482/517/535/550/567/572/593; `_uploaded_bytes` :288 | **B1 LIVE**, B7, B8 | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/imports/transcript | `imports.py:89` | `await file.read()` :109 (Starlette offloads disk spools), :124, :129 (incl. the Celery `.delay` inside `submit_import`) | clean (`data.strip()` on at most `TRANSCRIPT_IMPORT_MAX_BYTES` is CPU-trivial) | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/speaker-profiles/profiles/{profile_uuid}/avatar | `speaker_profiles_attributes.py:59` | :70, :82, :104, :109, :113, :115, :117, :124 | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/auth-config/{category}/test | `auth_config_connection_tests.py:42` | LDAP :70; OIDC via httpx.AsyncClient | **B4 LIVE** (admin) | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{file_uuid}/summarize | `summarization.py:85` | :120, :126, :133 (dispatch in the threadpool) | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{file_uuid}/identify-speakers | `summarization.py:581` | :617, :623, `.delay` offloaded :632 | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/llm-settings/local-endpoints | `llm_local_endpoints.py:175` | aiohttp pinned session | **B3 LIVE** | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/llm-settings/ollama/models | `llm_model_discovery.py:36` | aiohttp pinned session | **B2 LIVE** | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/llm-settings/openai-compatible/models | `llm_model_discovery.py:245` | key :272, `db.close` :275, aiohttp | **B2 LIVE** | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/llm-settings/anthropic/models | `llm_model_discovery.py:431` | key :447, close :450, aiohttp to a fixed host (aiohttp's default ThreadedResolver resolves off the loop) | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/llm/status | `llm_status.py:30` | close :43, `is_llm_available` :47, `create_from_settings` :72 | clean. `llm_service.close()` :84 only drops an unused pooled session under an uncontended `threading.Lock`. | n/a | corrected: "user\_id": user\_id is at llm\_status.py:52, 64, 117 (50, 62, 115 are the dict openers) |
| WEBSOCKET /api/ws | `api/websockets.py:768` | `redis.asyncio` client (`websockets.py:10`), `ws_admission.handshake_allowed` (async pipeline, `services/ws_admission.py:52-55`), auth in the threadpool :720; `redis_subscriber` :441 and `publish_notification` :484 are async; `manager.connect/disconnect` are in-memory | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /health, /health/live | `api/health.py:161, 167` | none (constant body) | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /health/ready | `health.py:173` → `_readiness_snapshot` :137 | probes run in `to_thread.run_sync(_probe_dependencies, limiter=…)` :133 under an `asyncio.Lock` and timeout | clean | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |

Routers checked because the brief named them. SCIM (`api/endpoints/scim/*`), metrics
(`endpoints/metrics.py:87, :97`), alertmanager (`endpoints/alertmanager_webhook.py`) and every
other route are **sync `def`**, so they run in the threadpool. Not a defect.

The async exception handlers were checked too, and none does I/O:
- `overload_response.py:69, :77`, which only increment a Prometheus counter;
- `hold_refusal.py:153`, `validation_errors.py:46` and `scim/errors.py:77`.

#### 1c. Guard to add (none exists for this class)

Extend `tests/api/test_async_handler_session_use.py` with a second AST pass. For every `async def`
route handler and every async helper it awaits in `app/`, fail on a call to a known-blocking name
that is neither awaited nor offloaded. The deny-list should start with these names:
- DNS and URL checks: `resolve_pinned_target`, `resolve_public_addresses`, `is_safe_url`,
  `assert_safe_outbound_url`, `_pin_llm_endpoint`, `socket.getaddrinfo`;
- Redis and the services that wrap it: `redis_cache.*`, `get_redis`, `get_request_redis`,
  `benchmark_timing.*`, `limits.release_stream_slot`;
- the rest: `.delay`, `.apply_async`, `time.sleep`, `requests.*`, `subprocess.*`.

Owner: BE-8b. It would have caught B1-B5.

---

### Task 2: the 82 operations with no response schema

Done by a sub-agent. It read every handler; its evidence is the AST dump `scripts/c2_handlers.py`.

**Counts.**
- 15 NEED a response_model.
- 34 send a correct body but OpenAPI declares the wrong media type: 19 app routes plus 15 SCIM routes.
- 33 are FINE: 28 x 204, plus 5 downloads already declared with `response_class=Response`.

**Fix pattern already in the repo:** `voiceprint_upgrade.py:128`, which uses
`response_class=StreamingResponse, responses={200: {"content": {"text/csv": {}}}}`.

**JSON bodies that also set cookies:** declare `response_model=X`, return the model, and set the
cookies on the injected `response: Response` (FastAPI "Response Cookies").

| method | path | endpoint (file:line) | returns | verdict | fix | owner | verified |
|---|---|---|---|---|---|---|---|
| POST | /api/auth/logout | auth/sessions.py:382 | JSONResponse `{"message"}`; 503 `{"detail":{"code"}}` | NEEDS | `LogoutResponse` + the cookie-on-injected-response pattern | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/auth/logout/all | auth/sessions.py:473 | `{"message","sessions_revoked"}` :548 | NEEDS | `LogoutAllResponse` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/auth/mfa/disable | auth/mfa.py:399 | `JSONResponse({"message"})` :498 | NEEDS | `MessageResponse` (none exists in schemas/) | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/auth/oidc/login | auth/oidc.py:66 | `{"authorization_url"}` :128 | NEEDS | `OidcLoginResponse` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/auth/oidc/callback | auth/oidc.py:181 → _complete_oidc_login :306 | `{access_token,token_type,refresh_token,expires_in}` :390 | NEEDS | `response_model=Token` (schemas/user.py:206 has exactly these fields) | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/files/management/cleanup-orphaned | files/management.py:475 | `{stuck_files_found,recovered,errors,dry_run}` :516. The `errors` strings embed the integer media_file PK (:534 `f"Failed to recover file {file_id}"`, :541 `f"Error processing file {file_id}: {e!s}"`). | NEEDS + int id | Add a model; use file uuids in `errors`; drop the raw `{e!s}` | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/files/management/stuck | files/management.py:408 | `{stuck_files:[{uuid,filename,status,active_task_id,task_started_at,task_last_update,recovery_attempts}],total_count,threshold_hours}` :430/:450 | NEEDS | `StuckFilesResponse` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/files/youtube/quota | files/url_processing.py:343 → services/youtube_rate_limiter.py:228 | `{hourly_remaining,daily_remaining,hourly_limit,daily_limit}` | NEEDS | `YoutubeQuotaResponse` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/files/{file_uuid}/cancel | files/management.py:165 | `{message,file_id(uuid)}` :202 | NEEDS | `FileActionResponse` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| DELETE | /api/files/{file_uuid}/force | files/management.py:367 | `{message,file_uuid}` :395 | NEEDS | Add a model; the same key is spelled `file_id` in the sibling handlers, so pick one | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/files/{file_uuid}/recover | files/management.py:319 | `{message,file_id,new_status,recovery_attempts}` :349 | NEEDS | Add a model | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/files/{file_uuid}/retry | files/management.py:215 | `{message,file_id,task_id,retry_attempt}` :289; test-mode variant without task_id :296 | NEEDS | Model with `task_id: str \| None` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/files/{file_uuid}/stream-url | files/single_file.py:181 (`response_model=None`) | `{url,expires_in,content_type,playback,is_public,[delivery,mime]}` :308/:315/:324, or 202 `{status,playback,forced,retry_after}` (masked_media_delivery.py:219) | NEEDS | `StreamUrlResponse` + `responses={202:{"model":StreamPreparing}}` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/speakers | speakers.py:121 `router.get("", response_model=None)(list_speakers)`; speakers_list.py:301 | A bare list in two shapes. Full mode: speakers_list.py:198-237. for_filter mode: speakers_list_filters.py:132. Sent through a no-cache JSONResponse with X-Next-Cursor :470. | NEEDS | Two item models, one per mode | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /health/ready | health.py:173 (`response_model=None`) | `{status,checks}` :182; 503 has the same shape :181 | NEEDS | `ReadinessResponse` + `responses={503:{"model":…}}` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/admin/audit-logs/export | admin_audit_logs.py:112 → api/audit_export.py:57 | csv or json download | FINE body; wrong media type (OpenAPI says application/json) | `response_class=Response` + csv/json content. Carries integer `user_id`, `target_user_id`, `organization_id` (audit_export.py:21-35, :72). | BE-10 (ids) / BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/org-admin/audit-logs/export | org_admin_audit.py:54 | same | FINE; wrong media type | same; same integer ids | BE-10 / BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/admin/takedown-notices/export | admin_takedown_notices.py:215 | csv or json :260 (all uuids :70) | FINE; wrong media type | `responses` content | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/auth/flower-authz | auth/flower.py:38 | empty `Response(200)` :89 | FINE; OpenAPI claims a JSON body | `response_class=Response` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/auth/saml/metadata | auth/saml.py:135 → :149 | application/xml :164 | FINE; wrong media type | declare the xml content | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/auth/saml/login | auth/saml.py:169 → :178 | 302 redirect :181 | FINE; OpenAPI says 200 JSON | `response_class=RedirectResponse, status_code=302` | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/auth/saml/acs | auth/saml.py:186 → :202 | 302 :290/:323 | FINE; wrong | same | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET+POST | /api/auth/saml/sls | auth/saml.py:333 (one handler, 2 decorators) | 302 :428 | FINE; wrong (x2) | same | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/chat/conversations/{conversation_uuid}/export | chat/export.py:238 | json or text/markdown :333 | FINE; wrong media type | `responses` content | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST | /api/chat/…/messages, …/messages/{message_uuid}/edit, …/regenerate | chat/messages.py:509, :582, :539 → `_streaming_response` :464 | text/event-stream | FINE; wrong (x3) | `response_class=StreamingResponse` + event-stream content | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/files/bulk-export-stream, /api/files/{file_uuid}/download-stream | files/subtitles.py:444; files/media_delivery.py:417 | SSE :558 / :540 | FINE; wrong (x2) | same | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | …/hls/{token}/main.m3u8, init.mp4, seg/{number}.m4s | files/playback.py:243/251/259 → `_proxy` :150 | relayed StreamingResponse with the upstream Content-Type | FINE; wrong (x3) | declare mpegurl / video/mp4 content | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/files/{file_uuid}/thumbnail | files/media_delivery.py:552 → files/streaming.py:36 | image/webp or image/jpeg | FINE; wrong | `response_class=StreamingResponse` + image content | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | voiceprint-upgrade/export.csv; files/{file_uuid}/captions; /export; /subtitles; /summary/export | voiceprint_upgrade.py:128; captions.py:47; transcript_export.py:169; subtitles.py:114; summarization.py:354 | csv / vtt / file / subtitle / markdown; already `response_class=Response` | FINE (x5) | none | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET | /api/files/{file_uuid}/suggestions (its 204) | topics.py:308 | 200 is typed `TopicSuggestionResponse`; 204 is a bodiless `Response(204)` :338 | FINE (this is the 82nd, see below) | none | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| SCIM x15 | /scim/v2/Users, /Users/{user_id} (GET/PUT/PATCH), POST /Users; the same five for Groups; ServiceProviderConfig; ResourceTypes(+/{resource_id}); Schemas(+/{schema_id}) | scim/users.py:90,125,136,166,201; groups.py:109,131,142,167,210; discovery.py:145,151,165,176,190 | `_scim_json` (users.py:53) → `application/scim+json` (errors.py:31); RFC 7643 bodies; ids are uuids (schemas/scim.py:178,200) | FINE body; OpenAPI says application/json | `responses` content `application/scim+json`, set once on the router | BE-8b | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| DELETE x2 | /scim/v2/Users/{user_id}, /scim/v2/Groups/{group_id} | scim/users.py:239; groups.py:245 | `Response(204)` | FINE | none | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| x25 | All the other 204s: engine-settings, group-mappings, privacy-notices, local-model notice dismiss, invitations, chat projects, collection shares, comments, custom-vocabulary/all and /{term_id}, DELETE files/{file_uuid}, analytics/refresh, cache, hidden PUT+DELETE, hls release, DELETE suggestions, groups x2, speaker-clusters, avatar, speakers, tag remove, tag share revoke, users | file:line in the `c2_handlers.py` output | `status_code=204`; the AST walk found no `return <value>` other than `Response(204)` or a raised 404 | FINE | none (`term_id` belongs to task 4) | n/a | confirmed (path:line refs and named symbols re-resolved at HEAD) |

**Reconciling 81 vs 82.**
- **The extra operation:** `GET /api/files/{file_uuid}/suggestions`.
- **Why the counts differ:** `noschema.json` counts every 2xx *response* without a schema, which gives 82. The plan
  counts operations whose *every* 2xx lacks a schema, which gives 81. This operation has a typed 200 and a documented,
  bodiless 204, so it is in the first count but not the second.
- **Ruled out:** the openapi.json snapshot is not stale (live `app.openapi()['paths']` equals it). `/api/auth/saml/sls`
  appears twice, once per method, in both counts, so it is not the cause.

---

### Task 3: endpoints with no caller or no test

Done by a sub-agent. Its scratch outputs are in (a BE-1 scratch script, not kept): `route_usage.py` → `route_usage.json`,
`strict_spa.py`, `method_aware.py`, `who_calls.py`, `dispatching_handlers.py` → `dispatching.txt`, `xf.json`, and
`usage_empty.txt`.

#### 3.0 Counts

| What | Value | Command | verified |
|---|---|---|---|
| Routes mounted / OpenAPI operations | 706 / 701 | The guard never sees 5 routes: `GET /api/version/`, `GET /metrics`, `GET /metrics/queues`, `POST /internal/alertmanager/webhook`, `WEBSOCKET /api/ws`. | confirmed (706 routes in route-table.json; 701 operations in openapi.json) |
| `check_usage.py` against its baseline | exit 0, "usage ratchet ok: 90 baselined finding(s)" | `backend/venv/bin/python scripts/guards/check_usage.py` | confirmed (check\_usage.py exit 0: usage ratchet ok: 90 baselined) |
| `check_usage.py --empty` | 54 no-caller, 23 no-test, 13 task-no-caller (= the baseline) | `… --empty` → `usage_empty.txt` | confirmed (--empty: 54 endpoint-no-caller, 23 endpoint-no-test, 13 task-no-caller) |
| Per route, by the guard's own matcher: SPA / docs-site / scripts / test | 606 / 162 / 325 / 682 | `route_usage.py` | n/a: scratch route\_usage.py not kept; counts predate phase-0 fix 907deb9c6 of the matcher |
| SPA callers under a strict matcher | 587 (the pytest scanner finds 570) | `PYTHONPATH=backend TESTING=True … strict_spa.py` | n/a: scratch strict\_spa.py not kept; not reproducible here |
| Routes the guard wrongly credits with an SPA caller | 19 through path tails + 3 by hand | `strict_spa.py` "LOOSE-ONLY", `who_calls.py` | confirmed (fixed on phase-0 by 907deb9c6 for G1-G6) |
| Path called by the SPA, but only with a different HTTP method | 14 | `method_aware.py` | n/a: scratch method\_aware.py not kept; G3 fixed on phase-0 by 907deb9c6 |
| Route handlers that publish a Celery task (directly or through a helper in the same module) | 42 | `dispatching_handlers.py` | n/a: scratch dispatching\_handlers.py not kept; Table C refs (20 rows) all re-resolved |
| `test_route_has_a_caller.py` | 89 strict xfails (`_NOT_YET_VERIFIED`), 12 `NO_FRONTEND_CALLER` | `xf.json` | confirmed (AST: 89 \_NOT\_YET\_VERIFIED entries, 12 NO\_FRONTEND\_CALLER) |

#### 3.1 Defects in the usage guard `scripts/guards/check_usage.py`

All are LATENT: each one hides findings rather than inventing them. Owner BE-7.

| # | Defect | Evidence | Fix | verified |
|---|---|---|---|---|
| G1 | A path tail of one segment matches any route ending in `{param}`. `${x}/edit` becomes the tail `('edit',)`, and so does a UI label like `(${phase.done}/${phase.total})`. | `chatStream.ts:281`, `VoiceprintUpgradeSettings.svelte:141` and `OIDCSettings.svelte:159` count as callers of 19 routes. These include PUT/DELETE `/api/admin/settings/media-sources/{source_id}`, the 4 gdpr erase-file/erase-user routes, `GET /api/admin/timing/{task_id}`, `GET /api/prompts/by-content-type/{content_type}`, `POST /api/tasks/system/fix-file/{file_uuid}` and 10 `/scim/v2/*/{id}` routes. | Take literals only at call sites (`axiosInstance.<m>(`, `fetch(`, `href=`), or require a tail to match a literal route segment. | confirmed (G1: fixed on phase-0 by 907deb9c6) |
| G2 | A literal path segment satisfies a route parameter. | `'/tasks/recover-stuck-tasks'` counts as a call to `GET /api/tasks/{task_id}`; `'/admin/users/search'` counts as a call to `DELETE /api/admin/users/{user_uuid}`. | Match on method and path, and prefer a literal segment over a parameter. | confirmed (G2: fixed on phase-0 by 907deb9c6) |
| G3 | The HTTP method is ignored. | 14 routes look called because the SPA uses the same path with another method. See A1, last row. | Capture the method from the axios call. | confirmed (G3: fixed on phase-0 by 907deb9c6) |
| G4 | A base-path constant defined in two classes in one file counts as both values. | `asrSettings.ts:485` (`ASRSettingsApi.deleteAll`) is credited as a call to `DELETE /api/custom-vocabulary/all`. | Use the nearest preceding definition, as the pytest scanner does. | confirmed (G4: fixed on phase-0 by 907deb9c6) |
| G5 | The token pattern requires `/<root>/…`, so bare `/health` and `/metrics` never match. | `opentr.sh:3134` (`/health`), `prometheus.yml:29` (`/metrics`) | Allow a bare root path. | confirmed (G5: fixed on phase-0 by 907deb9c6) |
| G6 | Test and benchmark tools count as callers. | `scripts/audit-route-coverage.py`, `scripts/perf/load/routes.py`, `scripts/perf/query-review/drive.py` and `bench_parallel` hide about 13 routes that nothing else calls. | Exclude those trees. | confirmed (G6: fixed on phase-0 by 907deb9c6) |
| G7 | It reads only `openapi.json`. | The 5 routes missing from the OpenAPI file are never checked. | Read the route table. | confirmed (still open at HEAD: guard reads openapi.json only) |
| G8 | The test matcher misses `f"{base}/…"`, route tables and imported constants. | 11 false "no test" findings (B2). | Resolve a local or module constant one step away. | confirmed (still open at HEAD) |
| G9 | The two guards define "caller" differently. The pytest test counts the SPA only; `check_usage` also counts docs-site and scripts. | 89 xfails vs 54 findings. | **Owner decision**: pick one definition. | confirmed (owner decision; both definitions still differ at HEAD) |

#### 3.2 Table A: routes with no caller

**A1. No caller anywhere.** "No caller" means no SPA call (`rg` over `frontend/src`, test and generated files
excluded), no docs-site page and no ops script. Only tests or perf/coverage tools mention these routes. Deleting a route
that is listed in `scripts/perf/load/routes.py` also fails `tests/unit/test_load_scenario_routes.py`, so remove it
from that list in the same change.

| Route | Evidence | Test? | Verdict | Owner | verified |
|---|---|---|---|---|---|
| GET /api/files/{uuid}/subtitles | Called only by the perf driver. The SPA exports SRT/VTT through `/files/{uuid}/export` (`requestTranscriptExport.ts:63`). | yes | delete (duplicates export) | owner to confirm | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/files/{uuid}/subtitles/validate, GET /api/files/supported-formats | none | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET waveform/peaks, POST waveform/generate, POST waveforms/generate, GET waveforms/status | The SPA uses `GET /files/{id}/waveform` (`WaveformPlayer.svelte:77`). | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/files/youtube/quota | Mentioned only in `docs/YOUTUBE_ANTI_BOT_QUICKSTART.md:193`, which is a repo doc, not docs-site. | yes | wire it into URL import, or delete | FE / owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/files/{uuid}/info | Used only by the benchmark and the coverage tool. | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/files/{uuid}/thumbnail | Used only by the coverage tool; the xfail entry says "replaced". | yes | delete | BE-7 | corrected: has a production path: SKIP\_S3 mode returns /api/files/{uuid}/{media\_type} as the thumbnail URL (single\_file.py:300; mediaUrl.ts asks stream-url); delete also needs that mock URL ch... |
| POST /api/files/{uuid}/analytics/refresh | none | **no** | delete (automatic since #890) | BE-7 | corrected: it has a test: test\_file\_mutation\_permissions.py:89 Route("refresh-analytics"); delete must edit that table, platform\_access\_matrix\_tables.py:144, test\_route\_has\_a\_caller.py:284 |
| GET /api/files/{uuid}/status-detail | Used only by the perf driver; the SPA uses `/my-files/{id}/status`. | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{uuid}/cancel | Used only by the coverage tool. | yes | wire a cancel button, or delete | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{uuid}/retry | The SPA uses `/my-files/{id}/retry` (`UserFileStatus.svelte:241`). | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/files/management/stuck, POST …/cleanup-orphaned | The SPA uses the `/tasks/...` recovery routes. | yes | delete (this also clears a task 2 row and the cleanup-orphaned BE-10 row) | BE-7 | corrected: cleanup-orphaned docstring (management.py:478-487) says operator runbooks and cron call it; owner decision, not a plain BE-7 delete |
| POST /api/search/rebuild/{cancel,rollback,finish} | none | access-check test only | wire the admin panel (the xfail names lane SM-E) | FE | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/search/repair-indices | none | yes | delete, or document as an operator command | owner | corrected: documented on docs-site (backup-restore.md:727, neural-search-internals.md:26); keep per A2, not delete |
| POST /api/speakers/cleanup-orphaned-embeddings | none | **no** | delete | BE-7 | corrected: named in tests/unit/test\_platform\_bypass\_route\_coverage.py:30 and test\_route\_has\_a\_caller.py:230 (access tables only; no behaviour test) |
| GET /api/speakers/debug/cross-media-data, …/cross-media-by-name | Debug routes. | yes | delete (this also clears the BE-10 row in 4b) | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/speakers/{uuid}/verify, GET speaker-profiles/speakers/{uuid}/suggestions, GET/POST /api/speaker-profiles/collections, GET /api/speaker-clusters/stats | Perf drivers at most. | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST speaker-profiles/speakers/{uuid}/assign-profile, GET …/profiles/{uuid}/occurrences | Perf drivers at most. | yes | wire or delete | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/tags/unused, DELETE /api/tags/cleanup, GET /api/users, GET /api/tasks/{task_id}, POST /api/tasks/system/fix-file/{uuid}, GET /api/admin/stats, GET /api/admin/auth-config/status | none, apart from G1/G2 false matches and the perf/coverage tools | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| /api/admin/settings/media-sources: GET, POST, PUT, DELETE | The SPA uses `/user-settings/media-sources` (`mediaSourcesApi.ts:49-74`). | GET and DELETE: **no** | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/profile-embeddings/repair, GET/POST /api/admin/imohash-recompute/{status,start} | none | status: **no**; start: access-check test only | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/admin/timing, GET /api/admin/timing-summary/recent | The perf driver, and `docs/PIPELINE_TIMING.md` (repo doc only). | yes | document on docs-site, or delete (either way it touches the 4b admin-timing row) | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{uuid}/identify-speakers | none | yes | wire or delete | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/prompts/by-content-type/{content_type}, GET /api/asr-settings/local-models, POST /api/files/{uuid}/auto-label, POST /api/files/{uuid}/apply | none | yes | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/llm-settings/status | Only the e2e setup calls it; the SPA moved to `/api/llm/status` in #1046. | yes | delete, and move the e2e setup to `/api/llm/status` | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/custom-vocabulary/export, DELETE /api/custom-vocabulary/all | none (the DELETE caller is a G4 false match) | yes | wire into the vocabulary panel, or delete | FE / owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| /api/embeddings/migration/* (7 routes), DELETE /api/speaker-attributes/migration/progress | none; the xfail names lane LE-E to delete them | yes | delete | BE-7 | corrected: GET /embeddings/migration/status is documented on docs-site (privacy-controls-internals.md:602); owner decision plus DOC edit, not a plain delete |
| DELETE /api/admin/users/{uuid} | The SPA deletes users through `DELETE /users/{uuid}` (`accountActions.ts:113`). This route's only caller is the test-cleanup tool (`scripts/cleanup_test_data/api.py:69`). | yes | keep one of the two delete routes | owner | corrected: also named in docs-site upgrading-to-0-7-0.md:837 and :951 (A2 upgrade-notes class); owner confirms |
| The 14 method-only routes (G3): GET/DELETE /api/speakers/{uuid}, POST /api/speaker-profiles/profiles, GET /api/comments/{uuid}, GET /api/users/{uuid}, GET /api/watch-sources/{uuid}, GET /api/admin/system/ai-summary, GET /api/collections/{uuid}, DELETE /api/files/{uuid}/summary, GET /api/llm-settings/config/{uuid}, GET /api/{admin,org-admin}/privacy/requests/{uuid}, DELETE /api/user-settings/chat, DELETE /api/files/{uuid}/suggestions | The same path is called, but with another method. | yes | delete the unused method | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

**A2. Operator API documented on docs-site: keep.**
- **Documented in `gdpr-erasure.md:17-149`:** the 5 gdpr erase routes, the erasures list, the 2 receipts routes,
  ignored-indices GET/PUT, and `/org-admin/ownership/transfer`.
- **Documented elsewhere on docs-site:** `GET /api/admin/data-integrity/storage/keys`,
  `POST /api/admin/privacy-policy/purge-reverify`, `POST /api/admin/media-duration-backfill`,
  GET/POST `/api/search/rebuild`, neural model `register`, and `GET /api/usage/me/daily`.
- **Neural `/deploy` and `/undeploy`:** the docs only say "then `/deploy`", which no matcher can resolve. The docs
  should spell out the full paths (DOC).
- **Named only in upgrade notes**, so the owner should confirm they stay: `GET /api/admin/timing/{task_id}`,
  `GET /api/admin/engine-settings/metrics`, `DELETE /api/files/{uuid}/force`, `POST /api/files/batch-extract` and
  `POST /api/files/{uuid}/recover`.

**A3. External callers by design: keep, and give each a reasoned entry in `allowlists/usage.txt` instead of the
baseline.**
- Identity provider callbacks: SAML `acs`/`sls`.
- Auth entry points: `/api/auth/proxy/authenticate`, `/api/auth/token`, and `/api/auth/flower-authz` (nginx
  `auth_request`).
- HLS: the 3 HLS GET routes and `release` (called through `hlsRelease.ts`).
- Streaming: `/api/ws`, and chat `regenerate`/`edit`/`messages` (`chatStream.ts` `streamPost`).
- Monitoring: `/health`, `/health/live`, `/health/ready`, `/metrics`, `/metrics/queues`, and the alertmanager webhook.
- SCIM: all 16 `/scim/v2/*` routes.

The guard currently reports `/health`, the 3 SCIM discovery routes and the 4 HLS routes as having no caller. For SCIM
discovery, naming the paths on the docs page is the cleaner fix (DOC).

#### 3.3 Table B: routes with no test

**B1. No test at all.** Checked with `rg` over `backend/tests`.
- **Delete with A1:** `POST /api/files/{uuid}/analytics/refresh`, `POST /api/speakers/cleanup-orphaned-embeddings`,
  GET/DELETE `/api/admin/settings/media-sources`, and `GET /api/admin/imohash-recompute/status`.
- **Add an API test, because these routes are live (owner BE-7):**
  - `GET /api/search/did-you-mean`: only the service function is tested.
  - `GET /api/users/me/support-access/{grant}/uses`: only its org-admin twin is tested.
  - `POST /api/tasks/fix-inconsistent-files`: the SPA calls it.
  - `POST /api/admin/locked-accounts/{id}/reset`: the SPA calls it.
  - `GET /api/admin/data-integrity/counts`.

**B2. Reported as untested, but tested.** These 11 baseline entries are wrong because of G8:
- HLS init, segment and release: `api/test_playback_session_api.py:407,424,477`.
- DELETE `/api/files/{uuid}/cache`: `api/test_file_mutation_permissions.py:88,201`.
- PUT privacy profile restriction: `api/test_profile_withdraw_restrict.py:216`.
- POST `/api/admin/privacy-policy/purge`: `api/privacy_purge/test_privacy_purge_instance.py:194`.
- POST `/api/admin/local-models/licence-acceptances`: `api/test_local_models_endpoints.py:261`.
- The search-rebuild routes and imohash start: `api/test_deployment_ops_gating.py`. This only tests the refusal path;
  there is no behaviour test.

#### 3.4 Table C: endpoints whose only job is to send a Celery task (join with JOB-1's `delete` list)

"Only job" means: an auth or guard check, the publish, then a status or task id in the response. All of these
handlers are 39 lines or shorter; 3 were read in full. The full list of 42 is in `scripts/dispatching.txt`.

| Endpoint | file:line | Task sent | verified |
|---|---|---|---|
| POST /api/admin/media-duration-backfill | admin_maintenance.py:207 | recovery.media_duration_backfill (only dispatcher) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/imohash-recompute/start | admin_maintenance.py:342 | imohash_recompute.recompute_all (also dispatched at startup) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/search/rebuild | search_rebuild.py:128 | search.chunk_rebuild_start (2 other dispatchers) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/search/rebuild/rollback | search_rebuild.py:176 | search.chunk_rebuild_rollback (only dispatcher) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/embeddings/migration/finalize | embedding_migration.py:304 | finalize_v4_migration (only dispatcher) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/privacy-policy/purge-reverify | privacy.py:414 | privacy.purge_reverify (also run by beat) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/redaction-policy/reindex | redaction_settings.py:296 | redaction.reindex_all | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/backup/run | backup_settings.py:342 | backup.run | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/backup/mirror/run | media_mirror_settings.py:211 | backup.mirror_run | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/directory-sync/run | directory_sync_settings.py:163 | directory.sync_run | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/settings/retention-config/run | admin_settings.py:359 | cleanup_expired_files (send_task) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/retroactive-auto-label | topics.py:225 | ai.retroactive_auto_label | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/watch-sources/{uuid}/scan | watch_sources.py:446 | watch_source.scan_single | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/tasks/system/startup-recovery | tasks_recovery.py:138 | system.startup_recovery | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/tasks/system/recover-all-user-files, POST …/recover-user-files/{uuid}, POST /api/my-files/request-recovery | tasks_recovery.py:179, :223; user_files.py:487 | system.recover_user_files | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/search/reembed-degraded | search_reindex.py:337 | search.reembed_degraded | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/speaker-attributes/migration/start | speaker_attribute_migration.py:97 | migrate_speaker_attributes (only dispatcher) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/data-integrity/storage | admin_storage_integrity.py:180 | storage_orphan_sweep | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/admin/data-integrity | admin_maintenance.py:160 | opensearch_orphan_cleanup | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/speaker-clusters/recluster | speaker_clusters.py:137 | speaker.recluster_all | confirmed (path:line refs and named symbols re-resolved at HEAD) |

Three more handlers dispatch a task but also do other work:
- `POST /api/files/batch-extract` (topics.py:149) → ai.extract_topics_batch (its only dispatcher).
- `POST /api/files/{uuid}/identify-speakers` (summarization.py:633) → ai.identify_speakers.
- `POST …/assign-profile` (speaker_profiles_matching.py:62) → process_speaker_update_background.

**Handoff to JOB-1:**
- The guard finds no dispatcher for these 13 tasks: auth_mail.security_notice, backfill_speaker_id_fields,
  cleanup.{deep_cleanup, emergency_recovery, health_check, run_periodic_cleanup}, compare_/export_transcript_baseline,
  imports.ingest_transcript, recovery.youtube_metadata_{backfill,fetch}, search.tenant_move_start, and
  tenant_backfill_organization_id.
- `imports.ingest_transcript` is a false positive. `api/endpoints/imports.py:142` passes `enqueue=ingest_transcript_task.delay` into `submit_import`.
- Deleting the A1 routes would orphan 4 tasks: finalize_v4_migration, search.chunk_rebuild_rollback,
  ai.extract_topics_batch, and recovery.media_duration_backfill.

#### 3.5 Reconciling the existing lists

**`test_route_has_a_caller.py`, stale strict xfails.** Because the pytest scanner cannot see these callers, the xfails
never XPASS:
- **10 support-access entries.** `lib/api/supportAccess.ts:142-148,214` calls them through the
  `TENANT_BASE[perspective]` map, and 10 components import that module. The recorded reason, "ships before its UI",
  no longer holds.
- **`/api/admin/voiceprint-upgrade/export.csv`.** It is called through an href (`VoiceprintUpgradeSettings.svelte:74`).

Move all 11 to `NO_FRONTEND_CALLER` with the call site recorded (BE-7).

**`test_route_has_a_caller.py`, other gaps:**
- `NO_FRONTEND_CALLER` lists `/api/llm-settings/status` with only an e2e caller as justification. That is weak.
- The 14 G3 routes are missing from the xfail list, because the pytest scanner also ignores the method.
- `/internal/alertmanager/webhook` is missing too, because the test only scans `/api/` paths.

**`test_auth_config_has_readers.py`:** `_NOT_YET_BRIDGED` is empty (:202), so there is nothing to reconcile.

**The 2 xfails in `test_comments.py` no longer exist.** `test_editing_it_is_403` (:467) and `test_deleting_it_is_403`
(:492) now run unmarked: `update_comment` and `delete_comment` take the request context (`comments.py:302,346`). The
module docstring at :1-21 still describes the missing tenant check and the 2 xfails, so it is stale (BE-7).

**Negative results for task 3:**
- There are no generated-client call sites; `openapi.d.ts` holds types only.
- The pytest scanner never finds a caller that the strict matcher rejects.
- Every entry in both pytest lists names a mounted route.

**Not verified for task 3:**
- The G3 method-only routes and `GET /api/admin/system/ai-summary` rest on the scanner plus a narrow `rg`. A dynamic
  `axiosInstance.request({method})` call would be missed.
- `/subtitles` might still be reached through an href in server-provided content.
- "Only job" in table C rests on handler size plus 3 full reads.
- Dispatches that pass through a service two or more calls away were not traced (56 publish sites in services outside
  `api/` and `tasks/`).

---

### Task 4: integer ids on the wire

What counts as an integer id here: an `id` that is a `Base` model's `Integer, primary_key=True` column, or an
`*_id` column that is a `ForeignKey(...id)` to one. Every model referenced below also has a public
`uuid` column, except `CustomVocabulary` and the rows behind `StorageOrphanFile`.

#### 4a. On the card (verified)

| Where | path:line | Integer is | Verdict | Fix | Owner | verified |
|---|---|---|---|---|---|---|
| PUT/DELETE /api/custom-vocabulary/{term_id} (path) | `api/endpoints/custom_vocabulary.py:197-199, 282-284` | `CustomVocabulary.id` PK (`models/custom_vocabulary.py:41`). The table has **no uuid column**. | confirmed | Add a `uuid` column (an Alembic revision with backfill), route `/{term_uuid}`, and look up by uuid in `find_vocabulary_term`. The FE builds the path in `frontend/src/lib/api/asrSettings.ts:674` (`BASE_PATH='/custom-vocabulary'`). | BE-10 (+FE) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `user_id`, `target_user_id` query on GET /api/admin/audit-logs, /api/org-admin/audit-logs, /api/org-admin/audit-logs/export | `c_param_ints.py` output; resolved in `org_admin.py:83-120` (`org_audit_query`) | `user.id` PK (the audit store maps them as `integer`, `auth/audit.py:79-81`) | confirmed. `user_uuid` / `target_user_uuid` already exist beside them (`org_admin.py:91, 93`). | Delete the int params and keep the uuid ones. | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `user_id` query on GET /api/admin/timing | `admin_timing.py` (`list_recent_timings`, `user_id: int \| None = Query(...)`) | `user.id` | confirmed | Replace with `user_uuid` | BE-10 | confirmed (admin\_timing.py list\_recent\_timings takes user\_id int) |
| `collection_id` query on GET /api/search, /api/search/facets | `api/endpoints/search_params.py:38, 55, 87-97, 123-128` | collection PK | confirmed. `collection_uuid` already exists and the two are mutually exclusive (:87). No SPA caller sends `collection_id` (`rg -n collection_id frontend/src --glob '!*.test.ts'` finds only `collection_ids`, which are uuids). | Delete `collection_id` | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| AuthConfigResponse.id, AuthConfigAuditResponse.id | `schemas/auth_config.py:51, 66`; built at `api/endpoints/auth_config.py:182` | `auth_config.id` / `auth_config_audit.id` PKs; `uuid` sits beside both (:52, :67) | confirmed | Drop the `id` field | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| **Citation.id** | `schemas/chat.py:198` | **NOT a PK**: an ordinal citation number. `services/chat/citations.py:197` `"id": index` and :271 `"id": citation_id` (the `[n]` in the answer text). | **NOT A DEFECT**; remove it from BE-10's card | none | BE-10 (card edit) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| StorageOrphanFile.file_id / user_id | `api/endpoints/admin_storage_integrity.py:40-46` | Former `media_file.id` / `user.id`, parsed from object keys. The row is gone, so no uuid exists to map to. | confirmed, but it needs a choice | Return the object-key prefix (an opaque string) instead of two ints; the admin UI only needs it for display and delete. | owner (decision) → BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

#### 4b. New for BE-10 (not named on its card)

| Route(s) | path:line | Integer on the wire | Verdict | Fix | Owner | verified |
|---|---|---|---|---|---|---|
| GET/POST /api/asr-settings, GET/PUT /api/asr-settings/config/{config_uuid}, GET /api/asr-settings/status (and every other caller of `_config_to_dict`: `asr_settings.py:123, 125, 141, 230, 408`; `asr_provider_catalog.py:173`) | `api/endpoints/asr_config_state.py:74-77`; `asr_settings.py:127` | `"id": config.id`, `"user_id": config.user_id`, `"active_config_id": active_config_id` | **LIVE**. `shared_configs` (:125) hands every caller the **other users'** integer user PKs. `uuid` and `active_config_uuid` already exist beside them (:75, :128). | Drop `id`, `user_id` and `active_config_id`; add a response_model (these routes are `response_model=Any`) | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/custom-vocabulary (list), POST, PUT | `custom_vocabulary.py:81-83` (`_term_to_dict`, used at :133-134, :194, :262) | `"id": term.id`, `"user_id": term.user_id` | LIVE. The card says only "check" the list; `user_id` is new. | `uuid` (after the migration above); drop `user_id` (`is_system` already carries the meaning) | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/llm/status | `api/endpoints/llm_status.py:50, 62, 115` | `"user_id": user_id` (the caller's own `user.id`) | LIVE (own id) | Drop the key | BE-10 | corrected: "user\_id": user\_id is at llm\_status.py:52, 64, 117 (50, 62, 115 are the dict openers) |
| GET /api/search | `api/endpoints/search_helpers.py:69-70` and `:366-367` (`SearchHit.file_id: int`, `services/search/search_types.py:40`; `summary_search.py:85, 246`) | `results[].file_id`, `summary_results[].file_id` = `media_file.id` | **LIVE**, default config, every search. The route is `response_model=dict`, so nothing filters it. The FE types it (`frontend/src/stores/search.ts:25, 59` `file_id: number`). | Drop `file_id` (`file_uuid` is already beside it); the FE removes the field | BE-10 (+FE) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/search/degraded-embeddings | `api/endpoints/search_reindex.py:291-295` | `files[].user_id` | LIVE (admin/scoped) | Owner uuid, or drop it (`affected_users` is already a count) | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/admin/timing, /api/admin/timing/{task_id}, /api/admin/timing-summary/recent | `admin_timing.py:38-44` (`_row_to_dict` dumps every column); `:122-124` | `file_id`, `user_id` (FKs, `models/pipeline_timing.py:48, 51`) | LIVE (admin) | Serialise through a schema with `file_uuid`/`user_uuid` (a join, or a lookup in the repository) | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/admin/audit-logs, GET /api/org-admin/audit-logs (bodies) and both exports | `auth/audit_query.py:191` `logs = [{**hit["_source"], "id": hit["_id"]} …]`; `api/audit_export.py:21-35, :72` | `user_id`, `target_user_id`, `organization_id` from the OpenSearch doc (mapped `integer`, `auth/audit.py:79-81`) | LIVE (admin) | Map ints to uuids on read with one batched lookup, or start writing `user_uuid`/`target_user_uuid` into new events and map legacy ones on read. The audit index is append-only, so the read-side map is required either way. | BE-10 (owner decision on the stored shape) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/tasks | `api/endpoints/tasks.py:148` `task_id = f"task_{file.id}"` (returned as `"id"` at :165) | The synthesized task id embeds the `media_file` PK (enumerable) | LIVE: shown whenever a file has no Task row | `f"task_{file.uuid}"` | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| GET /api/speakers/debug/cross-media-data, /api/speakers/debug/cross-media-by-name | `api/endpoints/speakers_debug.py:170, 185, 209, 225, 362, 386, 410, 423` | `user_id`, `media_files[].id`, `speakers[].id/profile_id/media_file_id`, `profiles[].id`, `speaker_id`, `media_file_id` | LIVE (admin-only debug) | Use uuids; or delete the routes if task 3 finds no caller | BE-10 / BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/management/cleanup-orphaned | `files/management.py:534, 541` | The integer PK inside the `errors` strings | LIVE (admin) | uuid | BE-10 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

#### 4c. Checked and NOT a defect (stops re-litigation)

`task_id` / `active_task_id` / `Task.id` are Celery id strings (`models/media.py:773`
`id: Mapped[str] … # Celery task ID`).
- **Examples:** `tasks_system_health.py:73`, `user_files.py:240`, `files/management.py:432`.

Other dict ids are internal only:
- the prepare-upload duplicate `file_id`, which is a uuid (`utils/file_hash.py:148` "Returns: The UUID");
- `summary_status.py:110`, internal, since the wire uses `file_uuid` (:84);
- the chat kwargs at `chat/messages.py:421`;
- the OpenSearch/sync documents at `speaker_update.py:90, 391, 411` and `speakers_profile_workflow.py:504`;
- the internal create kwargs at `llm_settings.py:232` and `prompts.py:272`;
- the OpenSearch query bodies at `search_index_health.py:118`, `search_reindex.py:392` and `speakers_debug.py:98, 126`;
- the Celery kwargs at `url_video_import.py:234` and the pubsub payload at `websockets.py:489`.

Two more are internal only:
- **Audit kwargs:** `media_collections_shares.py:322/389/463` and `tags/sharing.py:73` carry `target_group_id` into `audit_logger.log` only.
- **Debug model ids:** `llm_local_endpoints.py:105/162` and `llm_model_discovery.py:219` carry string model ids.

Request bodies: no int-id field in any request model (`c_body_ints.py`, 0 hits).

---

### Handoffs

- **H1 → JOB-1 / BE-8b.** POST /api/files/{file_uuid}/retry-summary probes the LLM provider twice per request:
  `summary_status.py:196` (the requester's provider) and `tasks/summary_retry.py:202` (the file
  owner's provider). For a shared file the first check can 503 even though the owner's provider is the one
  that would run. Keep only the owner check. LATENT (shared-file case).
- **H2 → JOB-1.** `tasks/cleanup.py:106` returns `force_cleanup_orphaned_files` results whose
  `files_processed[].id` is the integer PK (`services/file_cleanup_cycle.py:327, 334, 350`). This matters only if that
  task result is ever surfaced through a task-status endpoint; not traced.

### Negative results

- No `async def` dependency anywhere in `api/` or `auth/`, so sync dependencies always run in the threadpool.
- No sync SQLAlchemy Session use in any async handler or helper beyond those the existing guard already
  pins. The ORM refresh-on-the-loop risk in `upload_media_file` was checked:
  `dispatch_upload_pipeline` does not commit `db` on success, so `db_file.id` / `jsonable_encoder(db_file)`
  at `files/__init__.py:175` and `upload.py:608-609` read loaded attributes, with no lazy SELECT.
- No `time.sleep`, `requests.*`, `subprocess`, MinIO/boto3/opensearch-py sync call, or Celery
  `.delay`/`.apply_async` left on the loop in any of the 31 handlers. Each one found is inside an offload.
- The WebSocket uses `redis.asyncio` throughout. No sync Redis.
- The SSE generators in `media_delivery.py` and `subtitles.py` are clean (async Redis, offloaded reads). The existing
  guard pins this.
- No integer id in any request body model.

### Not verified

- The worst-case loop stall for B2/B3/B6 against a slow or unreachable resolver; only the fast path was measured
  on this host (1-9 ms).
- Whether the HLS engine relay sets the exact Content-Types (task 2 row): read only, stack not run.
- Whether the FE generated types depend on the untyped shapes in task 2 (adding models regenerates the
  client; FE should regenerate and fix).
- H2's surfacing path.

## 7. SQL placement: one row per baseline entry

### 7.1 Batches

Sites are the sum of the three baselines (a statement can count in two of them). `BE-9a` and `BE-9b` take the two domain sets of section 7.2; `BE-9c` the rest of `backend/app`; `JOB-4` the tasks; `ENV-1` the three `system_settings_service.py` lines.

| Batch | Scope | Entries | Sites | verified |
|---|---|---|---|---|
| BE-9a.1 | privacy: purge_voiceprints (one module) | 4 | 85 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9a.2 | privacy: other purge modules, policy, views, export | 39 | 110 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9a.3 | privacy: erasure | 15 | 89 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9a.4 | governance | 35 | 120 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9a.5 | accounts and sign-in | 27 | 102 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9a.6 | organizations and access | 23 | 74 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9a.7 | jobs | 24 | 83 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9b.1 | tags | 27 | 97 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9b.2 | files and media | 34 | 109 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9b.3 | speakers | 36 | 119 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9b.4 | live, LLM, summaries | 29 | 113 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9b.5 | pipeline and models | 30 | 108 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9b.6 | search, chat and the rest | 60 | 114 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9c.1 | app/scripts | 40 | 104 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| BE-9c.2 | auth, legal, utils, core, startup, db, models, initial_data | 29 | 64 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| ENV-1 | system_settings_service | 3 | 12 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| JOB-4 | tasks (JOB-4 cuts it in two by JOB-1's domains; targets follow JOB-1's tasks/<domain>/ folders, never a flat tasks/*_queries.py) | 75 | 204 | confirmed (entries and sites re-summed from the 530 per-entry rows and the three baselines: equal) |
| **Total** | | **530** | **1707** | confirmed (530 entries = 530 baseline lines; 1707 sites = sum of baseline counts) |

### 7.2 The two sets of `services` domains (BE-9a/BE-9b and BE-8c/BE-8d)

Cut by domain, never by file, so no repository module has two writers. Site counts are the three SQL baselines together, after BE-6's moves (an endpoint's sites count with the domain its repository module lives in).

| Set | Lanes | Domains | Sites | verified |
|---|---|---|---|---|
| Governance and operations | BE-9a, BE-8c | access, accounts, audit, auth, erasure_receipt, holds, jobs, organizations, privacy, scim, takedown, trash | 663 | confirmed (9a batches sum to 663 sites) |
| Content and processing | BE-9b, BE-8d | asr, backup, captions, chat, clustering, diarization, embeddings, engine_roles, files, ingest_artifacts, live, llm, local_models, media, media_collections, media_sources, notifications, opensearch_service, playback, redaction, search, speaker_matching, speakers, storage, summaries, system, tags, transcript_document, transcript_import, transcription, transcripts, voiceprint_upgrade, watch_sources | 660 | confirmed (9b batches sum to 660 sites; note 8.3 prose says 651 each, stale) |

### 7.3 Sites whose fix changes behaviour (BE-9 step 3)

Found with `check_query_bounds.locate()` over the baselined entries and the `offset` entry of `sql_layer.txt`. `query_in_loop` fixes return the same result and are not listed.

| Site | Rule | Function | Reaches the wire? | What a bound changes | Owner | verified |
|---|---|---|---|---|---|---|
| `services/scim_queries.py` | offset | `SCIM list paging` | yes: SCIM `startIndex`/`count` | Nothing may change: RFC 7644 section 3.4.2.4 fixes index paging. A reasoned guard exemption, decided by the phase review | BE-9a.5 | confirmed (line shows the named unbounded or unordered query) |
| `services/scim_token_service.py:140` | unbounded_read | `list_tokens` | yes: the admin SCIM token list | A limit or cursor changes the admin response shape | BE-9a.5, phase review | confirmed (line shows the named unbounded or unordered query) |
| `services/speaker_profile_queries.py:151` | unbounded_read | `list_all_speaker_profiles` | yes: speaker profile list | A page or cursor changes the response | BE-9b.3, phase review | confirmed (line shows the named unbounded or unordered query) |
| `services/watch_email_queries.py:28` | unbounded_read | `list_email_configs_with_links` | yes: watch-source email settings | As above | BE-9b.5, phase review | confirmed (line shows the named unbounded or unordered query) |
| `services/watch_email_queries.py:37` | unbounded_read | `list_all_configs_by_name` | yes: as above | As above | BE-9b.5, phase review | confirmed (line shows the named unbounded or unordered query) |
| `services/erasure_ledger_service.py:370` | unbounded_read | `restore_from_journal` | no: a recovery sweep | `yield_per` or a keyset loop; same result | BE-9a.3 | confirmed (line shows the named unbounded or unordered query) |
| `services/voiceprint_orphan_sweep.py:67,75,83` | unbounded_read | `_db_speaker_uuids, _db_profile_uuids, _db_cluster_uuids` | no: a sweep | keyset loop through `app/db/keyset.py`; same result | BE-9b.3 | confirmed (line shows the named unbounded or unordered query) |
| `services/opensearch_service/client.py:125` | unordered_page | `_org_file_ids_of` | no: internal | add `ORDER BY id`; same set | BE-9b.6 | confirmed (line shows the named unbounded or unordered query) |
| `tasks/opensearch_integrity_task.py:74,84,99; tasks/tenant_backfill_task.py:137` | unbounded_read | `integrity and backfill sweeps` | no | keyset loop; same result | JOB-4 | confirmed (line shows the named unbounded or unordered query) |

**`app/db` cannot hold ORM repositories.** L1 says `db/` holds "shared repositories", but the layers contract puts `db` at the bottom (`db : utils : core`), below `models`; `app/db` imports nothing from `models` today. A repository that queries ORM classes lives in the owning `services/<domain>/` (or `models` moves below `db` in the contract: an owner decision). The targets above follow that. Owner list, item 3.

### 7.4 One row per baseline entry

`target` is the repository module the statements move to, by its final path (after BE-6). `itself` means the entry is already a repository module and needs plan tests, not a move. `new` modules are created by the batch that owns them; before writing one, the lane searches the domain's existing repository modules for a function that reads the same table by the same predicate.

| Baseline | Path today | Rule | Sites | Final path (if it moves) | Target repository module | State | Batch | verified |
|---|---|---|---|---|---|---|---|---|
| query_bounds | `backend/app/services/privacy/purge_voiceprints.py` | query_in_loop | 11 |  | `backend/app/services/privacy/purge_voiceprints_queries.py` | new | BE-9a.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_voiceprints.py` | core_builder | 45 |  | `backend/app/services/privacy/purge_voiceprints_queries.py` | new | BE-9a.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_voiceprints.py` | execute | 28 |  | `backend/app/services/privacy/purge_voiceprints_queries.py` | new | BE-9a.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_voiceprints.py` | orm_query | 1 |  | `backend/app/services/privacy/purge_voiceprints_queries.py` | new | BE-9a.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/api/endpoints/privacy.py` | orm_query | 1 | `backend/app/api/endpoints/privacy/privacy.py` | `backend/app/services/privacy/privacy_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/privacy/dsr_link_queries.py` | uncovered | 1 |  | `backend/app/services/privacy/dsr_link_queries.py` | itself | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/privacy/dsr_queries.py` | uncovered | 1 |  | `backend/app/services/privacy/dsr_queries.py` | itself | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/export/builder.py` | orm_query | 2 |  | `backend/app/services/privacy/export/builder_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/export/runner.py` | orm_query | 2 |  | `backend/app/services/privacy/export/runner_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/privacy/export_queries.py` | uncovered | 1 |  | `backend/app/services/privacy/export_queries.py` | itself | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/label_reindex.py` | core_builder | 4 |  | `backend/app/services/privacy/label_reindex_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/label_reindex.py` | execute | 4 |  | `backend/app/services/privacy/label_reindex_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/label_reindex.py` | orm_query | 2 |  | `backend/app/services/privacy/label_reindex_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/migration_scope.py` | orm_query | 1 |  | `backend/app/services/privacy/migration_scope_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/privacy/policy.py` | query_in_loop | 1 |  | `backend/app/services/privacy/policy_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/policy.py` | orm_query | 8 |  | `backend/app/services/privacy/policy_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/policy_admin.py` | core_builder | 6 |  | `backend/app/services/privacy/policy_admin_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/policy_admin.py` | execute | 6 |  | `backend/app/services/privacy/policy_admin_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/profile_consent_gate.py` | core_builder | 4 |  | `backend/app/services/privacy/profile_consent_gate_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/profile_consent_gate.py` | execute | 3 |  | `backend/app/services/privacy/profile_consent_gate_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/privacy/purge.py` | query_in_loop | 2 |  | `backend/app/services/privacy/purge_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge.py` | core_builder | 3 |  | `backend/app/services/privacy/purge_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge.py` | execute | 2 |  | `backend/app/services/privacy/purge_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge.py` | orm_query | 4 |  | `backend/app/services/privacy/purge_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_file_guard.py` | core_builder | 4 |  | `backend/app/services/privacy/purge_file_guard_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_file_guard.py` | execute | 3 |  | `backend/app/services/privacy/purge_file_guard_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/privacy/purge_pending.py` | query_in_loop | 2 |  | `backend/app/services/privacy/purge_pending_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_pending.py` | core_builder | 4 |  | `backend/app/services/privacy/purge_pending_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_pending.py` | execute | 4 |  | `backend/app/services/privacy/purge_pending_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_pending.py` | orm_query | 4 |  | `backend/app/services/privacy/purge_pending_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_profile_scope.py` | core_builder | 2 |  | `backend/app/services/privacy/purge_profile_scope_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_residual.py` | core_builder | 12 |  | `backend/app/services/privacy/purge_residual_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/purge_residual.py` | execute | 1 |  | `backend/app/services/privacy/purge_residual_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/privacy/redact_view.py` | query_in_loop | 2 |  | `backend/app/services/privacy/redact_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/redact_view.py` | core_builder | 3 |  | `backend/app/services/privacy/redact_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/redact_view.py` | execute | 1 |  | `backend/app/services/privacy/redact_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/redact_view.py` | orm_query | 3 |  | `backend/app/services/privacy/redact_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/privacy/retention_steps.py` | query_in_loop | 2 |  | `backend/app/services/privacy/retention_steps_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/retention_steps.py` | orm_query | 1 |  | `backend/app/services/privacy/retention_steps_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/settings_linked.py` | execute | 1 |  | `backend/app/services/privacy/settings_linked_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/settings_linked.py` | text | 1 |  | `backend/app/services/privacy/settings_linked_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/settings_registry.py` | core_builder | 1 |  | `backend/app/services/privacy/settings_registry_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/settings_registry.py` | execute | 1 |  | `backend/app/services/privacy/settings_registry_queries.py` | new | BE-9a.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/erasure_index_reconcile.py` | query_in_loop | 2 | `backend/app/services/privacy/erasure_index_reconcile.py` | `backend/app/services/privacy/erasure_index_reconcile_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_index_reconcile.py` | orm_query | 4 | `backend/app/services/privacy/erasure_index_reconcile.py` | `backend/app/services/privacy/erasure_index_reconcile_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/erasure_ledger_service.py` | unbounded_read | 1 | `backend/app/services/privacy/erasure_ledger_service.py` | `backend/app/services/privacy/erasure_ledger_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_ledger_service.py` | core_builder | 1 | `backend/app/services/privacy/erasure_ledger_service.py` | `backend/app/services/privacy/erasure_ledger_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_ledger_service.py` | orm_query | 6 | `backend/app/services/privacy/erasure_ledger_service.py` | `backend/app/services/privacy/erasure_ledger_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_notifications.py` | orm_query | 6 | `backend/app/services/privacy/erasure_notifications.py` | `backend/app/services/privacy/erasure_notifications_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_org_member_rerun.py` | orm_query | 3 | `backend/app/services/privacy/erasure_org_member_rerun.py` | `backend/app/services/privacy/erasure_org_member_rerun_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/gdpr_erasure_service.py` | query_in_loop | 1 | `backend/app/services/privacy/gdpr_erasure_service.py` | `backend/app/services/privacy/gdpr_erasure_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/gdpr_erasure_service.py` | orm_query | 26 | `backend/app/services/privacy/gdpr_erasure_service.py` | `backend/app/services/privacy/gdpr_erasure_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/gdpr_erasure_steps.py` | query_in_loop | 1 | `backend/app/services/privacy/gdpr_erasure_steps.py` | `backend/app/services/privacy/gdpr_erasure_steps_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/gdpr_erasure_steps.py` | orm_query | 11 | `backend/app/services/privacy/gdpr_erasure_steps.py` | `backend/app/services/privacy/gdpr_erasure_steps_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/identity_reverify.py` | core_builder | 8 |  | `backend/app/services/privacy/identity_reverify_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/privacy/identity_reverify.py` | execute | 6 |  | `backend/app/services/privacy/identity_reverify_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/scheduled_erasure_service.py` | orm_query | 10 | `backend/app/services/privacy/scheduled_erasure_service.py` | `backend/app/services/privacy/scheduled_erasure_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/self_erasure_service.py` | orm_query | 3 | `backend/app/services/privacy/self_erasure_service.py` | `backend/app/services/privacy/self_erasure_queries.py` | new | BE-9a.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/audit_outbox.py` | query_in_loop | 2 | `backend/app/services/audit/audit_outbox.py` | `backend/app/services/audit/audit_outbox_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/audit_outbox.py` | execute | 6 | `backend/app/services/audit/audit_outbox.py` | `backend/app/services/audit/audit_outbox_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/audit_outbox.py` | text | 6 | `backend/app/services/audit/audit_outbox.py` | `backend/app/services/audit/audit_outbox_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/audit_spool.py` | connection | 1 | `backend/app/services/audit/audit_spool.py` | `backend/app/services/audit/audit_spool_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/audit_spool.py` | core_builder | 1 | `backend/app/services/audit/audit_spool.py` | `backend/app/services/audit/audit_spool_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/audit_spool.py` | execute | 1 | `backend/app/services/audit/audit_spool.py` | `backend/app/services/audit/audit_spool_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/content_audit.py` | orm_query | 1 | `backend/app/services/audit/content_audit.py` | `backend/app/services/audit/content_audit_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/content_hold_records.py` | query_in_loop | 1 | `backend/app/services/holds/content_hold_records.py` | `backend/app/services/holds/content_hold_records_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/content_hold_records.py` | core_builder | 8 | `backend/app/services/holds/content_hold_records.py` | `backend/app/services/holds/content_hold_records_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/content_hold_records.py` | execute | 8 | `backend/app/services/holds/content_hold_records.py` | `backend/app/services/holds/content_hold_records_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/content_hold_service.py` | core_builder | 4 | `backend/app/services/holds/content_hold_service.py` | `backend/app/services/holds/content_hold_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/content_hold_service.py` | execute | 4 | `backend/app/services/holds/content_hold_service.py` | `backend/app/services/holds/content_hold_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/content_hold_service.py` | orm_query | 1 | `backend/app/services/holds/content_hold_service.py` | `backend/app/services/holds/content_hold_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/erasure_receipt/capture.py` | query_in_loop | 1 |  | `backend/app/services/erasure_receipt/capture_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_receipt/capture.py` | core_builder | 14 |  | `backend/app/services/erasure_receipt/capture_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_receipt/capture.py` | execute | 13 |  | `backend/app/services/erasure_receipt/capture_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_receipt/inventory.py` | core_builder | 1 |  | `backend/app/services/erasure_receipt/inventory_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_receipt/inventory.py` | execute | 1 |  | `backend/app/services/erasure_receipt/inventory_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_receipt/inventory.py` | text | 1 |  | `backend/app/services/erasure_receipt/inventory_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/erasure_receipt/read_queries.py` | uncovered | 5 |  | `backend/app/services/erasure_receipt/read_queries.py` | itself | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/erasure_receipt/stores_external.py` | orm_query | 1 |  | `backend/app/services/erasure_receipt/stores_external_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/hold_guard.py` | core_builder | 7 | `backend/app/services/holds/hold_guard.py` | `backend/app/services/holds/hold_guard_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/hold_guard.py` | execute | 3 | `backend/app/services/holds/hold_guard.py` | `backend/app/services/holds/hold_guard_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/media_revocation_cache.py` | orm_query | 1 | `backend/app/services/takedown/media_revocation_cache.py` | `backend/app/services/takedown/media_revocation_cache_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/takedown_notice_service.py` | orm_query | 6 | `backend/app/services/takedown/takedown_notice_service.py` | `backend/app/services/takedown/takedown_notice_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/takedown_notification_service.py` | query_in_loop | 2 | `backend/app/services/takedown/takedown_notification_service.py` | `backend/app/services/takedown/takedown_notification_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/takedown_notification_service.py` | orm_query | 3 | `backend/app/services/takedown/takedown_notification_service.py` | `backend/app/services/takedown/takedown_notification_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/takedown_predicates.py` | orm_query | 1 | `backend/app/services/takedown/takedown_predicates.py` | `backend/app/services/takedown/takedown_predicates_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/takedown_service.py` | orm_query | 1 | `backend/app/services/takedown/takedown_service.py` | `backend/app/services/takedown/takedown_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/trash_access.py` | orm_query | 3 | `backend/app/services/trash/trash_access.py` | `backend/app/services/trash/trash_access_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/trash_purge.py` | orm_query | 2 | `backend/app/services/trash/trash_purge.py` | `backend/app/services/trash/trash_purge_queries.py` | new | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/trash_service.py` | query_in_loop | 1 | `backend/app/services/trash/trash_service.py` | `backend/app/services/trash/trash_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/trash_service.py` | core_builder | 3 | `backend/app/services/trash/trash_service.py` | `backend/app/services/trash/trash_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/trash_service.py` | execute | 3 | `backend/app/services/trash/trash_service.py` | `backend/app/services/trash/trash_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/trash_service.py` | orm_query | 3 | `backend/app/services/trash/trash_service.py` | `backend/app/services/trash/trash_queries.py` | existing | BE-9a.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/api/endpoints/auth/sessions.py` | orm_query | 3 |  | `backend/app/services/auth/sessions_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/email_verification.py` | orm_query | 6 | `backend/app/services/auth/email_verification.py` | `backend/app/services/auth/email_verification_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/invitations.py` | orm_query | 6 | `backend/app/services/auth/invitations.py` | `backend/app/services/auth/invitations_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/password_reset.py` | orm_query | 8 | `backend/app/services/auth/password_reset.py` | `backend/app/services/auth/password_reset_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/account_lifecycle_service.py` | query_in_loop | 1 | `backend/app/services/accounts/account_lifecycle_service.py` | `backend/app/services/accounts/account_lifecycle_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/account_lifecycle_service.py` | orm_query | 2 | `backend/app/services/accounts/account_lifecycle_service.py` | `backend/app/services/accounts/account_lifecycle_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/account_purge.py` | orm_query | 5 | `backend/app/services/accounts/account_purge.py` | `backend/app/services/accounts/account_purge_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/account_security_service.py` | orm_query | 1 | `backend/app/services/accounts/account_security_service.py` | `backend/app/services/accounts/account_security_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/auth_config_service.py` | query_in_loop | 1 | `backend/app/services/auth/auth_config_service.py` | `backend/app/services/auth/auth_config_queries.py` | existing | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/auth_config_service.py` | orm_query | 6 | `backend/app/services/auth/auth_config_service.py` | `backend/app/services/auth/auth_config_queries.py` | existing | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/auth_mail_config_service.py` | orm_query | 1 | `backend/app/services/auth/auth_mail_config_service.py` | `backend/app/services/auth/auth_mail_config_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/demo_session_service.py` | orm_query | 2 | `backend/app/services/auth/demo_session_service.py` | `backend/app/services/auth/demo_session_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/directory_sync_service.py` | orm_query | 1 | `backend/app/services/auth/directory_sync_service.py` | `backend/app/services/auth/directory_sync_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/email_service.py` | orm_query | 1 | `backend/app/services/auth/email_service.py` | `backend/app/services/auth/email_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/idp_group_mapping_service.py` | orm_query | 2 | `backend/app/services/auth/idp_group_mapping_service.py` | `backend/app/services/auth/idp_group_mapping_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/reauth.py` | orm_query | 1 | `backend/app/services/auth/reauth.py` | `backend/app/services/auth/reauth_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/scim_group_service.py` | orm_query | 3 | `backend/app/services/scim/scim_group_service.py` | `backend/app/services/scim/scim_group_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/scim_queries.py` | offset | 2 | `backend/app/services/scim/scim_queries.py` | `backend/app/services/scim/scim_queries.py` | itself | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/scim_token_service.py` | unbounded_read | 1 | `backend/app/services/scim/scim_token_service.py` | `backend/app/services/scim/scim_token_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/scim_token_service.py` | orm_query | 3 | `backend/app/services/scim/scim_token_service.py` | `backend/app/services/scim/scim_token_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/session_cap_service.py` | query_in_loop | 1 | `backend/app/services/auth/session_cap_service.py` | `backend/app/services/auth/session_cap_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/session_cap_service.py` | execute | 1 | `backend/app/services/auth/session_cap_service.py` | `backend/app/services/auth/session_cap_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/session_cap_service.py` | orm_query | 1 | `backend/app/services/auth/session_cap_service.py` | `backend/app/services/auth/session_cap_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/session_cap_service.py` | text | 1 | `backend/app/services/auth/session_cap_service.py` | `backend/app/services/auth/session_cap_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/user_deletion_service.py` | orm_query | 29 | `backend/app/services/accounts/user_deletion_service.py` | `backend/app/services/accounts/user_deletion_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/user_setting_queries.py` | uncovered | 12 | `backend/app/services/accounts/user_setting_queries.py` | `backend/app/services/accounts/user_setting_queries.py` | itself | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/user_settings_helpers.py` | orm_query | 1 | `backend/app/services/accounts/user_settings_helpers.py` | `backend/app/services/accounts/user_settings_queries.py` | new | BE-9a.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/api/endpoints/admin_removed_members.py` | orm_query | 1 | `backend/app/api/endpoints/organizations/admin_removed_members.py` | `backend/app/services/organizations/admin_removed_members_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/core/tenant_limits.py` | orm_query | 1 | `backend/app/services/organizations/tenant_limits.py` | `backend/app/services/organizations/tenant_limits_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/group_file_index_service.py` | orm_query | 2 | `backend/app/services/access/group_file_index_service.py` | `backend/app/services/access/group_file_index_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/org_content_transfer.py` | query_in_loop | 7 | `backend/app/services/organizations/org_content_transfer.py` | `backend/app/services/organizations/org_content_transfer_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/org_content_transfer.py` | core_builder | 7 | `backend/app/services/organizations/org_content_transfer.py` | `backend/app/services/organizations/org_content_transfer_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/org_content_transfer.py` | execute | 8 | `backend/app/services/organizations/org_content_transfer.py` | `backend/app/services/organizations/org_content_transfer_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/org_content_transfer.py` | orm_query | 6 | `backend/app/services/organizations/org_content_transfer.py` | `backend/app/services/organizations/org_content_transfer_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/organization_owner.py` | orm_query | 6 | `backend/app/services/organizations/organization_owner.py` | `backend/app/services/organizations/organization_owner_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/organization_service.py` | orm_query | 3 | `backend/app/services/organizations/organization_service.py` | `backend/app/services/organizations/organization_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/platform_access.py` | core_builder | 2 | `backend/app/services/access/platform_access.py` | `backend/app/services/access/platform_access_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/platform_access.py` | execute | 2 | `backend/app/services/access/platform_access.py` | `backend/app/services/access/platform_access_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/platform_bypass.py` | core_builder | 1 | `backend/app/services/access/platform_bypass.py` | `backend/app/services/access/platform_bypass_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/platform_bypass.py` | execute | 1 | `backend/app/services/access/platform_bypass.py` | `backend/app/services/access/platform_bypass_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/removed_member_service.py` | orm_query | 5 | `backend/app/services/organizations/removed_member_service.py` | `backend/app/services/organizations/removed_member_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/support_access_lifecycle.py` | core_builder | 2 | `backend/app/services/access/support_access_lifecycle.py` | `backend/app/services/access/support_access_lifecycle_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/support_access_lifecycle.py` | execute | 2 | `backend/app/services/access/support_access_lifecycle.py` | `backend/app/services/access/support_access_lifecycle_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/support_access_lifecycle.py` | orm_query | 3 | `backend/app/services/access/support_access_lifecycle.py` | `backend/app/services/access/support_access_lifecycle_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/support_access_service.py` | orm_query | 3 | `backend/app/services/access/support_access_service.py` | `backend/app/services/access/support_access_queries.py` | existing | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/tenant_stamp_backfill.py` | query_in_loop | 1 | `backend/app/services/organizations/tenant_stamp_backfill.py` | `backend/app/services/organizations/tenant_stamp_backfill_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tenant_stamp_backfill.py` | execute | 3 | `backend/app/services/organizations/tenant_stamp_backfill.py` | `backend/app/services/organizations/tenant_stamp_backfill_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tenant_stamp_backfill.py` | text | 3 | `backend/app/services/organizations/tenant_stamp_backfill.py` | `backend/app/services/organizations/tenant_stamp_backfill_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/uuid_helpers.py` | orm_query | 2 | `backend/app/services/access/uuid_helpers.py` | `backend/app/services/access/uuid_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/tenant_sharing.py` | orm_query | 3 | `backend/app/services/access/tenant_sharing.py` | `backend/app/services/access/tenant_sharing_queries.py` | new | BE-9a.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/core/celery_metrics.py` | orm_query | 2 |  | `backend/app/services/jobs/job_metrics_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/core/task_replay.py` | orm_query | 2 |  | `backend/app/services/jobs/task_status_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/dispatch_priority.py` | orm_query | 1 | `backend/app/services/jobs/dispatch_priority.py` | `backend/app/services/jobs/dispatch_priority_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_detection_errors.py` | orm_query | 6 | `backend/app/services/jobs/task_detection_errors.py` | `backend/app/services/jobs/task_detection_errors_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_detection_post_transcription.py` | orm_query | 10 | `backend/app/services/jobs/task_detection_post_transcription.py` | `backend/app/services/jobs/task_detection_post_transcription_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/task_detection_stuck.py` | query_in_loop | 1 | `backend/app/services/jobs/task_detection_stuck.py` | `backend/app/services/jobs/task_detection_stuck_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_detection_stuck.py` | orm_query | 10 | `backend/app/services/jobs/task_detection_stuck.py` | `backend/app/services/jobs/task_detection_stuck_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/task_recovery_post_transcription.py` | query_in_loop | 1 | `backend/app/services/jobs/task_recovery_post_transcription.py` | `backend/app/services/jobs/task_recovery_post_transcription_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_recovery_post_transcription.py` | orm_query | 1 | `backend/app/services/jobs/task_recovery_post_transcription.py` | `backend/app/services/jobs/task_recovery_post_transcription_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/task_recovery_retry.py` | query_in_loop | 2 | `backend/app/services/jobs/task_recovery_retry.py` | `backend/app/services/jobs/task_recovery_retry_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_recovery_retry.py` | orm_query | 5 | `backend/app/services/jobs/task_recovery_retry.py` | `backend/app/services/jobs/task_recovery_retry_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/task_recovery_stuck.py` | query_in_loop | 1 | `backend/app/services/jobs/task_recovery_stuck.py` | `backend/app/services/jobs/task_recovery_stuck_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_recovery_stuck.py` | orm_query | 4 | `backend/app/services/jobs/task_recovery_stuck.py` | `backend/app/services/jobs/task_recovery_stuck_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/task_row_supersede.py` | query_in_loop | 1 | `backend/app/services/jobs/task_row_supersede.py` | `backend/app/services/jobs/task_row_supersede_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_row_supersede.py` | core_builder | 8 | `backend/app/services/jobs/task_row_supersede.py` | `backend/app/services/jobs/task_row_supersede_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/task_row_supersede.py` | execute | 6 | `backend/app/services/jobs/task_row_supersede.py` | `backend/app/services/jobs/task_row_supersede_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/utils/file_retry.py` | query_in_loop | 6 | `backend/app/services/jobs/file_retry.py` | `backend/app/services/jobs/file_retry_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/file_retry.py` | orm_query | 6 | `backend/app/services/jobs/file_retry.py` | `backend/app/services/jobs/file_retry_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/stuck_file_recovery.py` | core_builder | 1 | `backend/app/services/jobs/stuck_file_recovery.py` | `backend/app/services/jobs/stuck_file_recovery_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/stuck_file_recovery.py` | execute | 1 | `backend/app/services/jobs/stuck_file_recovery.py` | `backend/app/services/jobs/stuck_file_recovery_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/stuck_file_recovery.py` | orm_query | 1 | `backend/app/services/jobs/stuck_file_recovery.py` | `backend/app/services/jobs/stuck_file_recovery_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/task_cancel.py` | orm_query | 1 | `backend/app/services/jobs/task_cancel.py` | `backend/app/services/jobs/task_cancel_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/utils/task_utils.py` | query_in_loop | 1 |  | `backend/app/services/jobs/task_status_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/task_utils.py` | orm_query | 5 |  | `backend/app/services/jobs/task_status_queries.py` | new | BE-9a.7 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/auto_label_service.py` | orm_query | 5 | `backend/app/services/tags/auto_label_service.py` | `backend/app/services/tags/auto_label_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/auto_label_settings.py` | query_in_loop | 1 | `backend/app/services/tags/auto_label_settings.py` | `backend/app/services/tags/auto_label_settings_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/auto_label_settings.py` | orm_query | 2 | `backend/app/services/tags/auto_label_settings.py` | `backend/app/services/tags/auto_label_settings_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_bulk.py` | core_builder | 5 | `backend/app/services/tags/tag_bulk.py` | `backend/app/services/tags/tag_bulk_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_bulk.py` | execute | 3 | `backend/app/services/tags/tag_bulk.py` | `backend/app/services/tags/tag_bulk_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_bulk.py` | orm_query | 1 | `backend/app/services/tags/tag_bulk.py` | `backend/app/services/tags/tag_bulk_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_catalog.py` | core_builder | 6 | `backend/app/services/tags/tag_catalog.py` | `backend/app/services/tags/tag_catalog_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_catalog.py` | execute | 4 | `backend/app/services/tags/tag_catalog.py` | `backend/app/services/tags/tag_catalog_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_catalog.py` | orm_query | 1 | `backend/app/services/tags/tag_catalog.py` | `backend/app/services/tags/tag_catalog_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_collisions.py` | core_builder | 2 | `backend/app/services/tags/tag_collisions.py` | `backend/app/services/tags/tag_collisions_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_collisions.py` | execute | 2 | `backend/app/services/tags/tag_collisions.py` | `backend/app/services/tags/tag_collisions_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_files.py` | core_builder | 2 | `backend/app/services/tags/tag_files.py` | `backend/app/services/tags/tag_files_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_files.py` | execute | 2 | `backend/app/services/tags/tag_files.py` | `backend/app/services/tags/tag_files_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_fold.py` | core_builder | 6 | `backend/app/services/tags/tag_fold.py` | `backend/app/services/tags/tag_fold_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_fold.py` | execute | 6 | `backend/app/services/tags/tag_fold.py` | `backend/app/services/tags/tag_fold_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_operations.py` | core_builder | 7 | `backend/app/services/tags/tag_operations.py` | `backend/app/services/tags/tag_operations_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_operations.py` | execute | 6 | `backend/app/services/tags/tag_operations.py` | `backend/app/services/tags/tag_operations_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_scope.py` | core_builder | 5 | `backend/app/services/tags/tag_scope.py` | `backend/app/services/tags/tag_scope_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_scope.py` | execute | 1 | `backend/app/services/tags/tag_scope.py` | `backend/app/services/tags/tag_scope_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_service.py` | core_builder | 4 | `backend/app/services/tags/tag_service.py` | `backend/app/services/tags/tag_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_service.py` | execute | 8 | `backend/app/services/tags/tag_service.py` | `backend/app/services/tags/tag_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_sharing.py` | orm_query | 8 | `backend/app/services/tags/tag_sharing.py` | `backend/app/services/tags/tag_sharing_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/tag_stored_names.py` | query_in_loop | 1 | `backend/app/services/tags/tag_stored_names.py` | `backend/app/services/tags/tag_stored_names_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_stored_names.py` | core_builder | 3 | `backend/app/services/tags/tag_stored_names.py` | `backend/app/services/tags/tag_stored_names_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_stored_names.py` | execute | 2 | `backend/app/services/tags/tag_stored_names.py` | `backend/app/services/tags/tag_stored_names_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/tag_tenant_repair.py` | query_in_loop | 1 | `backend/app/services/tags/tag_tenant_repair.py` | `backend/app/services/tags/tag_tenant_repair_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/tag_tenant_repair.py` | orm_query | 3 | `backend/app/services/tags/tag_tenant_repair.py` | `backend/app/services/tags/tag_tenant_repair_queries.py` | new | BE-9b.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/api/endpoints/files/upload.py` | orm_query | 2 |  | `backend/app/services/files/upload_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/analytics_service.py` | orm_query | 4 | `backend/app/services/files/analytics_service.py` | `backend/app/services/files/analytics_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/backup_alerts.py` | orm_query | 1 | `backend/app/services/backup/backup_alerts.py` | `backend/app/services/backup/backup_alerts_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/collection_visibility.py` | query_in_loop | 1 | `backend/app/services/media_collections/collection_visibility.py` | `backend/app/services/media_collections/collection_visibility_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/comment_queries.py` | uncovered | 6 | `backend/app/services/files/comment_queries.py` | `backend/app/services/files/comment_queries.py` | itself | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_availability.py` | orm_query | 6 | `backend/app/services/files/file_availability.py` | `backend/app/services/files/file_availability_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/file_cleanup_cycle.py` | query_in_loop | 1 | `backend/app/services/files/file_cleanup_cycle.py` | `backend/app/services/files/file_cleanup_cycle_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_cleanup_cycle.py` | orm_query | 7 | `backend/app/services/files/file_cleanup_cycle.py` | `backend/app/services/files/file_cleanup_cycle_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/file_cleanup_service.py` | query_in_loop | 1 | `backend/app/services/files/file_cleanup_service.py` | `backend/app/services/files/file_cleanup_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_cleanup_service.py` | core_builder | 3 | `backend/app/services/files/file_cleanup_service.py` | `backend/app/services/files/file_cleanup_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_cleanup_service.py` | execute | 5 | `backend/app/services/files/file_cleanup_service.py` | `backend/app/services/files/file_cleanup_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_cleanup_service.py` | orm_query | 1 | `backend/app/services/files/file_cleanup_service.py` | `backend/app/services/files/file_cleanup_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_cleanup_service.py` | text | 2 | `backend/app/services/files/file_cleanup_service.py` | `backend/app/services/files/file_cleanup_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_provenance.py` | execute | 1 | `backend/app/services/files/file_provenance.py` | `backend/app/services/files/file_provenance_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_provenance.py` | orm_query | 2 | `backend/app/services/files/file_provenance.py` | `backend/app/services/files/file_provenance_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_provenance.py` | text | 2 | `backend/app/services/files/file_provenance.py` | `backend/app/services/files/file_provenance_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/file_route_queries.py` | uncovered | 26 | `backend/app/services/files/file_route_queries.py` | `backend/app/services/files/file_route_queries.py` | itself | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/hidden_media_service.py` | core_builder | 1 | `backend/app/services/files/hidden_media_service.py` | `backend/app/services/files/hidden_media_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/hidden_media_service.py` | execute | 2 | `backend/app/services/files/hidden_media_service.py` | `backend/app/services/files/hidden_media_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/hidden_media_service.py` | orm_query | 4 | `backend/app/services/files/hidden_media_service.py` | `backend/app/services/files/hidden_media_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/hidden_media_service.py` | text | 1 | `backend/app/services/files/hidden_media_service.py` | `backend/app/services/files/hidden_media_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/media_download_playlist.py` | query_in_loop | 1 | `backend/app/services/media_sources/media_download_playlist.py` | `backend/app/services/media_sources/media_download_playlist_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/media_download_playlist.py` | orm_query | 1 | `backend/app/services/media_sources/media_download_playlist.py` | `backend/app/services/media_sources/media_download_playlist_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/media_download_playlist.py` | text | 1 | `backend/app/services/media_sources/media_download_playlist.py` | `backend/app/services/media_sources/media_download_playlist_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/media_source_access.py` | orm_query | 2 | `backend/app/services/media_sources/media_source_access.py` | `backend/app/services/media_sources/media_source_access_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/post_processing_status.py` | orm_query | 1 | `backend/app/services/files/post_processing_status.py` | `backend/app/services/files/post_processing_status_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/storage_recovery_service.py` | query_in_loop | 2 | `backend/app/services/storage/storage_recovery_service.py` | `backend/app/services/storage/storage_recovery_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/storage_recovery_service.py` | orm_query | 3 | `backend/app/services/storage/storage_recovery_service.py` | `backend/app/services/storage/storage_recovery_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/upload_prepare_queries.py` | uncovered | 7 | `backend/app/services/files/upload_prepare_queries.py` | `backend/app/services/files/upload_prepare_queries.py` | itself | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/user_media_source_queries.py` | uncovered | 4 | `backend/app/services/media_sources/user_media_source_queries.py` | `backend/app/services/media_sources/user_media_source_queries.py` | itself | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/video_processing_service.py` | orm_query | 2 | `backend/app/services/media/video_processing_service.py` | `backend/app/services/media/video_processing_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/youtube_policy.py` | query_in_loop | 1 | `backend/app/services/media_sources/youtube_policy.py` | `backend/app/services/media_sources/youtube_policy_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/youtube_policy.py` | orm_query | 1 | `backend/app/services/media_sources/youtube_policy.py` | `backend/app/services/media_sources/youtube_policy_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/file_hash.py` | orm_query | 4 | `backend/app/services/files/file_hash.py` | `backend/app/services/files/file_hash_queries.py` | new | BE-9b.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/api/endpoints/speakers_merge.py` | query_in_loop | 1 | `backend/app/api/endpoints/speakers/speakers_merge.py` | `backend/app/services/speakers/speakers_merge_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/clustering/admin_ops.py` | orm_query | 4 |  | `backend/app/services/clustering/admin_ops_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/clustering/assignment.py` | query_in_loop | 1 |  | `backend/app/services/clustering/assignment_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/clustering/centroids.py` | orm_query | 1 |  | `backend/app/services/clustering/centroids_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/clustering/cluster_identity.py` | orm_query | 6 |  | `backend/app/services/clustering/cluster_identity_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/clustering/recluster.py` | query_in_loop | 2 |  | `backend/app/services/clustering/recluster_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/profile_embedding_service.py` | orm_query | 7 | `backend/app/services/speakers/profile_embedding_service.py` | `backend/app/services/speakers/profile_embedding_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/smart_speaker_suggestion_service.py` | orm_query | 1 | `backend/app/services/speakers/smart_speaker_suggestion_service.py` | `backend/app/services/speakers/smart_speaker_suggestion_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_attribute_settings.py` | orm_query | 2 | `backend/app/services/speakers/speaker_attribute_settings.py` | `backend/app/services/speakers/speaker_attribute_settings_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_avatar_service.py` | orm_query | 1 | `backend/app/services/speakers/speaker_avatar_service.py` | `backend/app/services/speakers/speaker_avatar_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/speaker_cleanup.py` | query_in_loop | 3 | `backend/app/services/speakers/speaker_cleanup.py` | `backend/app/services/speakers/speaker_cleanup_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_cleanup.py` | orm_query | 13 | `backend/app/services/speakers/speaker_cleanup.py` | `backend/app/services/speakers/speaker_cleanup_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_clustering_service.py` | orm_query | 3 | `backend/app/services/clustering/speaker_clustering_service.py` | `backend/app/services/clustering/speaker_clustering_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_correction_carryover.py` | orm_query | 6 | `backend/app/services/speakers/speaker_correction_carryover.py` | `backend/app/services/speakers/speaker_correction_carryover_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_identity_history.py` | core_builder | 1 | `backend/app/services/speakers/speaker_identity_history.py` | `backend/app/services/speakers/speaker_identity_history_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_identity_history.py` | execute | 5 | `backend/app/services/speakers/speaker_identity_history.py` | `backend/app/services/speakers/speaker_identity_history_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_identity_history.py` | orm_query | 3 | `backend/app/services/speakers/speaker_identity_history.py` | `backend/app/services/speakers/speaker_identity_history_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_identity_history.py` | text | 4 | `backend/app/services/speakers/speaker_identity_history.py` | `backend/app/services/speakers/speaker_identity_history_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_identity_moves.py` | orm_query | 4 | `backend/app/services/speakers/speaker_identity_moves.py` | `backend/app/services/speakers/speaker_identity_moves_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_identity_rules.py` | orm_query | 15 | `backend/app/services/speakers/speaker_identity_rules.py` | `backend/app/services/speakers/speaker_identity_rules_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/speaker_label_backfill.py` | query_in_loop | 1 | `backend/app/services/speakers/speaker_label_backfill.py` | `backend/app/services/speakers/speaker_label_backfill_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_label_backfill.py` | core_builder | 2 | `backend/app/services/speakers/speaker_label_backfill.py` | `backend/app/services/speakers/speaker_label_backfill_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_label_backfill.py` | orm_query | 2 | `backend/app/services/speakers/speaker_label_backfill.py` | `backend/app/services/speakers/speaker_label_backfill_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_matching/match_handling.py` | orm_query | 3 |  | `backend/app/services/speaker_matching/match_handling_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_matching/match_storage.py` | orm_query | 3 |  | `backend/app/services/speaker_matching/match_storage_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_matching/profiles.py` | orm_query | 2 |  | `backend/app/services/speaker_matching/profiles_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_matching/propagation.py` | orm_query | 5 |  | `backend/app/services/speaker_matching/propagation_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_matching_service.py` | orm_query | 1 | `backend/app/services/speaker_matching/speaker_matching_service.py` | `backend/app/services/speaker_matching/speaker_matching_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_profile_activity.py` | core_builder | 1 | `backend/app/services/speakers/speaker_profile_activity.py` | `backend/app/services/speakers/speaker_profile_activity_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_profile_activity.py` | execute | 1 | `backend/app/services/speakers/speaker_profile_activity.py` | `backend/app/services/speakers/speaker_profile_activity_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/speaker_profile_queries.py` | unbounded_read | 1 | `backend/app/services/speakers/speaker_profile_queries.py` | `backend/app/services/speakers/speaker_profile_queries.py` | itself | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_profile_rename.py` | orm_query | 3 | `backend/app/services/speakers/speaker_profile_rename.py` | `backend/app/services/speakers/speaker_profile_rename_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_provenance_view.py` | orm_query | 4 | `backend/app/services/speakers/speaker_provenance_view.py` | `backend/app/services/speakers/speaker_provenance_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/speaker_rename_tracker.py` | orm_query | 1 | `backend/app/services/speakers/speaker_rename_tracker.py` | `backend/app/services/speakers/speaker_rename_tracker_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/voiceprint_orphan_sweep.py` | unbounded_read | 3 | `backend/app/services/speakers/voiceprint_orphan_sweep.py` | `backend/app/services/speakers/voiceprint_orphan_sweep_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/voiceprint_orphan_sweep.py` | orm_query | 3 | `backend/app/services/speakers/voiceprint_orphan_sweep.py` | `backend/app/services/speakers/voiceprint_orphan_sweep_queries.py` | new | BE-9b.3 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/api/endpoints/summarization.py` | orm_query | 1 | `backend/app/api/endpoints/summaries/summarization.py` | `backend/app/services/summaries/summarization_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/ai_insights_companion.py` | orm_query | 2 | `backend/app/services/summaries/ai_insights_companion.py` | `backend/app/services/summaries/ai_insights_companion_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/auto_llm_settings.py` | orm_query | 1 | `backend/app/services/llm/auto_llm_settings.py` | `backend/app/services/llm/auto_llm_settings_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/file_summary_writes.py` | orm_query | 1 | `backend/app/services/summaries/file_summary_writes.py` | `backend/app/services/summaries/file_summary_writes_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/live/assembly_queries.py` | uncovered | 3 |  | `backend/app/services/live/assembly_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/live/assembly_redispatch.py` | query_in_loop | 2 |  | `backend/app/services/live/assembly_redispatch_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/live/checkpoint_queries.py` | uncovered | 3 |  | `backend/app/services/live/checkpoint_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/live/identity_carry.py` | core_builder | 4 |  | `backend/app/services/live/identity_carry_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/live/identity_carry.py` | execute | 4 |  | `backend/app/services/live/identity_carry_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/live/identity_carry.py` | orm_query | 2 |  | `backend/app/services/live/identity_carry_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/live/session_queries.py` | uncovered | 13 |  | `backend/app/services/live/session_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/live/sweeper.py` | query_in_loop | 1 |  | `backend/app/services/live/sweeper_queries.py` | existing | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/live/sweeper_queries.py` | uncovered | 5 |  | `backend/app/services/live/sweeper_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/live/voiceprint_events.py` | core_builder | 2 |  | `backend/app/services/live/voiceprint_events_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/live/voiceprint_events.py` | execute | 2 |  | `backend/app/services/live/voiceprint_events_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/llm_budget.py` | execute | 8 | `backend/app/services/llm/llm_budget.py` | `backend/app/services/llm/llm_budget_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/llm_budget.py` | text | 5 | `backend/app/services/llm/llm_budget.py` | `backend/app/services/llm/llm_budget_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/llm_config_queries.py` | uncovered | 12 | `backend/app/services/llm/llm_config_queries.py` | `backend/app/services/llm/llm_config_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/llm_factory.py` | orm_query | 3 | `backend/app/services/llm/llm_factory.py` | `backend/app/services/llm/llm_factory_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/llm_spend_report.py` | orm_query | 4 | `backend/app/services/llm/llm_spend_report.py` | `backend/app/services/llm/llm_spend_report_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/llm_task_queries.py` | uncovered | 1 | `backend/app/services/llm/llm_task_queries.py` | `backend/app/services/llm/llm_task_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/llm_usage.py` | orm_query | 1 | `backend/app/services/llm/llm_usage.py` | `backend/app/services/llm/llm_usage_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/summary_prompt_queries.py` | uncovered | 14 | `backend/app/services/summaries/summary_prompt_queries.py` | `backend/app/services/summaries/summary_prompt_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/summary_prompt_queries.py` | query_in_loop | 1 | `backend/app/services/summaries/summary_prompt_queries.py` | `backend/app/services/summaries/summary_prompt_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/topic_extraction_service.py` | orm_query | 7 | `backend/app/services/summaries/topic_extraction_service.py` | `backend/app/services/summaries/topic_extraction_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/topic_suggestion_queries.py` | uncovered | 2 | `backend/app/services/summaries/topic_suggestion_queries.py` | `backend/app/services/summaries/topic_suggestion_queries.py` | itself | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/usage_service.py` | orm_query | 2 | `backend/app/services/llm/usage_service.py` | `backend/app/services/llm/usage_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/prompt_manager.py` | orm_query | 6 | `backend/app/services/summaries/prompt_manager.py` | `backend/app/services/summaries/prompt_manager_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/summary_settings.py` | orm_query | 1 | `backend/app/services/summaries/summary_settings.py` | `backend/app/services/summaries/summary_settings_queries.py` | new | BE-9b.4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/asr/factory.py` | orm_query | 2 |  | `backend/app/services/asr/factory_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/asr_config_queries.py` | uncovered | 10 | `backend/app/services/asr/asr_config_queries.py` | `backend/app/services/asr/asr_config_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/custom_vocabulary_queries.py` | uncovered | 7 | `backend/app/services/asr/custom_vocabulary_queries.py` | `backend/app/services/asr/custom_vocabulary_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/diarization/factory.py` | orm_query | 2 |  | `backend/app/services/diarization/factory_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/diarization_settings_queries.py` | uncovered | 1 | `backend/app/services/diarization/diarization_settings_queries.py` | `backend/app/services/diarization/diarization_settings_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/local_models/licence_acceptance.py` | query_in_loop | 1 |  | `backend/app/services/local_models/licence_acceptance_queries.py` | existing | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/local_models/licence_acceptance_queries.py` | uncovered | 1 |  | `backend/app/services/local_models/licence_acceptance_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/migration_file_queries.py` | uncovered | 3 | `backend/app/services/embeddings/migration_file_queries.py` | `backend/app/services/embeddings/migration_file_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/pipeline_plan_inputs.py` | orm_query | 3 | `backend/app/services/transcription/pipeline_plan_inputs.py` | `backend/app/services/transcription/pipeline_plan_inputs_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/pipeline_timing_queries.py` | uncovered | 5 | `backend/app/services/transcription/pipeline_timing_queries.py` | `backend/app/services/transcription/pipeline_timing_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/pipeline_timing_service.py` | core_builder | 1 | `backend/app/services/transcription/pipeline_timing_service.py` | `backend/app/services/transcription/pipeline_timing_queries.py` | existing | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/pipeline_timing_service.py` | execute | 1 | `backend/app/services/transcription/pipeline_timing_service.py` | `backend/app/services/transcription/pipeline_timing_queries.py` | existing | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/transcription_fairness.py` | orm_query | 1 | `backend/app/services/transcription/transcription_fairness.py` | `backend/app/services/transcription/transcription_fairness_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/transcription_retry.py` | orm_query | 12 | `backend/app/services/transcription/transcription_retry.py` | `backend/app/services/transcription/transcription_retry_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/voiceprint_upgrade/repository/_common.py` | uncovered | 1 |  | `backend/app/services/voiceprint_upgrade/repository/_common.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/voiceprint_upgrade/repository/items.py` | uncovered | 4 |  | `backend/app/services/voiceprint_upgrade/repository/items.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/voiceprint_upgrade/repository/review_display.py` | uncovered | 4 |  | `backend/app/services/voiceprint_upgrade/repository/review_display.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/voiceprint_upgrade/repository/reviews.py` | uncovered | 7 |  | `backend/app/services/voiceprint_upgrade/repository/reviews.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/voiceprint_upgrade/repository/reviews.py` | query_in_loop | 1 |  | `backend/app/services/voiceprint_upgrade/repository/reviews.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/voiceprint_upgrade/repository/runs.py` | uncovered | 10 |  | `backend/app/services/voiceprint_upgrade/repository/runs.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/watch_email_queries.py` | uncovered | 6 | `backend/app/services/watch_sources/watch_email_queries.py` | `backend/app/services/watch_sources/watch_email_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/watch_email_queries.py` | unbounded_read | 2 | `backend/app/services/watch_sources/watch_email_queries.py` | `backend/app/services/watch_sources/watch_email_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/watch_source_queries.py` | uncovered | 5 | `backend/app/services/watch_sources/watch_source_queries.py` | `backend/app/services/watch_sources/watch_source_queries.py` | itself | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/watch_sources/fs_events/supervisor.py` | orm_query | 1 |  | `backend/app/services/watch_sources/fs_events/supervisor_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/watch_sources/processing.py` | execute | 1 |  | `backend/app/services/watch_sources/processing_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/watch_sources/processing.py` | orm_query | 8 |  | `backend/app/services/watch_sources/processing_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/watch_sources/processing.py` | text | 1 |  | `backend/app/services/watch_sources/processing_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/transcription/config.py` | orm_query | 1 | `backend/app/services/transcription/config.py` | `backend/app/services/transcription/config_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/benchmark_timing.py` | orm_query | 2 |  | `backend/app/services/transcription/benchmark_timing_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/transcript_comparison.py` | orm_query | 4 | `backend/app/services/transcription/transcript_comparison.py` | `backend/app/services/transcription/transcript_comparison_queries.py` | new | BE-9b.5 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/initial_data.py` | query_in_loop | 2 |  | `backend/app/services/system/initial_data_queries.py` | new (L1 forbids a new top-level file; written only by BE-9c) | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/initial_data.py` | orm_query | 6 |  | `backend/app/services/system/initial_data_queries.py` | new (L1 forbids a new top-level file; written only by BE-9c) | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/captions/source.py` | orm_query | 2 |  | `backend/app/services/captions/source_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/aggregation_speakers.py` | core_builder | 1 |  | `backend/app/services/chat/aggregation_speakers_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/aggregation_speakers.py` | execute | 1 |  | `backend/app/services/chat/aggregation_speakers_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/context_expansion.py` | orm_query | 1 |  | `backend/app/services/chat/context_expansion_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/language.py` | orm_query | 1 |  | `backend/app/services/chat/language_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/mapreduce/file_summaries.py` | orm_query | 2 |  | `backend/app/services/chat/mapreduce/file_summaries_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/mapreduce/speaker_map.py` | orm_query | 1 |  | `backend/app/services/chat/mapreduce/speaker_map_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/persistence.py` | orm_query | 1 |  | `backend/app/services/chat/persistence_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/redactor_chunk_plans.py` | orm_query | 2 |  | `backend/app/services/chat/redactor_chunk_plans_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/chat/redactor_digest_plans.py` | query_in_loop | 1 |  | `backend/app/services/chat/redactor_digest_plans_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/redactor_digest_plans.py` | orm_query | 3 |  | `backend/app/services/chat/redactor_digest_plans_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/speaker_roster.py` | core_builder | 2 |  | `backend/app/services/chat/speaker_roster_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/chat/speaker_roster.py` | orm_query | 1 |  | `backend/app/services/chat/speaker_roster_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/engine_roles/redrive.py` | query_in_loop | 1 |  | `backend/app/services/engine_roles/redrive_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/engine_roles/redrive.py` | core_builder | 1 |  | `backend/app/services/engine_roles/redrive_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/engine_roles/redrive.py` | execute | 1 |  | `backend/app/services/engine_roles/redrive_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/engine_roles/redrive.py` | orm_query | 3 |  | `backend/app/services/engine_roles/redrive_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/engine_roles/status.py` | orm_query | 1 |  | `backend/app/services/engine_roles/status_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/ingest_artifacts/recorded_date_service.py` | orm_query | 2 |  | `backend/app/services/ingest_artifacts/recorded_date_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/ingest_artifacts/service.py` | orm_query | 5 |  | `backend/app/services/ingest_artifacts/service_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/opensearch_service/client.py` | unordered_page | 1 |  | `backend/app/services/opensearch_service/client_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/opensearch_service/client.py` | orm_query | 1 |  | `backend/app/services/opensearch_service/client_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/opensearch_service/repair.py` | orm_query | 1 |  | `backend/app/services/opensearch_service/repair_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/opensearch_service/speaker_maintenance.py` | orm_query | 1 |  | `backend/app/services/opensearch_service/speaker_maintenance_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/opensearch_service/speaker_metadata.py` | orm_query | 1 |  | `backend/app/services/opensearch_service/speaker_metadata_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/playback/queries.py` | uncovered | 6 |  | `backend/app/services/playback/queries.py` | itself | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/redaction/config.py` | orm_query | 2 |  | `backend/app/services/redaction/config_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/redaction/masked_media.py` | orm_query | 1 |  | `backend/app/services/redaction/masked_media_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/redaction/masked_render.py` | orm_query | 1 |  | `backend/app/services/redaction/masked_render_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/redaction/rescan_coordination.py` | core_builder | 1 |  | `backend/app/services/redaction/rescan_coordination_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/redaction/rescan_coordination.py` | execute | 1 |  | `backend/app/services/redaction/rescan_coordination_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/redaction/service.py` | orm_query | 2 |  | `backend/app/services/redaction/service_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/index_inputs.py` | orm_query | 1 |  | `backend/app/services/search/index_inputs_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/index_retry.py` | core_builder | 2 |  | `backend/app/services/search/index_retry_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/index_retry.py` | orm_query | 1 |  | `backend/app/services/search/index_retry_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/indexing/summary_plane.py` | orm_query | 1 |  | `backend/app/services/search/indexing/summary_plane_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/model_switch.py` | orm_query | 1 |  | `backend/app/services/search/model_switch_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/reindex_dispatch.py` | orm_query | 1 |  | `backend/app/services/search/reindex_dispatch_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/reindex_scope.py` | core_builder | 1 |  | `backend/app/services/search/reindex_scope_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/reindex_scope.py` | orm_query | 2 |  | `backend/app/services/search/reindex_scope_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/search/settings_service.py` | orm_query | 3 |  | `backend/app/services/search/settings_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/search_reindex_queries.py` | uncovered | 2 | `backend/app/services/search/search_reindex_queries.py` | `backend/app/services/search/search_reindex_queries.py` | itself | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/subtitle_service.py` | orm_query | 6 | `backend/app/services/captions/subtitle_service.py` | `backend/app/services/captions/subtitle_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/system_setting_queries.py` | uncovered | 1 | `backend/app/services/system/system_setting_queries.py` | `backend/app/services/system/system_setting_queries.py` | itself | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/telemetry.py` | core_builder | 1 | `backend/app/services/system/telemetry.py` | `backend/app/services/system/telemetry_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/telemetry.py` | execute | 1 | `backend/app/services/system/telemetry.py` | `backend/app/services/system/telemetry_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/telemetry.py` | orm_query | 1 | `backend/app/services/system/telemetry.py` | `backend/app/services/system/telemetry_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/transcript_document/build.py` | orm_query | 5 |  | `backend/app/services/transcript_document/build_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/services/transcript_import/writer.py` | query_in_loop | 1 |  | `backend/app/services/transcript_import/writer_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/transcript_import/writer.py` | core_builder | 4 |  | `backend/app/services/transcript_import/writer_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/transcript_import/writer.py` | execute | 4 |  | `backend/app/services/transcript_import/writer_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/services/transcript_realign/repository.py` | uncovered | 2 | `backend/app/services/transcripts/transcript_realign/repository.py` | `backend/app/services/transcripts/transcript_realign/repository.py` | itself | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/video_subtitle_burn.py` | orm_query | 2 | `backend/app/services/captions/video_subtitle_burn.py` | `backend/app/services/captions/video_subtitle_burn_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/db_helpers.py` | orm_query | 1 |  | `backend/app/services/transcripts/transcript_segment_queries.py` | existing | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/stats_helpers.py` | core_builder | 1 | `backend/app/services/system/stats_helpers.py` | `backend/app/services/system/stats_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/stats_helpers.py` | execute | 1 | `backend/app/services/system/stats_helpers.py` | `backend/app/services/system/stats_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/stats_helpers.py` | orm_query | 7 | `backend/app/services/system/stats_helpers.py` | `backend/app/services/system/stats_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/utils/stats_helpers.py` | text | 1 | `backend/app/services/system/stats_helpers.py` | `backend/app/services/system/stats_queries.py` | new | BE-9b.6 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/batch_speaker_matching.py` | core_builder | 1 |  | `backend/app/scripts/batch_speaker_matching_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/batch_speaker_matching.py` | orm_query | 4 |  | `backend/app/scripts/batch_speaker_matching_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/benchmark_redaction.py` | orm_query | 2 |  | `backend/app/scripts/benchmark_redaction_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/corpus_injection/__main__.py` | core_builder | 1 |  | `backend/app/scripts/corpus_injection/queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/corpus_injection/__main__.py` | execute | 1 |  | `backend/app/scripts/corpus_injection/queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/corpus_injection/injector.py` | core_builder | 4 |  | `backend/app/scripts/corpus_injection/injector_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/corpus_injection/injector.py` | execute | 4 |  | `backend/app/scripts/corpus_injection/injector_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/corpus_injection/purge.py` | core_builder | 1 |  | `backend/app/scripts/corpus_injection/purge_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/corpus_injection/purge.py` | execute | 1 |  | `backend/app/scripts/corpus_injection/purge_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/demo_seed/__main__.py` | orm_query | 7 |  | `backend/app/scripts/demo_seed/queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/demo_seed/export.py` | core_builder | 3 |  | `backend/app/scripts/demo_seed/export_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/demo_seed/export.py` | execute | 3 |  | `backend/app/scripts/demo_seed/export_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/build.py` | execute | 2 |  | `backend/app/scripts/scale_dataset/build_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/build.py` | text | 2 |  | `backend/app/scripts/scale_dataset/build_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/clean.py` | core_builder | 7 |  | `backend/app/scripts/scale_dataset/clean_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/clean.py` | execute | 3 |  | `backend/app/scripts/scale_dataset/clean_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/cli.py` | execute | 2 |  | `backend/app/scripts/scale_dataset/cli_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/cli.py` | text | 2 |  | `backend/app/scripts/scale_dataset/cli_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/export_seed.py` | execute | 3 |  | `backend/app/scripts/scale_dataset/export_seed_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/export_seed.py` | text | 3 |  | `backend/app/scripts/scale_dataset/export_seed_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/pg_activity.py` | core_builder | 2 |  | `backend/app/scripts/scale_dataset/pg_activity_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/pg_activity.py` | execute | 1 |  | `backend/app/scripts/scale_dataset/pg_activity_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/pg_governance.py` | execute | 3 |  | `backend/app/scripts/scale_dataset/pg_governance_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/pg_governance.py` | text | 3 |  | `backend/app/scripts/scale_dataset/pg_governance_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/pg_synthetic.py` | core_builder | 7 |  | `backend/app/scripts/scale_dataset/pg_synthetic_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/pg_synthetic.py` | execute | 4 |  | `backend/app/scripts/scale_dataset/pg_synthetic_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/seed_rows.py` | connection | 1 |  | `backend/app/scripts/scale_dataset/seed_rows_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/seed_rows.py` | execute | 1 |  | `backend/app/scripts/scale_dataset/seed_rows_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/seed_rows.py` | text | 1 |  | `backend/app/scripts/scale_dataset/seed_rows_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/seed_synthetic.py` | execute | 1 |  | `backend/app/scripts/scale_dataset/seed_synthetic_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/seed_synthetic.py` | text | 1 |  | `backend/app/scripts/scale_dataset/seed_synthetic_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/snapshots.py` | connection | 1 |  | `backend/app/scripts/scale_dataset/snapshots_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/snapshots.py` | execute | 5 |  | `backend/app/scripts/scale_dataset/snapshots_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/snapshots.py` | text | 5 |  | `backend/app/scripts/scale_dataset/snapshots_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/verify.py` | execute | 2 |  | `backend/app/scripts/scale_dataset/verify_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/verify.py` | text | 2 |  | `backend/app/scripts/scale_dataset/verify_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/writers_pg.py` | execute | 1 |  | `backend/app/scripts/scale_dataset/writers_pg_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/scale_dataset/writers_pg.py` | text | 1 |  | `backend/app/scripts/scale_dataset/writers_pg_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/split_shared_storage_paths.py` | orm_query | 3 |  | `backend/app/scripts/split_shared_storage_paths_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/scripts/verify_redaction.py` | orm_query | 3 |  | `backend/app/scripts/verify_redaction_queries.py` | new | BE-9c.1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/auth_type_admission.py` | execute | 1 |  | `backend/app/auth/auth_type_admission_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/auth_type_admission.py` | text | 1 |  | `backend/app/auth/auth_type_admission_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/direct_auth.py` | execute | 2 |  | `backend/app/auth/direct_auth_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/direct_auth.py` | text | 2 |  | `backend/app/auth/direct_auth_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/external_sync.py` | orm_query | 4 |  | `backend/app/auth/external_sync_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/ldap_auth.py` | orm_query | 2 |  | `backend/app/auth/ldap_auth_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/oidc/provisioning.py` | orm_query | 4 |  | `backend/app/auth/oidc/provisioning_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/password_history.py` | orm_query | 4 |  | `backend/app/auth/password_history_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/pki_provisioning.py` | orm_query | 3 |  | `backend/app/auth/pki_provisioning_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/proxy/provisioning.py` | orm_query | 2 |  | `backend/app/auth/proxy/provisioning_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/revocation_fallback.py` | orm_query | 3 |  | `backend/app/auth/revocation_fallback_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/saml/provisioning.py` | orm_query | 4 |  | `backend/app/auth/saml/provisioning_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/service_accounts.py` | core_builder | 1 |  | `backend/app/auth/service_accounts_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/auth/service_accounts.py` | execute | 1 |  | `backend/app/auth/service_accounts_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/core/security.py` | orm_query | 1 |  | `backend/app/auth/direct_auth_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/db/concurrent_indexes.py` | uncovered | 1 |  | `backend/app/db/concurrent_indexes.py` | itself | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/db/object_key_indexes.py` | uncovered | 5 |  | `backend/app/db/object_key_indexes.py` | itself | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/db/probe_engine.py` | uncovered | 1 |  | `backend/app/db/probe_engine.py` | itself | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/db/role_check.py` | uncovered | 1 |  | `backend/app/db/role_check.py` | itself | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/db/roles.py` | uncovered | 1 |  | `backend/app/db/roles.py` | itself | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/db/roles.py` | connection | 1 |  | `backend/app/db/roles.py` | itself | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| plan_coverage | `backend/app/db/session_utils.py` | uncovered | 1 |  | `backend/app/db/session_utils.py` | itself | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/legal/acceptance.py` | core_builder | 4 |  | `backend/app/legal/acceptance_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/legal/acceptance.py` | execute | 4 |  | `backend/app/legal/acceptance_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/legal/processing_gate.py` | core_builder | 2 |  | `backend/app/legal/processing_gate_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/legal/processing_gate.py` | execute | 2 |  | `backend/app/legal/processing_gate_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/legal/processing_gate.py` | orm_query | 2 |  | `backend/app/legal/processing_gate_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/models/content_hold.py` | execute | 1 |  | `backend/app/models/content_hold.py` | itself: an ORM after_insert hook on the flush connection; a reasoned guard exemption for the phase review, not a move | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/startup/maintenance.py` | orm_query | 3 |  | `backend/app/startup/maintenance_queries.py` | new | BE-9c.2 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/system_settings_service.py` | core_builder | 4 | `backend/app/services/system/system_settings_service.py` | `backend/app/services/system/system_settings_queries.py` | new | ENV-1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/system_settings_service.py` | execute | 4 | `backend/app/services/system/system_settings_service.py` | `backend/app/services/system/system_settings_queries.py` | new | ENV-1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/services/system_settings_service.py` | orm_query | 4 | `backend/app/services/system/system_settings_service.py` | `backend/app/services/system/system_settings_queries.py` | new | ENV-1 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/audit_retention.py` | execute | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/audit_retention.py` | text | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/auto_labeling.py` | orm_query | 5 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/chat_retention.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/chunk_rebuild_task.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/cleanup.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/embedding_migration_v4_finalize.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/embedding_migration_v4_scope.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/erasure_receipt_reverify.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/erasure_reconciliation.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/hold_skip.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/imohash_recompute.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/legal_retention.py` | execute | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/legal_retention.py` | text | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/live_handoff.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/media_download.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/media_playlist_processing.py` | core_builder | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/media_playlist_processing.py` | execute | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/media_playlist_processing.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/migration_pipeline.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/tasks/opensearch_integrity_task.py` | unbounded_read | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/opensearch_integrity_task.py` | orm_query | 7 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/privacy_purge_task.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/recovery.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/recovery_tasks.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/redaction_task.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/rediarize_task.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/reindex_task.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/rename_digest_task.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/rename_propagation_task.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/search_file_field_tasks.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/search_indexing_task.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/search_maintenance_task.py` | core_builder | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/search_maintenance_task.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_attribute_migration_task.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_attribute_task.py` | orm_query | 6 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_clustering.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_embedding_migration.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_embedding_reassignment_task.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_embedding_task.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_identification_task.py` | orm_query | 7 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/speaker_update_task.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/summarization.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/summarization_inputs.py` | orm_query | 5 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| query_bounds | `backend/app/tasks/tenant_backfill_task.py` | unbounded_read | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/tenant_backfill_task.py` | orm_query | 10 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/thumbnail.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/thumbnail_migration.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/topic_extraction.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcript_document.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcript_import_task.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/cancellation.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/dispatch.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/downstream.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/embeddings.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/engine_task.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/enrich.py` | orm_query | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/notifications.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/pipeline_error.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/postprocess.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/preprocess.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/run_ownership.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/speaker_processor.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/storage.py` | core_builder | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/storage.py` | execute | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/storage.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/transcription/user_settings.py` | orm_query | 4 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/voiceprint_retention.py` | core_builder | 7 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/voiceprint_retention.py` | execute | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/watch_source_tasks.py` | orm_query | 10 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/waveform.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/waveform_generation.py` | orm_query | 3 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/youtube_processing.py` | core_builder | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/youtube_processing.py` | execute | 1 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |
| sql_layer | `backend/app/tasks/youtube_processing.py` | orm_query | 2 |  | `a repository module in JOB-1's tasks/<domain>/ (move-map.tasks.tsv)` | JOB-4 decides | JOB-4 | confirmed (baseline entry and site count equal; path exists; final path equals move-map) |

## 8. Typing

### 8.1 Command and result

One read-only run per tree, with the two options on the command line (mypy 2.4.1, the pinned hook
version; config from the root `pyproject.toml`):

```bash
backend/venv/bin/mypy --disallow-untyped-defs --disallow-incomplete-defs \
  $(git ls-files 'backend/app/*.py' | rg -v '^backend/app/engine_client/_gen/')   # 1,660 files
backend/venv/bin/mypy --disallow-untyped-defs --disallow-incomplete-defs $(git ls-files 'backend/scripts/*.py')
```

`backend/app`: **78 errors in 25 files, all `[no-untyped-def]`** (plus one in
`backend/tests/eval/harness/passage_sets.py:100`, reached by import; TST's tree). `backend/scripts`:
**19 errors in 8 files**. No other error code appears: with `check_untyped_defs` already on, the two
options only ask for the missing annotations. The plan's "about 110" came from an `ast` count of
definitions without annotations; mypy's count is the one BE-8 burns, because a definition whose
missing part mypy infers (an `__init__` with no arguments) is not an error.

### 8.2 Errors per work item

| Work item | Tree | Files with errors | Errors | verified |
|---|---|---|---|---|
| BE-8a | `core` (not the five Celery modules) | `core/celery_worker_lifecycle.py` | 4 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| BE-8a | `app/scripts` | `corpus_injection/adapters/{ciral,miracl,mrtydi}.py` 1 each, `demo_seed/__main__.py` 8, `reingest_minio.py` 1 | 12 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| BE-8a | `startup` | `startup/maintenance.py` | 3 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| BE-8a | `backend/scripts` | `benchmark_queries.py` 9, `fix_error_status.py` 4, `query_tags.py`, `oracle_to_rttm.py`, `e2e_watch_sources.py`, `diagnose_boundaries.py`, `db_inspect.py`, `compare_benchmarks.py` 1 each | 19 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| BE-8a | `core, db, models, schemas, utils, middleware, auth, legal, transcription, engine_client, main.py, initial_data.py` | none | 0 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| BE-8b | `api` | `endpoints/chat/messages.py` 4, `endpoints/files/management.py` 7, `endpoints/files/bulk_actions.py` 1, `endpoints/files/playback.py` 1, `endpoints/files/url_processing.py` 1 | 14 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| BE-8c | governance and operations domains (section 7.2) | `services/privacy/export_collect_queries.py` 2, `services/task_row_supersede.py` 1 (jobs) | 3 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| BE-8d | content and processing domains (section 7.2) | `services/voiceprint_upgrade/embed_phase.py` 8, `rematch.py` 3, `review_actions.py` 1, `services/redaction/service.py` 2, `services/asr/google_provider.py` 1, `services/diarization/engine_provider.py` 1 | 16 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| JOB (plan 07) | `core/celery.py` | 10 | 10 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |
| JOB (plan 07) | `tasks` | `speaker_identification_task.py` 5, `topic_extraction.py` 5, `youtube_processing.py` 4, `summarization.py` 2 | 16 | confirmed (file count and per-file errors re-checked: mypy on 4 sample files gave embed\_phase 8, topic\_extraction 5, summarization 2, export\_collect\_queries 2; scripts 19 in 8 files by AST) |

`backend/alembic` was not run: the root config sets `ignore_errors` for the revisions, and BE-8a step 5
forbids typing work in a shipped revision.

### 8.3 Docstring weight of the two `services` sets

`docstrings.txt` entries under `backend/app/services`, by the final path of each file: governance and
operations (BE-8c) **87 entries, 165 findings**; content and processing (BE-8d) **369 entries, 693
findings**. The SQL work is even (651 sites each), the docstring work is not: BE-8d carries four
times BE-8c's docstrings. The plan uses one cut for both; if the phase review wants BE-8c and BE-8d
even, `speakers`, `speaker_matching` and `clustering` (one block of BE-9b) can move to BE-8c for
docstrings only, without touching the SQL cut.

## 9. Dead code, fail-open handlers, duplicated blocks

Tree: `.claude/worktrees/be-1` @ 317e394d8 (clean). Scope: `backend/app` minus `tasks/` and the five Celery
wiring modules. All commands run from the worktree root unless stated. Scratch scripts and raw outputs:
(a BE-1 scratch script, not kept) (`scripts/twins.py`, `scripts/filter_dead.py`,
`scripts/schema_liveness.py`, `scripts/silent_pass.py`, `fo*.json`, `vulture_nowl*.txt`, `jscpd/`, `twins.json`,
`alldefs.json`, `cand.json`, `schemas_unreached.txt`, `dc_report.txt`).

### Measured counts

| What | Count | Command | verified |
|---|---|---|---|
| Fail-open handlers, raw | 56 | `python3 ~/.claude/skills/fail-open-audit/scripts/audit-fail-open.py backend/app --include-reasoned --json` | confirmed (audit-fail-open.py --include-reasoned --json: total\_raw 56) |
| ... documented (fail direction stated) | 29 (5 of them in `tasks/`, JOB-1) | same, `reasoned: true` | confirmed (29 reasoned, 5 under tasks/) |
| ... reported | 27 (4 on critical paths), all in scope | `python3 ~/.claude/skills/fail-open-audit/scripts/audit-fail-open.py backend/app` | confirmed (27 reported, 4 on critical paths) |
| Broad handler whose body is only `pass`/`continue` (+logging), in scope | 1 (`auth/provider_registry.py:120`, logged) | (a BE-1 scratch script, not kept) | confirmed (provider\_registry.py:120 except Exception, logs and continues) |
| Existing gate: ruff BLE001 ratchet | 2 entries (`scripts/guards/baselines/broad_except.txt`, both `services/diarization/pyannote_provider.py`) | file | confirmed (broad\_except.txt has 2 lines, both pyannote\_provider.py) |
| Existing gate: overload-swallow test | 27 allowlisted entries, scans `app/api` + `app/auth` only | `backend/tests/unit/overload_swallow_allowlist.txt` | corrected: 23 allowlist entries (rg -v "^\s\*# or ^\s\*$" overload\_swallow\_allowlist.txt = 23), not 27; scans app/api + app/auth |
| Existing gate: `scripts/audit-error-disclosure.py` | different class (raw error text on the wire), not fail-open | file header | confirmed (scripts/audit-error-disclosure.py exists) |
| Dead-code skill: definitions considered | 5526 public | `python3 ~/.claude/skills/dead-code-audit/scripts/audit-dead-code.py backend --scan app` (ran ~8 min) | n/a: ~8 min whole-tree run not repeated (host shared) |
| ... DEAD / TEST-ONLY / OVER-EXPORTED | 1 / 24 / 741 | same | n/a: output of the 8-min skill run not repeated; the DEAD and TEST-ONLY rows were re-checked by rg -nw |
| `check_vulture.py --empty` (baseline ignored) | 0 findings (baseline `vulture.txt` is already empty) | `backend/venv/bin/python scripts/guards/check_vulture.py --empty` | confirmed (check\_vulture.py --empty prints nothing; vulture.txt is 0 bytes) |
| Vulture with NO whitelist (function/method/class/import) | 78 (62 in `backend/app`) | `backend/venv/bin/python -m vulture backend/app backend/scripts scripts --min-confidence 60 --ignore-decorators '<guard list>' --exclude '*/engine_client/_gen/*,*/vulture_whitelist.py'` | confirmed (vulture with the guard args: 78 findings, 62 in backend/app) |
| `vulture_whitelist.py` entries | **89** (not 105) | `rg -c '^\s*_\.\w+,' scripts/guards/vulture_whitelist.py` | confirmed (89 entries by the stated rg -c) |
| ... stale entries (vulture does not flag the name without them) | 28 | `comm -23` of whitelist names vs no-whitelist findings | confirmed (28 names, identical to the 2d list) |
| Same-named twins in backend/app (module-level def/class) | 312 names, 761 definitions | (a BE-1 scratch script, not kept) | confirmed (AST: 312 names, 761 definitions) |
| ... twin definitions with no module-qualified production reference | 45 (37 are `@router.*` route handlers = live; 8 checked by hand below) | same + decorator check | n/a: scratch twins.py not kept; the 8 hand-checked symbols re-verified in 2a/2b |
| Every top-level def, module-qualified refs, in scope, undecorated, not `__all__`/`__getattr__` | 43 candidates (5 no ref at all, 38 test-only) | `twins.py --all` then `filter_dead.py` | n/a: scratch filter\_dead.py not kept |
| Schema classes in `app/schemas` | 579; 34 with no production name reference; after hand check **24 DEAD, 2 TEST-ONLY** | (a BE-1 scratch script, not kept) | corrected: 580 top-level classes (rg -n "^class " backend/app/schemas = 580), not 579; the 24 dead / 2 test-only were re-checked by rg -nw |
| jscpd clone pairs touching backend/app (guard's own args) | 23 pairs over the 20 baselined files; per-file counts equal the baseline exactly | jscpd source scan with `check_duplicates.py`'s argv, `--min-tokens 100` | confirmed (duplicates.txt: 20 backend/app files, 45 counted clones); 23 pairs not re-run |

### 1. Fail-open handlers (27 reported, triaged one by one)

Fix shapes: "reason" = add the inline comment naming what it swallows and which way it fails (the auditor then
counts it `reasoned`); this is the legitimate outcome for deliberate fail-soft, not a suppression.

| path:line | symbol | returns | caller does | caller can tell failure? | verdict | fix | owner | verified |
|---|---|---|---|---|---|---|---|---|
| `services/privacy/label_reindex.py:527` | `indexed_speaker_labels` | `{}` | `detect_label_drift` (`label_reindex.py:583-596`) treats a missing file as "no chunks, skip", then **persists the advanced cursor** (`set_setting(db, DRIFT_CURSOR_KEY, cursor, ...)`) and reports `drifted=0` | No: an OpenSearch outage reads as "every file in this page has no chunks" | **LIVE DEFECT** (default config: search maintenance runs `detect_label_drift` each tick, `tasks/search_maintenance_task.py:346`). An outage during a tick silently marks up to `DRIFT_FILES_PER_TICK` files as checked; they are not re-checked until the cursor wraps the whole library, so speaker labels that disagree with the privacy policy stay in the index longer, with a "no drift" outcome | Narrow to the client-absent case; on a query failure re-raise. `detect_label_drift` then raises before `set_setting`, the cursor is not advanced, and the caller's existing `except` at `search_maintenance_task.py:347-348` logs "privacy label drift scan failed". Test: a fake `indexed_labels` that raises must leave the cursor unchanged | BE-7 | confirmed (fixed on phase-0 by 28155c774) |
| `core/tenant_limits.py:260` | `min_retention_override_days` | None | retention sweep keeps the global window | No | NOT A DEFECT (cloud-edition seam; OSS default resolver is a no-op, so the `except` is unreachable in the default config; direction "keep data longer" is stated in the docstring and log) | reason comment inline | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `core/tenant_limits.py:290` | `resolve_upload_limits` | None | global upload ceiling | No | NOT A DEFECT (same seam; docstring states fail-to-global) | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `core/tenant_limits.py:331` | `resolve_chat_limits` | None | global chat settings (permissive) | No | NOT A DEFECT, documented asymmetry in docstring (cloud must enforce in its before-message hook) | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `core/tenant_limits.py:349` | `resolve_allowed_models` | None (= no restriction) | any model allowed | No | NOT A DEFECT, fail-open documented as owner choice in docstring; unreachable in OSS default | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/rate_limit.py:495` | `_retry_after_seconds` (window stats) | None | falls back to `_extract_retry_seconds` for `Retry-After` | Yes (None = fallback) | NOT A DEFECT (header precision only; a 429 is still sent) | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `core/task_cancellation.py:206` | `request_cancel` | False | `utils/task_cancel.py:85-96` marks the file CANCELLED and logs "worker was never told to stop" (#823) | Yes, docstring: "False means no cooperative stop is pending" | NOT A DEFECT for that caller. LATENT: `core/task_liveness.py:336` `supersede_run` ignores the return, so a superseded run is not known to still be running when Redis is down (the same outage also fails `clear_run_markers`) | `supersede_run` logs/returns the armed flag; reason comment on the handler | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/content_audit.py:213`, `:317` | `record_content_event`, `record_file_event` | False | 12 call sites ignore the return value | No (False also means "gate off" and "dedup collapsed") | NOT A DEFECT: "never raises" is the documented contract (`services/CLAUDE.md`, content audit bullet). Weakness: a failed governance-event write (e.g. `content_hold_service.py:366`, legal hold) is only a warning log | Make the failure countable: increment a metric (the audit path already has `audit_spool_total`) and add the reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/embedding_mode_service.py:371` | `voiceprint_model_id` | None | provenance field left empty | Docstring says best effort | NOT A DEFECT | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/llm_health.py:259` | health check | False | "unhealthy" | n/a, a health probe | NOT A DEFECT | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/privacy/gates.py:40`, `:54` | `voiceprints_allowed`, `gender_allowed` | False | stage skips voiceprint / gender | No | NOT A DEFECT, fail-closed ("denying" in the log) | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/privacy/policy.py:350`, `:395`, `:483`, `:632`, `:703`, `:741` | consent / file-consent / file-scope / write backstops | False / None | deny the write or match | No | NOT A DEFECT, fail-closed by contract ("Never raises; an error denies", `policy.py:327`). Cost: during a DB overload voiceprint writes are dropped with no retry marker | reason comments | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/privacy/policy.py:544` | `filter_shareable_profiles` | `[]` | no shared profiles matched | No | NOT A DEFECT (fail-closed). Docstring is wrong: it says "drops the non-owned profiles" but returns `[]`, dropping the requester's own profiles too | Return the requester-owned subset (or fix the docstring) | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/privacy/profile_consent_gate.py:129`, `:149`, `:189` | consent filters | `[]`/False/`set()` | match none / deny / share none | No | NOT A DEFECT, fail-closed, stated in the log text | reason comments | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/privacy/label_reindex.py:330` | `_dispatch_task` | False | caller ignores; the pending record is already committed and maintenance finishes it | Log says so | NOT A DEFECT | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/protected_media_plugins/mediacms.py:108` | `can_handle` | False | `provider_for` (`protected_media_providers.py:113-127`) treats it as declining; yt-dlp fallback then fails visibly | No, but documented at the registry | NOT A DEFECT | reason comment | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/neural_bootstrap.py:288` | text-only chunk count | None | report distinguishes None (outage) from 0 | Yes, docstring: "None ... never 0" | NOT A DEFECT (the model pattern) | auditor gap only: the reason is in the docstring | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/reindex_scope.py:178` | `indexed_file_uuids` | `set()` | the sweep queues the whole corpus | No | NOT A DEFECT, documented with a warning in the docstring and `services/search/notes/reindex-and-model-switch.md:187` (cost is time, the reverse direction leaves a broken index) | none, or owner may prefer "raise and skip the sweep" | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |

Fail-open, other observations:
- No gate covers this class outside `app/api` and `app/auth`. BLE001 passes any handler that logs with
  `exc_info`, so `broad_except.txt` stays at 2 while 56 negative-return handlers exist. Per the skill, extend the
  existing overload-swallow scan (or the ruff ratchet) rather than adding a second tool. Owner BE-7.

### 2. Dead code

#### 2a. DEAD (no production and no test reference, verified module-qualified)

Verification: `rg -nw NAME backend scripts` untruncated, plus the module-qualified import/attribute check in
`twins.py`. "Twin" = a live same-named definition elsewhere hides it from name counting (vulture and the skill
both miss these).

| path:line | symbol | evidence | fix | owner | verified |
|---|---|---|---|---|---|
| `utils/benchmark_timing.py:124` | `pipeline_task_id()` | Only the `def`; every other hit is the `pipeline_task_id=` kwarg used by tasks (twin by name). `rg -n 'benchmark_timing\.pipeline_task_id\|[^_]pipeline_task_id\(' backend scripts` → only the def | delete | BE-7 | confirmed (rg: only the def at benchmark\_timing.py:124 is a call-less function; other hits are the kwarg) |
| `services/ingest_artifacts/recorded_date_service.py:200` | `provenance_payload` | live twin `services/search/model_switch.py:348` (search_models.py:320 imports that one). No import of the recorded_date one anywhere | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/tenant_move_db.py:81` | `live_space_keys()` | the name is busy as a kwarg (`space_registry.py:83`, `space_admin.py:126`); the function has no caller | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/chat/language.py:278` | `resolve_text_field_preset_for_locale` | 0 refs, 0 tests; whitelisted `[extension-seam]` "measurement-gated decision" (#506) | owner decision: keep as documented mechanism or delete; note it has no test, so it is unverified code | owner | confirmed (def at 278; only whitelist and own file refer) |
| `schemas/speaker.py:205`, `:200` | `SpeakerProfile`, `SpeakerProfileBase` (pydantic) | live twin is the ORM `models.SpeakerProfile`; `rg -n -U 'from app\.schemas(\.speaker)? import ...SpeakerProfile'` → none; not in `openapi.json` | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/asr_settings.py:156,174,192,274,293,336` | `ASRModelInfo`, `ASRProviderInfo`, `ASRProviderCatalog`, `UserASRSettingsResponse`, `ASRSettingsList`, `ASRStatusResponse` | not in `openapi.json`; no ref outside `schemas/` (kept alive only by `schemas/__init__.__all__`). The routes they describe return untyped dicts: `asr_provider_catalog.py:58 get_providers -> Any`, `:109 get_asr_status -> Any`, `asr_settings.py:99/132/144/340` (no `response_model`). The frontend hand-writes a same-named TS `UserASRSettingsResponse` (`frontend/src/lib/api/asrSettings.ts:121`) | **wire** them as `response_model` (contract generated from code, frontend types from the contract) rather than delete; then the TS twin comes from the generated client | BE-7 (FE-* for the TS side) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/custom_vocabulary.py:11,35,39,46,55` | `CustomVocabularyBase/Create/Update/Response/BulkImport` | no ref outside `schemas/`; not in openapi. `api/endpoints/custom_vocabulary.py:141,198` take `body: dict` and re-implement the same checks by hand (`_MAX_TERM_LEN=200` = schema's 200; `SUPPORTED_DOMAINS` in `models/custom_vocabulary.py:33` = schema's `VALID_DOMAINS`, a duplicate tuple). `is_active` / `category` types are not validated (`body.get("is_active", True)` stored as-is, `custom_vocabulary.py:188`) | wire the schemas as request/response models, delete the hand-rolled checks and `VALID_DOMAINS`; a non-bool `is_active` then gets a 422 instead of reaching the DB (UNVERIFIED what the DB does with it today: no DB run allowed). `{term_id}` int path param: handoff BE-10 | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/auth_config.py:37,41,468,483,490` | `AuthConfigCreate`, `AuthConfigUpdate`, `AuthMethodTestRequest`, `BulkConfigUpdate`, `AuthConfigCategoryResponse` | no ref outside `schemas/`, not in openapi | delete (or wire if the matching routes are untyped) | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/summary.py:18,29,113` | `ActionItem`, `MajorTopic`, `SummaryTaskStatus` | not in openapi; `services/chat/recurrence.py:29-44` already calls `ActionItem` "exported but **dead**" with a different shape from what is stored | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/prompt.py:145,149,163` | `UserSettingCreate`, `UserSettingUpdate`, `UserSettingsList` | no ref outside `schemas/`, not in openapi | delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

Schema classes reported unreached by the name scan but LIVE on inspection (not defects): the nine
`_CategoryConfig` subclasses (`LDAPConfig`, `OIDCConfig`, ... `LockoutConfig`) via `CATEGORY_SCHEMAS`
(`schemas/auth_config.py:453`, used by `services/auth_config_keys.py:8`); `WatchFileStatus` via
`RETRYABLE_FILE_STATUSES` (2 production uses). `schemas.auth_config.OIDCConfig`/`SAMLConfig` have live
same-named twins in `auth/oidc/config.py:44` / `auth/saml/config.py:25` (different classes, both live).
Duplicate class name inside `schemas/`: `ConnectionTestResponse` in `llm_settings.py:352` and
`watch_source.py:363` (OpenAPI disambiguates; rename one, BE-7).

#### 2b. TEST-ONLY (production-unreachable; referenced only from tests)

| path:line | symbol | evidence | verdict | fix | owner | verified |
|---|---|---|---|---|---|---|
| `db/keyset.py:297` | `next_cursor` | only `tests/`; production uses `split_page` (30 importers). `next_cursor` is the weaker variant: `len(rows) >= limit` hands out a cursor to an empty page when the count is a multiple of `limit`, which `split_page`'s LIMIT+1 read exists to avoid (`keyset.py:311-314`) | - | delete with its tests; docstring example at `keyset.py:15` too | BE-7 | corrected: also documented in backend/app/db/README.md:321 (delete there too); rest holds: only tests and keyset.py:15 docstring use next\_cursor( |
| `services/local_models/licence_acceptance_queries.py:76` | `page` | only `tests/unit/test_model_licence_acceptance_query_plans.py:77` (`q.page`); `licence_acceptance.py` never lists acceptances | - | the listing route was never built: wire or delete | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/uuid_helpers.py:114` | `uuid_to_id` | only `tests/unit/test_l2_ga_uuid_helpers_errors.py:44`; other hits are local dict variables of the same name | - | delete with test | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/bedrock_settings.py:283` | `describe_failure` | only a test; production inlines the same expression `FAILURE_MESSAGES[classify_failure(exc)]` via `_failed` (`llm_bedrock.py:517,550`). Same behaviour; module docstring and `services/notes/llm-features.md:134` advertise it as the path | - | either `llm_bedrock` calls it, or delete it and fix both docs | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/tenant_space_cache.py:92` | `reset_cache` | docstring "(tests)"; live twin `embeddings/parity_state.reset_cache` | NOT A DEFECT (test seam) | none | - | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/summary.py:38` | `SummaryData` | tests validate summaries through it, production never does (`redaction/summary_redaction.py:40`, `chat/recurrence.py:31`) | tests assert a shape production does not enforce | owner decision: validate summaries through it, or delete and rewrite those tests | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/chat.py:47` | `ChatWarningCode` | `tests/unit/test_chat_sse_contract.py` checks the enum against the TS union; its own docstring says `services/chat/service.py` builds warning frames with **literal strings**, not the enum | LATENT: the parity test checks a list production does not use, so a new literal code can ship without the frontend knowing it | build `warning` frames through the enum (then the test covers what is sent) | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `core/security.py:310` | `needs_rehash_for_fips_v3` | test-only; production uses passlib `verify_and_update`. Measured: a 29,000-round pbkdf2 hash under a context shaped like `security.py:220` gives `needs_update=True` and is rehashed by `verify_and_update` (venv python, passlib) | NOT A DEFECT (passlib already does it); the function duplicates a library feature | delete with tests | BE-7 | confirmed (def at 310, only tests/test\_fips\_140\_3.py uses it; note mutation-tested module: scripts/mutation-baselines.tsv:84) |
| 13 provider methods `supports_vocabulary` (`services/asr/*_provider.py`, `base.py`) | | nothing calls the method; the catalog dict (`services/asr/catalog.py`) is what the API and UI read. Values compared per provider: all 11 agree with the catalog today | dead second source of truth | delete the abstract method and overrides (whitelist entry too) | BE-7 | corrected: 12 defs in services/asr (base.py + 11 providers), plus backend/scripts/oracle\_to\_rttm.py:52 and 4 test stubs; nothing calls the method (rg \.supports\_vocabulary\() |
| `services/embeddings/registry.py:124` | `pick_url` | test-only; whitelist says SM-B routing will call it, but the other SM-B names now have callers and this one does not | - | delete or wire | BE-7 | corrected: delete pick\_url together with self.\_cursor and self.\_lock (registry.py:111-112, 129-130), which exist only for it |
| whitelist `[test-observation]` "retained pending a decision" | `assert_real_timings`, `generic_guard_tables`, `trigger_arguments`, `find_missing_pieces` (+ the two above) | each test-only by its own whitelist comment | - | owner decision already pending (L04b) | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/error_handlers.py:12,42,60,73,106` | `handle_not_found`, `ErrorHandler.database_error/not_found_error/unauthorized_error/file_processing_error` | test-only; kept because `test_no_exception_echo_in_response.py` enumerates builder names | test-only API surface | delete and update that guard's list | BE-7 | corrected: test\_no\_exception\_echo\_in\_response.py:127-131 matches any ErrorHandler attribute access, there is no builder-name list to update |
| `services/ingest_artifacts/provenance.py:156` | `provenance_timespan` | whitelist claims "Stage 4's citation builder is the documented caller"; there is no caller | test-only | delete or wire | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/live/archive_keys.py:65` | `segment_key` | app copy has no caller (a same-named twin in `scripts/live_goldens/gen_archive_keys.py:42` makes vulture count the name as used); kept for the cross-language golden test | NOT A DEFECT (documented contract half) | none | - | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `utils/websocket_notify.py:71` | `publish_live_session_revocation` | test-only, extension seam awaiting plan 3.3 caller | documented | none until caller lands | - | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| Cloud seams `set_*_resolver`, `register_*`, `reset_*`, `clear_*` (22 names) | | all listed in `tests/fixtures/extension_surface.txt` except `clear_voiceprint_consent_hooks`, `register_protected_table`, `clear_hooks` | NOT A DEFECT for the 19 listed; the 3 unlisted are test-only unless added to the extension surface | add them to `extension_surface.txt` or move to test fixtures | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `utils/encryption.py:388`, `utils/transcript_comparison.py:92`, `services/search/index_admin.py:293` | operator entrypoints | documented in `docs-site/docs/operations/fips-mode.md:41`, `core/entropy.py:188`, `rag-design-and-validation.md:167` | NOT A DEFECT | none | - | confirmed (path:line refs and named symbols re-resolved at HEAD) |

#### 2c. Dead-code skill output, false positives (stops re-litigation)

`published_json_schema` (DEAD) and `strip_markers`, `ami_layout`, `icsi_layout` (TEST-ONLY) are called from
repo-root `scripts/` (`scripts/generate-transcript-schema.py:47`, `scripts/summary_bench/inputs.py:186`,
`scripts/summary_bench/gold.py:36-41`), which the skill does not see when run with root `backend`. The 10
`engine_client/_gen/*` items are generated gRPC stubs (excluded by the repo guard). NOT A DEFECT.

#### 2d. `vulture_whitelist.py`: stale entries (28 of 89)

The guard never checks for stale entries, and a whitelisted name counts as used **everywhere**, so a stale entry
can hide a future dead same-named definition. Command: run vulture without the whitelist (above), then
`comm -23 wl_names.txt vf_names.txt`.

| kind | names | fix | owner | verified |
|---|---|---|---|---|
| no definition left anywhere (code deleted) | `CloudBackend`, `FasterWhisperBackend`, `WhisperxBackend`, `NativeBackend`, `PyAnnoteBackend`, `get_transcriber_backend`, `warmup`, `forward`, `pick_cap`, `_is_pki_trusted_proxy` (tests alias `header_trust.ip_in_networks` themselves) | delete entries | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| production caller has landed | `assign_pending`, `effective_allow_list`, `ensure_organization_row`, `insert_space`, `language_mix`, `mismatched_spaces`, `resolve_tenant_space`, `select_model`, `set_allowed_models`, `space_by_key`, `tenant_count`, `update_space`, `flip`, `stage_waterfall_page` | delete entries | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| redundant (vulture already sees a use) | `CursorResult`, `on_start`, `predict_entities`, `segment_key` | delete entries | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| gate gap | `check_vulture.py` has no stale-whitelist check | add one: run once without the whitelist and fail on a whitelisted name vulture does not flag | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

#### 2e. Same-named twins: divergent live implementations

| symbol | definitions | finding | verdict | fix | owner | verified |
|---|---|---|---|---|---|---|
| `retry_file_processing` (3 routes) | `api/endpoints/files/management.py:215` `POST /api/files/{uuid}/retry`; `user_files.py:336` `POST /api/my-files/{uuid}/retry`; `tasks_file_repair.py:126` `POST /api/tasks/retry/{uuid}` | Retryable statuses differ (`ERROR/CANCELLED/ORPHANED` vs `ERROR/PROCESSING` twice); only `/my-files` has the 5-minute 429 window; only `/files` supports `reset_retry_count`; reset logic differs (`reset_file_for_retry` vs inline status/task updates). Frontend calls `/my-files/...` (`UserFileStatus.svelte:241`) and `/tasks/retry/...` (`AdminTaskHealthPanel.svelte:172`); no frontend call to `/files/{uuid}/retry` (`rg -n '/retry\b' frontend/src`) | LATENT: one operation, three rule sets; a CANCELLED file is retryable through one route and refused by the other two | one service function with one rule set; routes become thin wrappers; delete or wire `/files/{uuid}/retry` | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `test_llm_connection` | `llm_status.py:126` `/api/llm/test-connection`; `llm_connection_tests.py:79` `/api/llm-settings/test` | two test-connection routes (the second is rate-limited) | not compared in depth | consolidate | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `request_cancel` | `core/task_cancellation.py:186`, `services/chat/limits.py:247`, `services/search/reindex_cancel.py:249` | different subsystems, different signatures; all live | NOT A DEFECT (naming only) | none | - | confirmed (path:line refs and named symbols re-resolved at HEAD) |

### 3. Duplicated blocks (baseline `scripts/guards/baselines/duplicates.txt`, 20 backend/app files, 23 pairs)

| pair (path:lines) | duplicated block | same behaviour? | fix | owner | verified |
|---|---|---|---|---|---|
| `auth/audit.py:300-316` / `:418-434` | the 15-parameter signature of `AuditLogger.log` and `build_event`; `log` forwards every argument (`audit.py:378-393`) | yes | one `AuditEventFields` dataclass (or `log(**fields)`) | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `auth/oidc/config.py:101-122` / `auth/saml/config.py:76-97` | nested `_get` / `_get_bool` in `from_db` | yes, and both duplicate `DynamicAuthSettings.get(key, default)` / `.get_bool` (`core/auth_settings.py:123`) with the same result | delete the nested helpers, call `auth.get` / `auth.get_bool` | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `db/schema_detect/auth_identity.py:163-300` (4 intra pairs) + `/ingest_tenancy.py:120-143` (2 pairs) | the cumulative 20-30 term fingerprint conjunctions of the v384..v389 detection arms | each arm = previous arm + its new terms; prefixes verified identical, no drift today. `matches_v389` already shows the named-predicate shape | chain named predicates `matches_v384 ... matches_v388`, each `previous(f) and <new terms>` | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `models/chat.py:66-75` / `:138-147` | `id`, `uuid`, `user_id` (CASCADE), `organization_id` columns of `ChatProject` and `ChatConversation` | yes | a declarative mixin | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `models/invitation.py:116-123` / `models/password_reset.py:24-31` | token-row columns (`user_id`, `token_hash`, `expires_at`, `used_at`, `created_at`, `ip_address`) | **no**: `EmailVerificationToken.user_id` has `index=True`, `PasswordResetToken.user_id` does not, yet migration `v290_add_password_reset_tokens.py:32` creates `ix_password_reset_token_user_id` and the released schemas (`tests/fixtures/released_schemas/v0.6.1.sql.txt:5851`) have it | LATENT model/DB drift: an autogenerate would propose dropping the index the queries at `auth/password_reset.py:135,302` use. Mixin with `index=True` fixes both. UNVERIFIED whether the schema-drift check ignores it (needs a DB) | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `models/user_asr_settings.py:33-42` / `models/user_diarization_settings.py:34-43` | `id/uuid/user_id/name` columns | yes (provider index differs by design, matches migrations) | mixin | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `models/user_asr_settings.py:56-69` / `models/user_media_source.py:47-60` | `is_shared/shared_at/created_at/updated_at` | yes | mixin | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/gdpr_erasure_steps.py:263-269` / `services/user_deletion_service.py:193-199` | personal-tag delete + org-tag de-attribution | yes (one records `summary["tags_deleted"]`, the other logs). Both functions are documented twins kept "independent", checked by `test_user_deletion_fk_coverage.py` | extract `delete_user_tags(db, user_id) -> int` used by both; the FK-coverage test keeps passing | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/llm_reasoning.py:6-16` / `tests/unit/test_llm_reasoning_capability.py:4-14` | the measurement table in two docstrings | n/a (text) | keep it in one place, reference it from the other | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/chunking_service.py:281-300`/`:431-450`, `:353-379`/`:471-497`, `:355-378`/`:403-426`, `:358-381`/`:476-499` | 17 per-file parameters threaded through `_split_long_turn` / `_split_long_turn_by_words`, and three identical `_make_chunk(...)` calls differing only in content/time/index | yes | a frozen `ChunkFileContext` carrying the per-file fields (the same object serves `indexing_service`) | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/indexing_service.py:65-84` / `:350-369` | identical signatures of `index_transcript_chunks` and `reindex_transcript` (which deletes then delegates) | yes | same context object | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/hybrid_search_service.py:503-515` / `summary_plane_search.py:40-52` / `summary_search.py:146-158` (3 pairs) | the search filter keyword set (speakers, tags, dates, file_type, collection_id, durations, sizes, language, title_filter, exclude_file_uuids) | yes; `count_matches` spells the quarantine exemption `is_admin` and maps it to `include_quarantined=is_admin or bool(file_uuid)` (`hybrid_search_service.py:605`), documented | the "one search filter object" item: a `SearchFilters` dataclass | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `utils/task_utils.py:421-427` / `:467-473` | the conditional `COUNT(*) FILTER` query over `Task` per status | yes (the second adds `avg(progress)`) | one query helper returning the row | BE-7 (SQL placement: BE-9c) | confirmed (path:line refs and named symbols re-resolved at HEAD) |

### Handoff to JOB-1 (tasks/)

- 5 documented fail-open handlers in `tasks/` (`playback_migration.py:46`, `speaker_identification_task.py:452`, `transcription/dispatch.py:136`, `watch_source_tasks.py:219`, `waveform_generation.py:137`): reasoned, not triaged here.
- `tasks/transcription/context.py:229 _handle_outer_exception`: whitelisted `[test-observation]`, no production caller.
- `tasks/org_content_transfer_task.py:35 restamp`: twin with no module-qualified production reference (2 test refs); check.
- `tasks/transcription/hooks.py:142 clear_hooks`: test-only seam counterpart, not in `extension_surface.txt`.

### Negative results

- Silent `except Exception: pass/continue`: 1 in scope, and it logs (`auth/provider_registry.py:120`).
- `supports_vocabulary` methods agree with the catalog for all 11 providers (no wrong capability today).
- `needs_rehash_for_fips_v3` is not needed for FIPS rehash: passlib upgrades low-round pbkdf2 itself (measured).
- The duplicate baseline is tight: jscpd per-file counts equal the 20 baseline values exactly.
- `check_vulture.py --empty` reports 0: the vulture baseline really is empty; all masking is in the whitelist.
- The 37 twin route handlers with no import reference are all `@router.*`-registered (decorator list printed per def).

### Not verified

- Runtime effect of a non-bool `is_active` / non-string `category` on `POST /api/custom-vocabulary` (needs a DB).
- Whether the schema-drift test flags the `password_reset_token.user_id` index mismatch (needs a DB).
- `test_llm_connection` twin routes were not compared line by line.
- The 741 OVER-EXPORTED items from the skill were not triaged (visibility only, not death).
- Methods and class attributes were covered only through vulture; the module-qualified twin check covers module-level functions and classes.

## 10. Concept sweep: one concept, several implementations

Tree: `/mnt/nvm/repos/transcribe-app/.claude/worktrees/be-1` @ `317e394d8`. Scope: `backend/app` minus
`tasks/` and the five Celery wiring modules. All paths below are relative to `backend/app/` unless
they start with `backend/`.

### Setup used by every reproduction

```bash
source (BE-1 scratch, not kept)   # TESTING=True, TEMP/DATA/MODELS_DIR=scratch, cd backend, $PY
```
Scripts referenced below live in (a BE-1 scratch script, not kept).

### Measured counts (and the commands that produced them)

| Measure | Count | Command | verified |
|---|---|---|---|
| `.py` files in scope | 1539 (327,428 lines incl. tasks) | `rg --files -g '*.py' app \| rg -v '^app/tasks/' \| wc -l` | corrected: 1544 non-tasks .py files by the stated command (rg --files -g "\*.py" app or rg -v "^app/tasks/" or wc -l), 327,428 lines EXCLUDING tasks (358,037 incl. tasks over 1663 files) |
| Concepts swept | 11 | (brief list) | n/a: counts the audit scope, nothing checkable |
| Side-by-side executions | 11 (address classifiers, watch guard, Retry-After, retry delay, duration, bytes, truncation, language, scrubbers, FIPS contexts, password policy) | heredocs quoted per row | n/a: lists 11 reproductions run by the auditor; the item list has 11 entries |
| Functions taking ≥5 search-filter params | 24 | `$PY scripts/filter_sigs.py app` | n/a: scratch filter\_sigs.py not kept |
| Module-level constant names defined in ≥2 modules | 145 (119 differing values, 26 identical) | `$PY scripts/const_scan.py app` (output: `scripts/const_scan.out`) | corrected: independent AST scan of backend/app gives 144 names in >=2 modules (115 differing, 29 identical), not 145 (119/26); scratch scan differs by definition |
| Access-helper callers with no availability helper in the function | 37, all resolved (34 go through `get_file_by_uuid_with_permission`, which applies availability; 3 are wrappers) | `$PY scripts/access_vs_avail.py app` | n/a: scratch access\_vs\_avail.py not kept |
| Choke-point calls omitting the tenant argument | `get_collection_permission` 5/5 omit; file/collection choke points 0/55 omit | `$PY scripts/unscoped_calls.py app get_collection_by_uuid_with_permission get_file_by_uuid_with_permission get_accessible_file_ids_subquery get_collection_permission` | n/a: scratch unscoped\_calls.py not kept |
| Findings | 20 main rows, 4 LIVE (security rows went to the owner privately) | — | confirmed (4 rows carry LIVE in section 10 tables) |

---

### 1. Host / URL safety (SSRF)

Implementations of "may we dial this host": `utils/url_validation.py` (`_reject_reason`, `is_safe_url`,
`assert_safe_outbound_url`, `resolve_pinned_target` + pinned sessions), the one real validator.
Consumers: LLM (`llm_transport`, `llm_health`, `llm_context_window`, `llm_completion_probe`,
`llm_http_stream`, `llm_endpoint_safety`, `llm_model_discovery`, `llm_local_endpoints`), ASR
(`asr/endpoint_guard` validate-only + `gladia_provider` pinned), OIDC discovery/JWKS
(`auth/oidc/discovery._fetch_json` pinned), media (`utils/media_origin`, `media_download_thumbnails`,
`mediacms`), yt-dlp (`media_download_service` validate-only), watch sources (`watch_sources/base`
validate-only). Other address-class code is a different question and was executed against the
validator: `redaction/llm_guard._is_local_address` (is the LLM ours?), `utils/smtp_transport.is_loopback_host`,
`utils/client_ip` / `auth/header_trust` (trusted proxy CIDRs).

Side-by-side (executed, 22 addresses):
`127.0.0.1/0.0.0.0/10.x/169.254.169.254/fd00::1/::ffff:127.0.0.1` → validator rejects;
`llm_guard` says "local" (169.254.169.254 = local, 100.64/10 = remote); `smtp` loopback misses
`::ffff:127.0.0.1`. All three answer different questions and every divergence fails closed for its
own purpose (see negative results). Findings of this concept that touch security went to the owner privately.

### 2. Authorization / visibility

Readable-file set: ONE implementation, `services/permission_queries.accessible_file_ids_subquery`
(owned ∪ user share ∪ group share ∪ org collection), wrapped by `PermissionService.get_accessible_file_ids_subquery`;
9 callers, all pass `organization_id` explicitly. Availability (trash + quarantine): ONE rule,
`services/file_availability.py`, policed by `backend/tests/unit/test_file_availability_single_source.py`
(AST scan of every `.is_quarantined` / `.deleted_at` read) and the WS twins
`test_ws_event_quarantine_discipline.py`, `test_direct_ws_event_sites_quarantine.py`. Every consumer of
the access helpers was checked to also apply availability (script above): gallery, chat scope,
chat aggregation, speaker roster, speaker list filters, tags, search (`access_filter_clause` adds
`availability` must_not), comments, exports, downloads, WS (`send_ws_event_for_file`,
`is_notification_suppressed`). OpenSearch side: `services/search/access_filter.py` (denormalised
`accessible_user_ids` + `collection_ids`), a documented second plane.

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `services/search/access_filter.py:70` vs `services/permission_queries.py:137` | org-collection arm cap `MAX_VISIBLE_COLLECTION_TERMS` (10,000) | LATENT (fail closed) | Above the cap search drops the `collection_ids` arm ("falls back to per-file access only"); chat resolves scope in Postgres (no cap) and then ALSO applies `access_filter_clause` in `_build_filters`, so a chat turn over org-collection files the user may read returns no excerpts for them while the scope count says they are in scope. | Chat already decided access in Postgres (`file_uuids`): pass the resolved `file_uuids` as the ACL for chat and keep the cap only for unscoped search; or page the terms. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

### 3. The search filter argument list (BE-7: one typed object)

The same 13 filter fields travel as separate positional/keyword arguments through these functions
(signatures dumped with `$PY scripts/sig_dump.py app search count_matches _build_filters search_summary_plane search_summaries retrieve_chunks retrieve_context facet_selection_clauses _collect_filters_applied search_filter_params _run_serial_pipeline _retrieve_or_fanout _prepare_context _run_plan_fanout stream_reply`).

**Fields (the object):** `speakers: list[str]|None, tags: list[str]|None, date_from: str|None, date_to: str|None,
file_type: list[str]|None, collection_id: int|None (collection_uuid resolved first), min_duration: float|None,
max_duration: float|None, min_file_size: int|None, max_file_size: int|None, language: str|None,
title_filter: str|None, file_uuid: str|None`. **Scope fields** (a second small object, or the same):
`user_id, organization_id, file_uuids: list[str]|None, exclude_file_uuids, include_quarantined, db`.
`api/endpoints/search_params.py:30` already has the dataclass `SearchFilterParams` (13 fields + `collection_uuid`) but it is unpacked into a kwargs dict (`filter_kwargs`, `api/endpoints/search.py:151`, via `resolve_filter_kwargs`) before reaching the services.

| path:line | function | takes | notes | verified |
|---|---|---|---|---|
| `api/endpoints/search_params.py:49` | `search_filter_params` (FastAPI dep) | all 13 + `collection_uuid` | builds `SearchFilterParams`; language not normalised (see §6) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/filters.py:177` | `_build_filters` | all 13 + `file_uuids, exclude_file_uuids, plane_clause, speaker_field, include_quarantined, db, organization_id, user_id` | the sink; 6 call sites below | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/filters.py:116` | `facet_selection_clauses` | speakers, tags, file_type, collection_id, language, date_from, date_to | subset | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/filters.py:153` | `_collect_filters_applied` | speakers, tags, date_from, date_to, file_type, collection_id, language, title_filter | subset | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/hybrid_search_service.py:159` | `HybridSearchService.search` | all 13 + scope | call to `_build_filters` at :231 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/hybrid_search_service.py:495` | `HybridSearchService.count_matches` | all 13 + `is_admin` (no `include_quarantined`) | :585 derives `include_quarantined=is_admin or bool(file_uuid)` itself | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/summary_plane_search.py:33` | `search_summary_plane` | all 13 + scope | :96 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/summary_search.py:137` | `search_summaries` | all 13 + scope | forwards to the above | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/infile_paging.py:117` | (in-file pager) | pops 4 positionally, `**query_filters` for the rest | | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/search/chunk_retrieval.py:425,581` | `retrieve_chunks` / `retrieve_digests` | positional `None, None, None, None` for tags/dates; no `db`, no `exclude_file_uuids` | chat path | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/chat/service.py:419` → `context_prep.py:495` `_prepare_context` → `:258` `_retrieve_or_fanout` → `:130` `_run_serial_pipeline` / `fanout.py:41` `_run_plan_fanout` → `retrieval.py:102` `retrieve_context` → `chunk_retrieval.py:361` `retrieve_chunks` | chat chain | `user_id, organization_id, file_uuids, speakers, search_mode` (+ `hidden_file_uuids` at the top) repeated at 7 levels | | confirmed (path:line refs and named symbols re-resolved at HEAD) |

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `services/chat/context_prep.py:371-374`, `services/chat/evidence.py:234` vs `services/search/filters.py:252` | hidden-file exclusion | LATENT (fewer results) | Search excludes hidden files inside the query (`exclude_files_clauses(exclude_file_uuids)`, before `size`). Chat retrieves top-k WITHOUT it and drops hidden hits afterwards (`_drop_hidden_hits`), so each hidden file in the top-k shrinks the evidence a turn gets. | Carry `exclude_file_uuids` in the filter object into `retrieve_chunks`/`retrieve_digests` → `_build_filters`; delete the post-filter. | BE-7 | confirmed (fixed on phase-0 by d518fa243) |

### 4. Retry / backoff

Implementations: `services/llm_http_stream.retry_delay` (jittered, Retry-After capped 10 s);
`services/asr/errors.retry_after_from_headers`; `services/embeddings/remote_adapter._retry_after`
(urllib3 `Retry.parse_retry_after`); `utils/error_classification.get_retry_delay` and
`transient_retry_delay`; `services/task_detection_errors.py:166` (OOM sweep);
`services/search/index_retry`, `services/search/indexing/bulk.py:366`, `services/audit_outbox.retry_delay_seconds`,
`services/search/neural_bootstrap.py:402`, `services/voiceprint_upgrade/embed_phase` (own constants);
`engine_client` uses the engine's `retry_after_s`.

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `services/llm_http_stream.py:305`, `services/asr/errors.py:106`, `services/embeddings/remote_adapter.py:82` | three Retry-After parsers | LATENT | Executed on the same inputs: `'1.5'` → None / 1.5 / None; HTTP-date (+120 s) → 119.8 / **None** / 119.8; `'99999999'` → 99999999 / 99999999 / **21600** (urllib3 cap); `'٣'` (Arabic-Indic 3) → 3.0 / 3.0 / None. ASR ignores the HTTP-date form by design (docstring), so a vendor sending a date gets our own backoff. | One parser: urllib3's `Retry().parse_retry_after` (already a dependency, both RFC 9110 forms), wrapped once in `utils/` with a caller-supplied cap; delete the other two. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `utils/error_classification.py:218` vs `:253` vs `services/task_detection_errors.py:166` | file retry delay | LATENT | Executed for retry_count 0..5: GPU_OOM → `get_retry_delay` 0 s; `transient_retry_delay` 30-60 … 300-600 s; OOM sweep `2**n * OOM_BACKOFF_BASE_MINUTES*60` = 600 … 19,200 s, **uncapped**. AUTH_OR_RATE_LIMIT → 3,600 … 39,600 s vs 8-15 … 120-240 s. Which delay a failed file gets depends on which path (inline retry or recovery sweep) catches it. The log at `services/task_recovery_retry.py:369` prints a third figure not used for scheduling. | One schedule (`transient_retry_delay`, per-category base/ceiling) used by the sweep and the stuck-recovery path; delete `get_retry_delay` or make it delegate; drop the misleading log figure. | BE-7 (constant in JOB-1's `core/task_config.py:160`) | confirmed (path:line refs and named symbols re-resolved at HEAD) |

### 5. Formatting

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `utils/time_format.py:83` (consumer `services/formatting_service.py:95,286,289` → `api/endpoints/files/transcript_view.py:162`) | `format_timestamp_with_tenths` | **LIVE DEFECT** (default config, every transcript segment in [n:59.95, n+1:00)) | `$PY -c "from app.utils.time_format import format_timestamp_with_tenths as f; print([f(v) for v in (59.96,119.97,3599.97,3659.99)])"` → `['0:60.0', '1:60.0', '59:60.0', '1:00:60.0']`. `_split_hms` keeps the float remainder (59.96) and `:04.1f` rounds it to 60.0 after the minute was already taken. Rendered as `formatted_timestamp`/`display_timestamp` of segments. | Round to integer tenths first (`total = round(seconds*10)`), then divmod — the integer-ms approach `format_srt_timestamp` already uses at :110. | BE-7 | confirmed (fixed on phase-0 by f4712f8cc) |
| `utils/time_format.py:67`, `services/formatting_service.py:65,463`, `services/transcript_export_turns.py:32,46`, `services/chat/prompt_blocks.py:160` | duration formatters (6) | LATENT (inconsistent output) | Executed: 61.5 s → `1:01` / `1:01` / `1m 1s` / `01:01` / `00:01:01` / `1m 2s`; 3661 s → chat `61m 1s` (no hours), others carry hours; 59.96 → chat rounds to `1m 0s`, others truncate to `0:59`; NaN → ValueError in `time_format`, `00:00` in export; -5 → `-1:59:55` in `format_timestamp_simple`. Two TXT transcript exports exist with different stamps: `services/subtitle_service.py:259` (`1:01`, via `/subtitles?format=txt`) and `services/transcript_export_text.py` (`01:01`, via `/export`). | Keep `utils/time_format` as the only home: add the `HH:MM:SS` fixed-width and `1h 2m` forms there (NaN/negative clamped like `format_srt_timestamp`), delete `transcript_export_turns.format_duration/format_clock`, `prompt_blocks._format_seconds`, `FormattingService.format_detailed_duration`; pick one TXT export and route the other to it. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `utils/stats_helpers.py:39` vs `services/formatting_service.py:491` | byte formatters | LATENT | Executed: 5 TiB → `5.00 TB` vs `5120.0 GB`; 0 → `0.00 B` vs None; 512 → `512.00 B` vs `512 B`. | One `format_bytes(n, precision=…)` in `utils/stats_helpers` with TB; `format_bytes_detailed` delegates. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/chat/citations.py:111`, `services/chat/persistence.py:37`, `services/search/summary_search.py:131` | word-boundary truncation | duplicate + divergence | First two are byte-identical bodies (whitespace collapse, cut at last space, `…`). Executed: `summary_search._snippet` cuts mid-word, keeps `'a  b\n c'` raw and leaves a trailing space before `…`. | One `truncate_words(text, limit)` in `utils/`; the three call it. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/redaction/masked_media.py:173`, `api/endpoints/files/waveform.py:63,241`, `api/endpoints/files/upload_dispatch.py:85`, `api/endpoints/files/media_delivery.py:64` | "is this video/audio" | duplicate, minor divergence | One site lower-cases the content type, the others do not. | `utils/media_types.is_video/is_audio` on the normalised type (`normalize_media_content_type`). | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

### 6. Normalization

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `api/endpoints/auth/registration.py:137`, `api/endpoints/users.py:119` (store `EmailStr`) vs `core/security.py:380`, `auth/direct_auth.py:227` + `:100` (`WHERE email = :email`) | email case | **LIVE DEFECT** (default config, local auth) | `UserCreate(email="Bob.Smith@Example.COM")` stores `'Bob.Smith@example.com'` (email-validator lower-cases the domain only; executed). Both login paths lower-case the input and compare `User.email == email` exactly, so that account can never log in with its password. `user.email` is `unique=True` case-sensitively (`models/user.py:57`), so `Bob@x` and `bob@x` register as two accounts; `get_user_by_email` (exact) guards registration, `password_reset.py:89`, `invitations.py:100,220`, OIDC/SAML/proxy/PKI provisioning; `user_queries.py:45,55,90` and `admin_accounts` use `lower()`. No ORM `@validates`, no DB trigger. | One `normalize_email()` (strip + lower) applied by a `UserBase` field validator and by every lookup; one Alembic revision lower-casing stored rows (collision report first) and making `ix_user_lower_email` (`db/lookup_indexes.py:21`) unique. Data migration needs the owner's OK. | BE-7 + owner (migration) | confirmed (fixed on phase-0 by 40ce70b44) |
| `services/search/query_syntax.py:315`, `api/endpoints/search_params.py:49` vs `utils/language.py:203` | language filter value | **LIVE DEFECT** (minor: silent zero results) | Executed: `lang:en-US` → `'en-us'`, `lang:english` → `'english'`, `?language=EN` → `'EN'`, all sent as `{"term": {"language": …}}` (`services/search/filters.py:145`) against a `keyword` field (`index_schema.py:305`) holding bare codes (`file_index_metadata.py:70`), so they match nothing. `normalize_language` maps all three to `en`. Validators disagree too: `user_settings_transcription_validators._validate_source_language` rejects `EN`, `ReprocessRequest.validate_language` accepts it. | Normalise through `normalize_language` in `_parse_language` and in the filter object; make both validators call it. | BE-7 | confirmed (fixed on phase-0 by ea99021cf) |
| `services/search/file_index_metadata.py:70` | `media_file.language or "en"` | LATENT | `utils/language.py` docstring: "Do not pass `"en"` to make an unrecognised language work". An undetected language is indexed (and faceted) as English. | Index `None`/`und` and let the language facet show "unknown". | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/endpoints/summarization.py:457-459`, `api/endpoints/files/transcript_export.py:282-284`, `api/endpoints/files/subtitles.py:190-192` vs `utils/download_names.py:31` | export filename base | **LIVE DEFECT** (live recordings with a dot in the title) | Three inline `source_name.rsplit(".", 1)[0]` copies ignore `download_base_name(filename, live=…)`, whose docstring names the bug: "`Standup 10.30`" → "`Standup 10`". Summary uses `title or filename`, transcript/subtitles use `filename`, so one file's exports get different names. | Call `download_base_name(..., live=bool(file.live))` in all three with one name source. | BE-7 | confirmed (fixed on phase-0 by 73cdcc589) |
| `api/endpoints/transcript_segments.py:383`, `api/endpoints/speaker_clusters.py:305`, `services/clustering/gender.py:149`, `utils/transcript_comparison.py:133` vs `utils/speaker_labels.py:77` | speaker display label | divergence | Four `display_name or name` chains beside `canonical_speaker_label` (voiceprint suggestion promotion, `hides_name`). `speaker_clusters` calls `hide_machine_identities` first; the other three do not. | Call `canonical_speaker_label_for_row`. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

### 7. Crypto / hashing (security rows went to the owner privately)

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `auth/email_verification.py:49`, `auth/invitations.py:53`, `auth/password_reset.py:148,215,246`, `api/endpoints/auth/oidc.py:148` vs `auth/bearer_secret.py:19` | at-rest token digest | duplicate | Six inline `hashlib.sha256(x.encode()).hexdigest()` beside the shared `sha256_hex` (used by SCIM and service tokens). Refresh tokens use SHA-512 (`auth/token_service.py:179`, docstring "for FIPS 140-3" — SHA-256 is equally approved). | Call `bearer_secret.sha256_hex` everywhere; leave refresh tokens on SHA-512 only if documented as a deliberate choice. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

### 8. Error-message extraction

`detail=str(exc)` occurs 23 times in `api/` (rg count 29 incl. services); every one inspected catches a
typed domain/validation error, not a raw infrastructure exception (negative result). One divergence here went to the owner privately.

### 9. Validation

Upload magic bytes: one implementation (`utils/file_validation.validate_uploaded_file`), applied on
all four byte-ingest paths (`files/upload.py:500`, `files/complete_upload.py:367`, `live.py:159`,
`watch_sources/processing.py:207`). Size ceiling: one (`core/tenant_limits.effective_upload_ceiling`),
used by upload, multipart complete, live, watch sources, yt-dlp, mediacms. Password policy: one
validator (`auth/password_policy.validate_password`), with one divergence that went to the owner privately.

### 10. Cosine score conversion

Clean. `utils/cosine_space.py` (2 functions) is used at every kNN read in the speaker/voiceprint
plane (`opensearch_service/{matching,profiles,clusters}.py`, `profile_embedding_service.py`,
`similarity_service.py` incl. the `min_score` write, `speaker_matching/match_storage.py`).
The five other `_score` readers (`search/chunk_retrieval`, `result_processing`, `split_bm25`,
`summary_plane_search`, `two_phase_search`) rank by BM25/RRF, never compare to a cosine threshold.
Inline formulas are policed by `backend/tests/unit/test_cosine_conversion_discipline.py`.
Command: `for f in $(rg -l '\["_score"\]|get\("_score"' -g '*.py' app); do echo "$(rg -c raw_cosine_from_opensearch_score $f || echo 0) $f"; done`.

### 11. Module-level constants (same name or meaning, different value)

Full list: `scripts/const_scan.out` (119 differing names; most are unrelated meanings sharing a
generic name such as `BATCH`, `KEY`, `PAGE`). Rows below are the ones with ONE meaning.

| path:line | symbol | class | evidence | fix | owner | verified |
|---|---|---|---|---|---|---|
| `services/hold_guard.py:129` vs `services/service_token_queries.py:29` | `_IN_FLIGHT_STATUSES` vs `IN_FLIGHT_STATUSES` | LATENT | hold_guard: `{"pending","processing"}`; service tokens: PENDING, QUEUED, DOWNLOADING, PROCESSING, CANCELLING. `is_frozen_state` (`hold_guard.py:341`) treats a held file in QUEUED or DOWNLOADING as "initial run finished", so the background stages of that first run (summary, topics, speaker id via `tasks/hold_skip.py:39` and `file_is_frozen` in tasks) are skipped, leaving a half-processed file. | One `IN_FLIGHT_STATUSES` derived from `FileStatus` in `core/enums.py`, imported by both. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/websockets.py:495`, `utils/websocket_notify.py:47`, `services/video_processing_service.py:89`, `services/redis_cache_service.py:255`, `services/progress_tracker.py:323` (+ `tasks/utility.py:97`) | WS publish + `"websocket_notifications"` literal ×7 | duplicate | Five publish implementations (sync `send_ws_event`, async `publish_notification`, two inline async/sync publishes, one that builds its own Redis client per call) and seven copies of the channel name. | One channel constant; all publishes through `utils/websocket_notify._publish` (and `send_ws_event_for_file` where a file is named). | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/endpoints/speaker_match_notify.py:32-51` | `send_bulk_update_notification` | UNVERIFIED | From a threadpool thread (no running loop) it always takes `asyncio.run(publish_notification(...))`, driving `api.websockets.redis_client` — an asyncio client created on the main loop — from a fresh loop; a cross-loop failure raises `RuntimeError`, caught at :56 and logged as a warning. Not run (needs Redis). | Call the sync `send_ws_event` (same payload). | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/voiceprint_upgrade/vocab.py:171` vs `utils/speaker_identity_source.py:81` | `MACHINE_IDENTITY_SOURCES` | duplicate | tuple vs frozenset of the same two values. | Import one. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `models/model_licence_acceptance.py:29` vs `services/local_models/licence_acceptance.py:44` | `METHODS` | duplicate | identical tuples. | Service imports the model's. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `models/voiceprint_upgrade.py:43` vs `services/voiceprint_upgrade/vocab.py:29` | `OPEN_STATES` | duplicate | strings vs `RunState` members with the same values. | One. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/chat/prompting.py:123`, `services/llm_budget.py:73`, `services/llm_usage.py:63` | `CHARS_PER_TOKEN = 4` | duplicate | 3 copies. | `core/constants`. | BE-3 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/deps_context.py:42`, `core/inert.py:43`, `middleware/csrf.py:30`, `middleware/demo_readonly.py:38` | `SAFE_METHODS` | duplicate | 4 identical frozensets. | One. | BE-3 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `schemas/content_hold.py:24` / `services/content_hold_service.py:62` (`MAX_FILES_PER_HOLD`), `schemas/chat.py:30` / `services/chat/prompting.py:116` (`MAX_SYSTEM_PROMPT_CHARS`), `auth/email_verification.py:41` / `auth/password_reset.py:34` (`MAX_TOKENS_PER_HOUR`), `services/privacy/purge_pending.py:55` / `utils/task_utils.py:36` (`_ACTIVE_TASK_STATUSES`), `services/erasure_org_member_rerun.py:81` / `services/org_content_transfer.py:76` / `services/search/availability_stamp.py:53` (`TERMS_CHUNK`) | schema-vs-service limit pairs | duplicate (a limit that must agree, held twice) | identical today; nothing ties them. | Schema imports the service constant (or both from `core/constants`). | BE-3 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/endpoints/admin_holds.py:73` vs `api/endpoints/org_admin_holds.py:68` | `_ERROR_STATUS` | duplicate | Same map, one uses `HTTP_422_UNPROCESSABLE_CONTENT`, the other the deprecated alias `HTTP_422_UNPROCESSABLE_ENTITY` (same 422). | One shared map. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/endpoints/pipeline_settings.py:32` vs `services/file_provenance_view.py:30` | `_ENGINE_DISPLAY` | divergence | `'native'` → `'diar-native engine'` vs `'diar-native'`; the admin page and the file provenance panel name the same engine differently. | One display map. | BE-7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `core/languages.py:126` vs `core/local_asr_catalog.py:79` | `WHISPER_LANGUAGES` | LATENT (name clash) | dict of codes vs the string `"whisper-99"`; an import from the wrong module type-checks as `Any`-ish use and fails at run time. | Rename the catalog one (`WHISPER_LANGUAGE_SET_ID`). | BE-3 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

---

### Handoff to JOB-1

- `tasks/utility.py:97` publishes to `"websocket_notifications"` directly (6th publish path).
- `tasks/transcription/context.py:52-55` cloud-ASR backoff `CLOUD_ASR_RETRY_BASE * 2**retries` is a 4th retry schedule; `core/task_config.py:160` `OOM_BACKOFF_BASE_MINUTES` feeds the uncapped OOM sweep (§4).
- `tasks/hold_skip.py:39` and the `file_is_frozen` checks in `tasks/{summarization,topic_extraction,speaker_identification_task,speaker_attribute_task,speaker_attribute_migration_task}.py` inherit the `_IN_FLIGHT_STATUSES` gap (§11).
- `core/task_liveness.py:61` vs `core/task_replay.py:60` two heartbeat keys: documented as two mechanisms (app task id lease vs Celery replay), NOT A DEFECT; listed so nobody merges them by name.

### Negative results (investigated, correct)

- SSRF: every LLM, ASR (Gladia, OpenAI-compatible), OIDC discovery/JWKS, media and thumbnail fetch goes through `utils/url_validation` and pins; `llm_model_discovery.py:413` dials a hard-coded Anthropic URL; `llm_local_endpoints` uses fixed internal targets.
- `redaction/llm_guard._is_local_address` vs `_reject_reason`: different question; metadata reads "local" but `resolve_public_addresses` refuses it first; 100.64/10 reads remote → masked. Fail closed.
- `smtp_transport.is_loopback_host` misses `::ffff:127.0.0.1` → treated as remote → encryption required. Fail closed.
- Availability (trash/quarantine) and WS suppression: single source with AST guards; every access-helper consumer applies it.
- `collection_visibility.org_readable_collection_ids` → `permission_queries.org_readable_collection_ids`, and `PermissionService.get_collection_permission` → `collection_visibility.collection_permission`: service-over-repository delegation, not duplicates.
- Speaker label normalisation (`asr/base.normalize_speaker_label`) is one function; both provider hierarchies delegate.
- Upload magic bytes and size ceiling: one implementation each, applied on every ingest path.
- Cosine conversion: clean (§10).
- `detail=str(exc)` sites: all typed domain/validation errors.
- Comments and analytics surfaces go through `get_file_by_uuid_with_permission` / per-file ids.

### Not verified

- E-mail case defect (§6) is shown by executed normalisation plus the quoted queries, not by a live login (no database allowed).
- The `speaker_match_notify` cross-loop failure needs Redis.
- The size of the chat evidence loss from the hidden-file post-filter and from the collection-term cap was not measured.
- Translations, docs and env vars were out of this sweep's scope.

## 11. Adversarial round

Four reviewers, each in a fresh session and briefed to refute, re-derived the headline counts and
tried every finding and every prescribed fix against the build, the tests and production. Their
corrections are folded into section 0, the ledger, the layering table (section 3) and the SQL map
(section 7); where a row in sections 2, 5, 6, 9 or 10 says otherwise, the review below wins.

| Review | Scope | Counts re-derived | Refuted or corrected | New findings | verified |
|---|---|---|---|---|---|
| R1 | Ledger, domains, layering fixes, SQL map, route table | All equal (1,621 rows; 145 ignores; 530 entries, 1,707 sites; 706 routes) | 22: fixes that would have added `services -> tasks` edges (L62, L87-L90, L70, ten kept rows that import dispatch helpers), the wrong function in `core/security.py`, `db_helpers` mostly not queries, SQL targets in `core`/`utils` that kept the violation, `segment_dedup` leaving the package, `app.transcription` still named by the contract, batches over 120 sites | The `db/` wording in L1; the module-to-package rows for the move tool | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R2 | Handlers, response schemas, endpoint usage, integer ids | Equal; 17 SCIM routes, not 16; one async dependency | B1 scope, a fix that fails `test_llm_endpoint_safety_call_sites.py`, a guard that would miss B3/B5, five "no caller" rows that have callers or documented use | D1 (chat turn teardown on the event loop), G10, G11 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R3 | Concept sweep | Equal | 6 of 8 priority items narrowed (hold guard consequence, retry delays unreachable, fixes that break pinned tests), one security item refuted | A fourth export-name copy; `_build_filters` call site 7 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R4 | Dead code, fail-open, splits | Equal, except the overload-swallow allowlist has 23 entries, not 27 | 8 of A's fixes (wiring the ASR schemas would show every local model as downloaded), D's global-variable traps (`manager` in websockets; 29 test files patch the `minio_service` module object) | D4 (custom vocabulary `is_active`) | confirmed (path:line refs and named symbols re-resolved at HEAD) |

The corrected layering fixes are already in section 3 (the `b+c` and `owner` kinds) and the
corrected SQL targets in section 7. The ledger took R1's corrections: four domain changes, `utils/rttm.py`
moves, `segment_dedup.py` stays in the package, and row notes for the string-loaded plugin package
and the nine module-to-package rows.

### R1: ledger, layering, SQL map

Tree: `.claude/worktrees/be-1` at 317e394d8 (clean apart from the three untracked inventory files
under review). Scripts: (a BE-1 scratch script, not kept) (run with `backend/venv/bin/python` from
`backend/`).

#### Measured counts and how

| What | Result | Command | verified |
|---|---|---|---|
| Ledger rows vs `git ls-files backend/app` minus `tasks/` | 1,621 rows = 1,621 paths; 0 missing, 0 extra, 0 duplicate `old`, 0 duplicate `new`, 0 `new` equal to any `old` or tracked path, 0 base-name renames | `scripts/r1/ledger_check.py` | confirmed (git ls-files backend/app minus tasks = 1621 = move-map.backend.tsv data rows) |
| Row kinds | 1,123 keep, 495 moves, 3 DELETE; 443 flat modules (services 289 + endpoints 154) moved; no flat module left in `services/` or `api/endpoints/` | same, plus `domains` check | corrected: 1,122 keep, 496 moves, 3 DELETE (python csv over move-map.backend.tsv; total 1621); flat services 289 + endpoints 154 = 443 moved is right |
| `domains.tsv` counts | all 46 domains' services/endpoint module counts equal the ledger's final tree; the `existing` flag matches the 24 packages today | inline script (section 1) | corrected: domains.tsv has 45 domains, not 46; services\_modules and endpoint\_modules equal the move-map final-tree counts of non-\_\_init\_\_ .py files in all 45; the 21 existing flags match servi... |
| Import-linter today | 6 contracts KEPT, 145 ignores (7 + 3 + 113 + 2 + 20) | `lint-imports --no-cache` | confirmed (pyproject.toml: 6 contracts, ignore\_imports 0+7+3+113+2+20 = 145) |
| Import-linter after ALL ledger moves (grimp graph remapped by the ledger, ignores remapped, the 56 ignores whose edge stops being a violation deleted, `unmatched_ignore_imports_alerting = "error"`) | **6 KEPT, 89 ignores left, none stale** — the moves create no new violation | `DROPFIXED=1 scripts/r1/sim_lint.py all error` | n/a: simulated grimp result not reproducible without running lint-imports |
| Same, but leaving `app.transcription` in the contracts | `Module 'app.transcription' does not exist.` (lint fails) | `scripts/r1/sim_lint_notx.py` | n/a: simulated result not reproducible here |
| `sec_layering.md` rows vs `pyproject.toml` ignores | 145 = 145, same (contract, edge) set; L rows = exactly the 105 "removal planned" comments; edge-kind table recounted equal (105 = 46 a + 57 b + 2 c) | `scripts/r1/` inline | confirmed (145 ignores in pyproject.toml; 105 "removal planned (layering)" comments) |
| `sec_sql.md` rows vs the three baselines | 530 = 530 entries, 1,707 = 1,707 sites, every count equal | `scripts/r1/sqlcheck.py` | confirmed (530 baseline lines, 1707 sites, all 530 rows of 7.4 equal) |
| Route table regenerated by importing `app.main` (TESTING=True, scratch dirs) | 706 = 706 rows, identical method/path/name in identical order (only difference: my script left the websocket route's method `None`, the file writes `WEBSOCKET`) | inline; output (a BE-1 scratch script, not kept) | confirmed (route-table.json holds 706 routes) |

#### 1. Refuted or corrected items

| # | Item | Evidence | Correction | Owner | verified |
|---|---|---|---|---|---|
| R1 | Ledger: `transcription/segment_dedup.py -> scripts/engine_fixtures/reference/segment_dedup.py`, reason "no production importer" | It leaves the `app` package, so no dotted rewrite exists for its importers: `backend/tests/unit/test_segment_dedup.py:69-74` (6 imports), `backend/scripts/boundary_replay.py:29`, `scripts/engine_fixtures/gen_assembly_goldens.py:189` (run as a subprocess by `tests/unit/test_engine_assembly_goldens_current.py:21`). The module itself imports `app.engine_client.text` (line 18), so it cannot run outside the backend anyway. It also lands in ROOT-1's tree. | Keep it inside `app` (e.g. `services/transcripts/` or `services/diarization/` beside `speaker_assigner`) or make it a DELETE row together with its test and the two scripts once the owner decides. Not a move out of the package. | BE-6 / owner | confirmed (applied: move-map.backend.tsv:1563 now maps segment\_dedup.py to services/diarization/, inside app) |
| R2 | Ledger: `transcription/__init__.py`, `transcription/engine/__init__.py`, `transcription/CLAUDE.md` DELETE rows say nothing about what else names the package | Deleting `app/transcription` breaks `lint-imports` until `backend/pyproject.toml:119` (`"app.transcription"` in the no-api contract's `source_modules`) and the layer `"services : transcription"` are edited — reproduced above. `backend/tests/unit/test_import_contracts.py:175` asserts that `source_modules` set and fails too. `app/transcription/CLAUDE.md` is named by root `CLAUDE.md:261`, `engine_client/contract.py:5`, `tasks/transcription/finalize.py:4`, `utils/CLAUDE.md:118`, `tasks/CLAUDE.md:351`, `app/README.md:65`, `engine.proto:20`, `test_engine_contract_version.py:4`, `docs/diarization-openblas-der/README.md:72`, and the `doc_references.txt:5` baseline key. A DELETE has no target for the tool's path rewrite. | Add to the DELETE rows: edit both contracts and the contract test in the same commit; re-point the ten references to `services/diarization/CLAUDE.md` (or `engine_client`'s guide); drop the baseline line. | BE-6 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R3 | Ledger: `transcription/engine/config.py -> engine_client/config.py` (and the brief counts `engine_client` as a foundation layer) | The module imports `app.services.system_settings_service` (line 62, function level) and `app.transcription.config` (lines 19, 116), which becomes `services.transcription.config`. The move adds a foundation -> services edge. `lint-imports` does not see it (`engine_client` is in no contract), so the sim stays green, but it breaks the brief's "no foundation importer" bar. (`engine_client` already has six such edges: `errors.py:21-24`, `media.py:39`, `request_builder.py:29`.) | Either move it to `services/transcription/` beside `config.py` (its other half), or accept and record the edge. | BE-6 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R4 | `sec_layering` L62/L63: "move `dispatch_task_by_name` into `services/transcription/` (it sends by name already)" | False. It looks up a stage name in `STAGE_DISPATCHERS` (`api/endpoints/files/reprocess_dispatch.py:139-146,170`), and each `_dispatch_*` helper imports a task module and calls `.delay` (lines 80, 89, 97, 108, 120, 128: `search_indexing_task`, `analytics`, `speaker_tasks`, `summarization`, `topic_extraction`, `speaker_clustering`). Moving it as written adds six `services -> tasks` layer violations. | Move it together with the `_dispatch_*` helpers, and in the same commit replace each `.delay` with `celery_app.send_task("<registered name>", ...)` (fix c). Count it as b+c. | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R5 | `sec_layering` L87-L90: "move `dispatch_upload_pipeline` into `services/files/upload_dispatch.py` ... one change fixes both edges" | The function's module imports `app.tasks.transcription.dispatch_transcription_pipeline` (`upload_dispatch.py:57`, a plain function, not a task) and `app.tasks.thumbnail.generate_thumbnail_task` (line 88). The move clears the two api edges but adds two `services -> tasks` layer violations. | Also send `generate_thumbnail_task` by name, and move `dispatch_transcription_pipeline` (a helper) down or wrap it behind a send by name. | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R6 | `sec_layering` L70: fix **c**, "send `extract_topics_task` by its registered name" | `ai_insights_companion.py:118-119` imports two names: `extract_topics_task` (a task, `name="ai.extract_topics"`) and `send_topic_extraction_notification` (`tasks/topic_extraction.py:65`, a plain function, called at line 149). Sending by name leaves the edge. | b + c: also move `send_topic_extraction_notification` into `services/summaries/` (or `notifications`). Table: c becomes 1, b becomes 58 (or mark it "b+c"). | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R7 | `sec_layering` K4, K7, K15, K16, K18, K24, K35-K37 (and the template reason "to send (or look up) a Celery task"; K30-K40 "Then fix c") | AST check (`scripts/r1/taskcheck.py`): the imported names are dispatch HELPERS, not tasks: `notify_hold_released` (K4, K18), `dispatch_file_facts` (K7, K15), `dispatch_speaker_rename` (K16), `dispatch_transcription_pipeline` (K24, K35-K37), plus `send_notification_via_redis` beside K24. K9 and K38 also import a constant (`TASK_TYPE`, `CANCEL_RECONCILE_DELAY_S`) next to the task. Each helper ends in `.delay`/`.apply_async`, so the late-binding reason holds, but "fix c removes it" does not. | Reword these rows: the helper (and the constant) moves to the service side (b), then it sends by name (c). | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R8 | `sec_layering` L94, L97, L99: "split `core/security.py` ... move `verify_token`'s user lookup and audit into `app/auth/token_service.py` (one change fixes the four `core.security` edges)" | `verify_token` (`core/security.py:406`) has no user lookup. It holds only the audit imports (lines 464-466). The `User` import (line 20) and `local_password_allowed` (line 14) are used by `authenticate_user` (lines 353-405: `db.query(User)` at 381, `local_password_allowed` at 389). `app/auth/token_service.py` already exists (it imports `core.security.accepted_algorithms`). | Move `authenticate_user` (callers: `api/endpoints/auth/authenticators.py:31`) to `auth/`, and move the `verify_token` audit branch or pass it in. Those two moves clear L94, L97, L98 and L99. | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R9 | `sec_layering` L32: "each function of `utils/db_helpers.py` is a query: move it to its domain's repository module ... and delete the module" | Only 1 of 3 functions is a query: `file_has_transcript` (line 47, the only user of `models.media.TranscriptSegment`, 3 importers). `org_stamp_is` (11 importers) and `owned_in_tenant` (5 importers) are SQL expression builders that import only `core.tenancy`. Moving them into one domain's repository would make 16 cross-domain imports of that domain. (`apply_tenant_scope` and `get_user_files_query`, named by `app/README.md:223` and `utils/README.md:80`, no longer exist: stale docs, DOC-*.) | Move only `file_has_transcript` (to `services/transcripts/` or `files/`). The two predicates stay in `utils`, and the module is not deleted. | BE-2 / BE-9c | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R10 | `sec_layering` vs `sec_sql`: the same functions have two different targets | `sec_sql` sends `core/celery_metrics.py`, `core/security.py`, `core/task_replay.py` to new `core/*_queries.py`, and `utils/benchmark_timing.py`, `utils/db_helpers.py`, `utils/task_utils.py` to new `utils/*_queries.py` (BE-9c.2, rows at sec_sql:469-491). Those modules query ORM models (grimp: each imports `app.models.media`/`user`), so a `core/` or `utils/` repository module keeps the `core/utils -> models` layer violation (`"db : utils : core"` is the bottom layer). `sec_layering` L92, L95, L31, L45 and L94/L97 send the same code to `services/jobs/`, `services/transcription/` and `auth/`. Two writers (BE-2 and BE-9c.2) target different places for one statement. | Use the layering targets in `sec_sql` (`services/jobs/...`, `services/transcription/...`, `auth/...`) and move the rows to the batch that owns that domain. Neither `core` nor `utils` can host an ORM repository. | BE-1 (fix the map) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R11 | L1 table: "`db/` — Session, migration runner, **shared repositories**" | The layers contract puts `db` at the bottom (`"db : utils : core"`), below `models`. Today `app.db` imports nothing from `models`, `schemas`, `auth` or `services` (grimp: 0 edges). A shared repository that queries ORM models would need `db -> models`, a new violation. | `db/` can hold only Core/`text()` SQL that names no ORM class. Shared ORM repositories need another home (e.g. `services/<domain>/repository.py` of the owning domain), or `models` has to move below `db` in the contract (an owner decision). Fix the L1 sentence. | owner (00-layout-standards) | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R12 | `sec_layering` L103: "the pure rule table and `validate_password` go to `core/`" | `validate_password` is not pure. The policy calls `password_blocklist.is_blocklisted`, `find_context_word` and `pwned_count` (`auth/password_policy.py:408,419,430`; `pwned_count` is an HTTP call), and reads `core.process_auth_settings` (itself an L60 `core -> services` edge). It cannot move to `core` without `auth/password_blocklist.py` (which imports only `core.config`, so it could follow). | Name `password_blocklist.py` as moving with it, or drop the `model_validator` from `schemas/user.py:75-85` and validate in the service/endpoint (no layer change). | BE-4 / BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R13 | `sec_layering` L68/L69: "move `_load_speaker_profile_sync_payload` and the matching step into `services/speakers/`" | `tasks/speaker_update_task.py` imports **eight** names from `speakers_profile_workflow` (lines 48, 158, 232-237: `_load_speaker_profile_sync_payload`, `_handle_speaker_labeling_workflow`, `_clear_video_cache_for_speaker`, `_handle_profile_embedding_updates`, `_load_profile_speaker_names`, `_push_speaker_display_names`, `_push_speaker_profile_info`, `_update_opensearch_speaker_name`). All must move or the edge stays. | List all eight. | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R14 | `sec_layering` L66/L67: "move `trigger_retroactive_matching` into `services/speaker_matching/`" | It calls six private helpers of `speaker_update.py` (`_snapshot_trigger`, `_load_candidates`, `_score_candidates`, `_persist_and_commit`, `_load_suggestion_speaker_documents`, `_push_speaker_documents`) and `_send_bulk_update_notification` from `api/endpoints/speaker_match_notify.py` (function at lines 448-572). Feasible (that api module imports only `logging`/`typing`), but leaving the notifier in `api` would make a `services -> api` edge. | Name the helper set and the notifier function as moving too. | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R15 | `sec_layering` L72: "`technical_metadata` is a helper ... move it into `services/media/`" | Its call chain (`metadata_from_probe` -> `_tag_fields`/`_location_fields`) uses `parse_media_date` and `parse_iso6709` from the sibling task modules `tasks/transcription/metadata_extractor.py` and `geo_location.py` (`probe_metadata.py:17-18,85,126`). Moving only the function leaves a `services -> tasks` edge. | Move `probe_metadata.py`, `metadata_extractor.py` and `geo_location.py` whole into `services/media/` (all pure: they import only `core.enums` and `engine_client`). It is a JOB-1 ledger row (fix a), not BE-2's. | handoff to JOB-1 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R16 | `sec_layering` L76: "move `CompletionContext` and `fire_transcription_completed` ... into `services/transcription/`" | The function is `fire_transcription_complete` (typo). `tasks/transcription/hooks.py` is the **cloud-edition seam** (docstring lines 1-24, `CLOUD_SEAM_VERSION`). `fire_*` reads the registry that `register_*` writes, so moving only the fire half splits the state, and moving the module changes the path the closed cloud edition imports. | Move the whole module and bump/record `CLOUD_SEAM_VERSION`, or keep it. That is an owner decision. | owner | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R17 | `sec_layering` L100/L101 (remove `models.user_llm_settings -> services.bedrock_settings`) | `backend/tests/unit/test_import_contracts.py:192-208` (`test_stale_ignore_fails_the_contract`) uses exactly this ignored edge as its fixture (`assert import_line in source`). Fixing L100 breaks the test, and once all 105 are gone it needs a kept edge (or a planted one). | In the L100 commit, re-point the test to a kept edge (e.g. K1, the `TYPE_CHECKING` `models.media -> services.media_revocation`) or to a planted import. | BE-2 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R18 | `sec_sql` batch sizes "at most about 120" | BE-9a.1 = 132, BE-9a.5 = 124, BE-9a.6 = 123; JOB-4 = 204 sites in one batch. | Split BE-9a.1 (purge_voiceprints alone is 85) and cut JOB-4 into two. | BE-1 / JOB-4 | confirmed (current 7.1 batches: 9a.1=85, 9a.5=102, 9a.6=74, JOB-4=204 in one batch; the split of 9a.1 was applied, JOB-4 cut is a handoff) |
| R19 | `sec_sql` JOB-4 targets `backend/app/tasks/<x>_queries.py` (75 rows); BE-9c.2 target `backend/app/initial_data_queries.py`; BE-9c.1 targets `scripts/corpus_injection/__main___queries.py`, `scripts/demo_seed/__main___queries.py` | L1 rule 1 forbids flat modules at the top of `tasks/` (the guard ends at zero), and the JOB-4 paths are today's paths, not final ones. `backend/app/` top level is a fixed list (L1), so `initial_data_queries.py` needs an L1 change. The `__main___queries.py` names are mechanical. | JOB-4 targets follow JOB-1's domain folders (or the owning `services/<domain>/`). Put `initial_data` SQL in `db/` (Core only) or a `services/<domain>/` repository. Name the two `__main__` targets after the package (`corpus_injection_queries.py`, `demo_seed_queries.py`). | JOB-1 / BE-1 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R20 | `utils/rttm.py` is `keep` | Its only `app` importer is `utils/transcript_comparison.py:116`, which moves to `services/transcription/`. By L1 ("a helper used by one domain lives in that domain") and step 4 it qualifies for a move (other users: `backend/scripts/`, tests). | Move it beside `transcript_comparison` (or to `services/diarization/`), or record why it stays generic. Low impact. | BE-6 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R21 | Ledger rows for `services/protected_media_providers.py`, `services/protected_media_plugins/*` carry no warning | `PLUGIN_PACKAGE = "app.services.protected_media_plugins"` (line 31) is a bare string for `import_module`. If not rewritten, `ImportError` is caught at :61 and logged at INFO, and MediaCMS import silently stops. (Found already in `B-engine-dynamic.md:180`; the ledger row should cite it.) | Put the note in the row's reason. Fix: `PLUGIN_PACKAGE = protected_media_plugins.__name__` before the move. | BE-6 | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| R22 | 9 ledger rows where an old module path becomes the new package path (`api/endpoints/{live,local_models,media_collections,privacy,search,speakers,system,voiceprint_upgrade,watch_sources}.py -> .../<x>/<x>.py`) | A prefix rewrite of `app.api.endpoints.search` -> `app.api.endpoints.search.search` also matches the new paths of every other module moved into that folder (`app.api.endpoints.search.search_reindex` would become `...search.search.search_reindex`) and is not idempotent. Live string refs: speakers 4, voiceprint_upgrade 1. | Flag these 9 rows for ROOT-2's tool (exact-module match, or apply them first). | handoff to ROOT-2 / BE-6 | confirmed (path:line refs and named symbols re-resolved at HEAD) |

#### 2. Domain spot-checks (≥ 40)

Checked 63 flat-module assignments against docstring, imports and importers. Method: the 43 modules
whose domain matched neither an imported nor an importing domain (`scripts/r1/affinity.py`), plus 20
by name (`scripts/r1/look.py`). **57 agree.** I would assign these 6 differently:

| Module | Ledger | Mine | Reason | verified |
|---|---|---|---|---|
| `services/llm_speaker_id.py` | speakers | llm | Docstring "LLM speaker identification for LLMService". Its only importer is `llm_service`, and it imports llm (2). In speakers it makes an llm <-> speakers cycle. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/email_service.py` | notifications | auth | Docstring "Transactional auth email: password reset, invitation, verification, security notice". 3 of 5 service importers are auth, and the three auth mail flows move to `services/auth/` in the same ledger. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/dispatch_priority.py` | transcription | jobs | "Celery priorities for NLP and download work, with per-user fairness". It is not transcription. Importers are files endpoints and `tasks.transcription.downstream`. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/post_processing_status.py` | files | jobs | Per-file post-processing task states. 13 of 16 importers are tasks; matches the jobs row ("progress"). Weak. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/speaker_match_errors.py` | speakers | speaker_matching | "Errors raised by retroactive speaker matching". Weak. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `utils/rttm.py` | keep | follow `transcript_comparison` | See R20. | confirmed (path:line refs and named symbols re-resolved at HEAD) |

Agreed with (sample): trash (4), audit endpoints, admin_storage_integrity, alertmanager_webhook,
version, speaker_match_notify, analytics_service, formatting_service, file_provenance,
media_mirror_erasure, opensearch_erasure, media_revocation_probe, metadata_speaker_extractor,
migration_admin_notify, notification_service, org_content_transfer, organization_service, reauth,
redis_cache_service, segment_words, session_cap_service, speaker_attribute_settings,
speaker_gender, summary_envelope, system_setting_queries, temp_audio_probe, tenant_stamp_backfill,
thumbnail, user_media_source_queries, voiceprint_extractor, voiceprint_orphan_sweep, ws_admission,
audio_segment_utils, text_preprocessing, progress_tracker, similarity_service,
profile_embedding_service, uuid_helpers, asr_local_model, usage/usage_service, imohash_service,
telemetry, error_categorization_service, request_context, scheduled_job_settings,
hidden_media_service, content_audit, legal/legal_processing_gate (accounts per domains.tsv).

#### 3. Confirmed

- Ledger structure (L5): one row per tracked path, no duplicate or colliding `new`, no rename, no
  module/package name clash, no flat module left, `main.py`/`initial_data.py`/guides `keep`, the 11
  `core/settings_*.py` -> `core/settings/` (no `core/settings.py` exists, and nothing does
  `from app.core import settings`).
- The `core`/`utils` moves follow step 4. The six non-layering ones (`chat_flag_registry`,
  `chat_metadata_budget`, `live_streaming_catalog`, `local_asr_precision`,
  `search_model_baselines`, `gpu_stats`) have exactly one importing domain. Every "layering (a)"
  move (`backup_metrics`, `tenant_limits`, `file_hash`, `file_retry`, `prompt_manager`,
  `segment_postprocess`, `stats_helpers`, `stuck_file_recovery`, `summary_settings`,
  `task_cancel`, `tenant_sharing`, `transcript_builders`, `transcript_comparison`,
  `user_settings_helpers`, `auth/{email_verification,invitations,password_reset}`) has no
  importer left in core/utils/db/models/schemas/auth/middleware/engine_client after the ledger
  (grimp importer lists, `scripts/r1/importers.py`). Proven end to end by the import-linter
  simulation: 0 new violations, 56 ignores cleared (all 46 "a" rows plus K28-K30, K32-K35, K37,
  K38, K40), 89 left, none stale. Caveat: `tenant_sharing`, `tenant_limits`, `file_retry`,
  `summary_settings` are imported by several domains, so "belongs to one domain" is loose for
  them; their placement is still sensible.
- A domain with fewer than three modules: only `media_collections` has 2 services modules (plus 5
  endpoints); every other domain has ≥ 3 modules across layers. The notes, protected_media_plugins
  and transcript_realign packages are merged as stated.
- `Path(__file__)`: the only moved file using it is `services/tenant_stamp_backfill.py:41`
  (`parents[2]` -> needs `parents[3]`), and it is marked `self_paths=yes`.
- Layering fixes verified feasible as written: L11 (`ISSUE_MESSAGES` is a pure literal;
  `core/pipeline_constants.py` exists), L13 (no foundation caller of
  `canonical_speaker_label_for_row` once `transcript_builders` moves), L23 together with L95
  (`core.task_replay` imports `update_task_status` only inside `_mark_task_row`, which L95 moves),
  L29 (`send_ws_event_for_file` has only api/services/tasks callers), L31, L38, L71 (a real task
  `update_file_access_index`, module-level import), L73, L74, L75, L81 (exactly the two service
  calls `revoke_all_sessions`, `reindex_group_shared_files`), L85 (`resolve_org_context` takes a
  `RequestScope`, no FastAPI types), L92 (`_count_in_flight` has one caller), L102 (`auth/roles.py`
  has no imports). K1/K2 are `TYPE_CHECKING`-only.
- `sec_sql`: 530 entries and 1,707 sites match the baselines exactly; no target module is written
  by two batches or two lanes; the two domain sets are 651 and 651 sites (B is 663 with ENV-1's
  12, which the text excludes); every set-A target is in BE-9a and every set-B one in BE-9b; all
  15 `existing` targets exist after the moves; every "final path" equals the ledger's new path.
- Route table: identical to a fresh import (706 rows, same order). All routers are included
  unconditionally (`main.py:466-489`, `api/router.py`), so `TESTING=True` does not hide routes.
  Suggestion for BE-6's snapshot: it checks method/path/name only. A move commit that rewrites
  `api/router.py` could drop a `capability` or `refuse_under_grant` dependency (`router.py:149-170`)
  unseen; add each route's dependency callables to the snapshot.

#### 4. Handoffs

- JOB-1: R15 (`probe_metadata`, `metadata_extractor`, `geo_location` -> `services/media/`), R19
  (JOB-4's flat `tasks/*_queries.py` targets), R16 (`tasks/transcription/hooks.py` cloud seam).
- ROOT-2: R22 (module path that becomes a package path), R21 (string literal for `import_module`).

#### 5. UNVERIFIED

- Whether the move tool (ROOT-2; `apply-move-map.py` does not exist in the tree) rewrites
  string-literal module paths, the parent import form for the 9 module->package rows, and the code
  inside test string literals (`test_import_contracts.py:115` plants
  `from app.services.minio_service import upload_file`; its `is_file()` guard fails loudly if the
  path is not rewritten).
- The simulation remaps grimp's graph. It proves the contracts on the moved graph, not that the
  rewritten source imports resolve.
- L51/L60/L78 (registration hook for auth settings), L57 (pass recovery callables into
  `broker_orphans`), L58/L59 (Celery `worker_process_init` from the service), L61, L91, L93,
  L100 (whether response schemas read the model properties at `user_llm_settings.py:150,155`):
  plausible, not traced end to end.
- The K-row claim "a module-level import would be a cycle" was not checked per row.
- L74's "JOB-1 has the ledger row for that module": `move-map.tasks.tsv` does not exist yet.
- Domain choices are judgment; the six disagreements above are opinions with reasons, not defects.

### R2: handlers and routes

Tree `.claude/worktrees/be-1` at 317e394d8 (clean apart from 3 untracked scratch links). Read-only.
Scripts written for this review: (a BE-1 scratch script, not kept), `r2_routes.py`,
`r2_usage_repro.py`. Scratch output: (a BE-1 scratch script, not kept), `r2_usage_empty.txt`.
Env for app imports: `PYTHONPATH=$PWD TESTING=True TEMP_DIR=$S DATA_DIR=$S MODELS_DIR=$S venv/bin/python -W ignore`.

#### Headline counts re-derived

| Claim | Mine | Command | verified |
|---|---|---|---|
| 706 routes, 31 async routes / 30 functions | **706 / 31 / 30, same** | `r2_routes.py` (walks `app.routes`, `inspect.iscoroutinefunction` on the endpoint) | confirmed (706 / 31 / 30 reproduced) |
| 0 async dependencies | **1**: `fastapi.security.oauth2.OAuth2PasswordBearer.__call__` is async. It reads only a header (no I/O), so the conclusion holds and the count does not (22 distinct dependency callables) | heredoc that walks `route.dependant.dependencies` recursively | confirmed (AST: 0 async in-repo dependencies; framework OAuth2PasswordBearer.\_\_call\_\_ is async) |
| 82 no-schema 2xx responses, 81 operations | **82 / 81, same**. Split: 49 `application/json` with empty schema, 32 with no content (28 x 204 + 4 downloads), 1 `text/csv` | heredoc over `backend/openapi.json` | confirmed (openapi.json: 701 ops; 82 with a 2xx lacking a schema; 81 if only operations with NO schema at all) |
| 15 NEED / 34 wrong media type / 33 fine | **same** (15+34 = the 49 json rows; 28+5 = 33) | same | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| live `app.openapi()` equals the snapshot | **true** (557 paths each) | heredoc | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `check_usage.py` exit 0, 90 baselined; `--empty`: 54 / 23 / 13 | **same** | `scripts/guards/check_usage.py [--empty]` | confirmed (re-run) |
| `test_route_has_a_caller.py`: 89 xfails, 12 NO_FRONTEND_CALLER | **same** | ast over the module | confirmed (89 / 12 recounted) |
| 11 integer path/query id params | **11, same set** | heredoc over `dependant.path_params + query_params` | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| SCIM routes "all 16" (A3) | **17** | route table | confirmed (route-table.json: 17 /scim/v2 routes) |

---

#### 1. Refuted or corrected

##### 1.1 MISSED LIVE DEFECT (B9): every chat turn does sync DB, Redis, DNS and audit I/O on the event loop

This finding is bigger than B5. It also refutes the negative result "No sync SQLAlchemy Session use in
any async handler or helper beyond those the existing guard already pins".

- **Path.** `stream_reply` (`services/chat/service.py:689`, under `anyio.CancelScope(shield=True)`)
  awaits `_teardown_turn`, which awaits `_finalize_turn` directly (`service.py:388`). Neither is offloaded.
  `_finalize_turn` is `async def` (`services/chat/persistence.py:48`) and calls these sync functions inline:
  - `:104` `limits.clear_cancel(...)`: `redis_core.get_request_redis().delete(...)` (`limits.py:272-277`),
    which is a sync Redis round trip;
  - `:107` `fire_message_complete(ChatCompletionContext(...))` runs every hook inline (`hooks.py:130-137`).
    `record_chat_usage` is registered at startup in every edition (`main.py:166`, then
    `startup/warmups.py:92-102`, then `chat/usage.py:101-103`). It runs `with session_scope() as db:
    record_event(...)` (`usage.py:61-62`): a pool checkout, an INSERT and a COMMIT, all sync, on the loop;
  - `:124` `local=bool(is_local_provider(...))`. For a `vllm`/`ollama`/`custom` provider whose `base_url`
    host is not an IP literal or a `_LOCAL_HOSTNAMES` entry, this reaches
    `resolve_public_addresses`, and so `socket.getaddrinfo` (`redaction/llm_guard.py:366-369, 458`;
    `url_validation.py:219`). There is no cache;
  - `:131` `_audit_message` → `audit_logger.log` → `_record_in_sink` (`auth/audit.py:396-416`). The
    defaults `AUDIT_LOG_TO_OPENSEARCH=True` and `AUDIT_LOG_ASYNC_INDEXING=True`
    (`core/settings_security.py:139, 143`) give an outbox INSERT. If that fails, the fallback is a sync
    `client.index` to OpenSearch.
- **Repro.** (a BE-1 scratch script, not kept)
  prints `async _finalize_turn: … 104:limits.clear_cancel, 107:fire_message_complete, … 124:is_local_provider, … 131:_audit_message`.
- **Class.** LIVE DEFECT in the default config whenever chat is used (the same condition as B5).
- **Not guarded.** Neither `tests/api/test_async_handler_session_use.py` nor
  `test_handler_blocking_io.py` mentions `services/chat` (`rg -n chat` on both files gives 0 hits).
- **Fix.**
  - Move the post-persist block (clear_cancel, building the context, fire_message_complete and
    `_audit_message`) into one sync function. Run it with `await run_in_chat_thread(...)`, still inside
    the shield. That is the package's own rule (`services/chat/CLAUDE.md:367-371`).
  - For `local=`, use `is_local_provider_at(config, target.address)` with the address the turn already
    pinned in `_endpoint_session`. That costs no second lookup, which is the reason that function
    exists (`llm_guard.py:373-387`).
  - Owners: BE-8c/8d.
  - Tests at risk: `tests/unit/test_chat_stream_reply_characterization.py` (passes `on_teardown`, :140),
    `test_chat_usage.py` and `test_chat_hooks.py`. These call the hooks directly and are unaffected,
    because order is kept when the steps are awaited in sequence.

##### 1.2 B1: two sub-claims are wrong. The LIVE verdict stands, with lower severity.

- **"Two sync SCAN walks" is wrong: there is one.** `cache:status:{user_id}` has no glob, so
  `delete_pattern` takes the direct `client.delete(pattern)` branch (`redis_cache_service.py:173-174`).
- **"The connect is unbounded" is wrong.** redis-py 8.1.0 (the venv) sets `socket_connect_timeout =
  socket_timeout` when it is None (`venv/.../redis/connection.py:888-890`). The `_push_invalidation`
  client therefore connects with a 2 s bound. Setting `socket_connect_timeout` would make this explicit
  but changes nothing; reusing one pooled client remains a valid efficiency fix.
- **Reach.** The SPA calls `POST /files` only as the fallback after a presigned attempt
  (`frontend/src/lib/services/upload/completion.ts:99,135`). It is not every upload.
- **The call-site fix is right.** `await run_in_threadpool(redis_cache.invalidate_user_files, user_id)`.
  No test pins a synchronous call. The only callers in tests patch the attribute.

##### 1.3 B2: the fix as written breaks a test

`tests/unit/test_llm_endpoint_safety_call_sites.py:28-29` requires `_pin_llm_endpoint` to be the
callee of an `ast.Call` inside `get_ollama_models` and `get_openai_compatible_models` (`_called_names`,
:33-41). `await run_in_threadpool(_pin_llm_endpoint, models_url, "…")` passes it as an argument, so
`test_handler_calls_the_ssrf_guard` fails for both handlers. Use either of these instead:
- `await run_in_threadpool(lambda: _pin_llm_endpoint(models_url, "…"))`, where the lambda body is still a
  Call that `ast.walk` finds;
- extend the detector to accept the offloaded form.

The mechanism itself is confirmed: a sync `getaddrinfo` of a caller-supplied host, on the loop.

##### 1.4 Section 1c: "the guard would have caught B1-B5" is false for B5 (and B3, and B9)

- **B5.** The blocking `limits.release_stream_slot` call sits inside the sync closure `_release_once`
  (`chat/messages.py:476`). That closure is reached through a parameter call, `on_teardown()`
  (`service.py:410`), and through `_release_once()` in `guarded`. Neither name is on the deny-list, and a
  pass that only looks at `async def` bodies never enters the closure.
- **B3.** `_probe_local_endpoint` is passed to `asyncio.gather`, not awaited, so "every async helper it
  awaits" does not follow it.
- **B9.** The DB write is inside a registered hook, and `audit_logger.log` sits inside the sync helper
  `_audit_message`.
- **Fix to the proposal.** Follow sync callees one hop (same module, plus registered hooks). Add these
  names to the deny-list: `fire_message_complete`, `session_scope`, `audit_logger.log`,
  `is_local_provider`, `limits.*`. Owner BE-8b.

##### 1.5 Task 3, A1 rows that are wrong

| Route | Audit said | Evidence | Correct verdict | verified |
|---|---|---|---|---|
| POST /api/search/repair-indices | "none" → delete or document | Documented on docs-site: `docs-site/docs/operations/backup-restore.md:727` (`POST /search/repair-indices`) and `developer-guide/neural-search-internals.md:26`. `services/erasure_index_reconcile.py` also names it. | A2 (documented operator API): keep | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| /api/embeddings/migration/* | "none" → delete | `docs-site/docs/developer-guide/privacy-controls-internals.md:602` documents `GET /embeddings/migration/status` (super admin, `policy_skipped`). | owner. Deleting the family needs a DOC edit in the same change. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/management/cleanup-orphaned | delete (BE-7) | The handler docstring (`files/management.py:478-487`) says: "operator runbooks and cron jobs already call it; renaming it would break them". No runbook in the repo confirms it (UNVERIFIED), but the code states that external callers exist. | owner. The task-2 fix that changes the `errors` strings is also a contract change for those callers. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| DELETE /api/admin/users/{uuid} | "only caller is the test-cleanup tool" | It is named on docs-site at `operations/upgrading-to-0-7-0.md:837` and `:951`. | A2 "named only in upgrade notes": owner confirms | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| POST /api/files/{uuid}/analytics/refresh | Test? **no**; B1 "no test at all" | `tests/api/test_file_mutation_permissions.py:89` has `Route("refresh-analytics", "POST", "/api/files/{file}/analytics/refresh", ADMITTED)`, requested at :139-141 by the viewer, editor and owner tests. This is the same table as `/cache` (:88), which the audit counts as tested. | It is tested: B2 has **12** G8 false entries, not 11. Deleting the route also means editing that table, `tests/fixtures/platform_access_matrix_tables.py:144` and `tests/unit/test_route_has_a_caller.py:284`. | corrected: it has a test: test\_file\_mutation\_permissions.py:89 Route("refresh-analytics"); delete must edit that table, platform\_access\_matrix\_tables.py:144, test\_route\_has\_a\_caller.py:284 |
| GET /api/files/{uuid}/thumbnail | "only the coverage tool" | In SKIP_S3 mode the server hands out this route as the thumbnail URL: `files/single_file.py:298` sets `"url": f"/api/files/{db_file.uuid}/{media_type}"`. The SPA asks stream-url for `media_type=thumbnail` (`frontend/src/lib/api/mediaUrl.ts:180,277`). CI runs SKIP_S3 (`.github/workflows/release-validate.yml:233,250`). | There is no production caller. Deleting the route also requires changing the SKIP_S3 mock URL. | corrected: has a production path: SKIP\_S3 mode returns /api/files/{uuid}/{media\_type} as the thumbnail URL (single\_file.py:300; mediaUrl.ts asks stream-url); delete also needs that mock URL ch... |

##### 1.6 Task 3: usage-guard defects, corrected

- **G1 magnitude.**
  - Reproduced. `r2_usage_repro.py` shows the one-segment tails `edit` (chatStream.ts:281), `login`
    (OIDCSettings.svelte) and `*)` (the VoiceprintUpgradeSettings.svelte:141 label). Each matches any
    route ending in `{param}`.
  - "Hides 19" holds only when SPA credits are counted alone (19 = 21 minus chat-edit and saml/login).
  - With the guard's full caller set (docs-site and scripts), **only 6 routes are credited by these
    tails and nothing else**, and one of them is real: chat edit. Fixing G1 alone therefore surfaces 5
    findings: PUT and DELETE `/api/admin/settings/media-sources/{source_id}`,
    `GET /api/prompts/by-content-type/{content_type}`, `GET /scim/v2/ResourceTypes/{resource_id}` and
    `GET /scim/v2/Schemas/{schema_id}`.
  - The others stay hidden by G6: the strings in `scripts/audit-route-coverage.py` credit
    `/scim/v2/{Users,Groups}/{id}` and fix-file. The rest are credited by docs-site upgrade notes:
    `admin/timing/{task_id}` and the gdpr erase routes.
- **G5 evidence.** The regex defect is real: `/health` with nothing after it never matches. But
  `opentr.sh` is **not scanned at all**. `_CALLER_TREES` covers scripts, backend/scripts,
  frontend/scripts, .github, monitoring and nginx, plus the root `docker-compose*.yml` and docs-site.
  So the G5 fix alone would not credit `/health` from `opentr.sh:3134`. `/metrics` is G7, because it is
  not in OpenAPI and so is not even a root.
- **New guard defects for BE-7.**
  - **G10.** A docs-site path written without its `/api` prefix (`POST /search/repair-indices`,
    `GET /embeddings/migration/status`) never matches, because the token needs `/(api|health|scim)/`.
    That is why the audit marked two documented routes as "none".
  - **G11.** The repo-root launchers `opentr.sh` and `opentranscribe.sh` are not caller sources.
- **G4.** The behaviour is documented in the guard's own docstring ("A base constant defined more than
  once in a file … stands for each value", `check_usage.py:144-146`). The false credit is confirmed
  (`asrSettings.ts:386` and `:674` define `BASE_PATH` twice; `:485` is `${this.BASE_PATH}/all`).
  Treat it as a deliberate design that produces false credits, not as an oversight.

##### 1.7 Table C handoff: "deleting the A1 routes would orphan 4 tasks" is wrong

Only `finalize_v4_migration` has its sole dispatcher (`embedding_migration.py:304`) in an A1 *delete* row.
The others:
- `search.chunk_rebuild_rollback` (`search_rebuild.py:176`) is an A1 "wire" row;
- `ai.extract_topics_batch` (`topics.py:149`) and `recovery.media_duration_backfill`
  (`admin_maintenance.py:207`) are A2 "keep" rows.

The correct count is 1. It is 2 only if the rebuild-rollback route is later deleted instead of wired.

##### 1.8 Minor line or count slips (each claim stands)

- A3 says "all 16" SCIM routes. There are 17.
- `imports.ingest_transcript` is passed at `imports.py:144`, not :142.
- B2 (tests) cites HLS init at `test_playback_session_api.py:407`. The test at :405-406 requests
  `main.m3u8` and `seg/3.m4s`; `init.mp4` is at :477 and :575.
- The B7 grep on `benchmark_timing` is right. Note that the code comment at `upload.py:518` says
  "3x128KiB", while `imohash_service.py:49` has `SAMPLE_SIZE = 16 * 1024`. The audit's 3 x 16 KiB is
  correct and the in-code comment is stale (BE-8b).

---

#### 2. Confirmed (reproduced)

##### Task 1

| # | Independent check | verified |
|---|---|---|
| B1 | `files/__init__.py:170` calls `redis_cache.invalidate_user_files(user_id)` bare inside `async def upload_media_file`. My AST sweep over every async def in `app/api`, `app/auth`, `app/services`, `app/utils`, `app/middleware` and `app/core` flags exactly this call. LIVE, with the corrections in 1.2. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B2 | `llm_model_discovery.py:63, 285` → `llm_endpoint_safety.py:78` → `url_validation.py:329` → `:219 socket.getaddrinfo`. Both handlers are `async def`. `base_url` is a free query parameter for `get_current_active_user`. LIVE. The fix is corrected in 1.3. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B3 | `llm_local_endpoints.py:142` is inside `async def _probe_local_endpoint`, gathered at :189. The route is spliced in unconditionally (`llm_settings.py:490-499`), and the SPA calls it (`llmSettings.ts:96`). LIVE. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B4 | `auth_config_connection_tests.py:354` → `is_safe_url` → `resolve_public_addresses` → getaddrinfo, inside `async def _test_oidc_connection`, awaited at :75. LIVE, admin-only. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B5 | `service.py:410` `on_teardown()` → `messages.py:470-476 _release_once` → `limits.py:235-238` two `zrem`. On the loop. LIVE. See 1.1 for the larger sibling. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B6 | `oidc/discovery.py:80`, inside `async def _fetch_json`. Only successes are cached (:118-119), so an IdP outage re-resolves on every login. LATENT (OIDC enabled). The fix is fine: tests patch `oidc_discovery.resolve_pinned_target` (test_oidc_discovery.py:123,168), and a `partial` built at call time still picks up the patch. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B7 | `benchmark_timing.mark` → `get_redis().pipeline().execute()` (`benchmark_timing.py:84-96`), gated by `ENABLE_BENCHMARK_TIMING` (default False). Call sites `upload.py:436…607`, and `prepare_upload.py:310-311` inside the async handler body. LATENT. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| B8 | `upload.py:526-528` runs inline in `async def process_file_upload` (:402). It reads 3 x 16 KiB (`imohash_service.py:49-50`), or the whole file when it is under 128 KiB. LATENT, minor. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| slowapi note | `rate_limit.py:189-218`: 2 s socket and connect timeouts, plus `in_memory_fallback_enabled=True`. NOT A DEFECT, agreed. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| per-handler "clean" rows | The AST sweep (`r2_async_calls.py`) over imports, avatar, summarization, llm_status, summary_status, saml, oidc, sessions, playback, health and websockets leaves only header/cookie reads, HMAC, JWT decode, `JSONResponse` construction and in-memory admission checks. `setup_redis` builds a lazy `redis.asyncio` pool (`websockets.py:371-375`). I agree with every "clean" row. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| sync-def routers | SCIM, metrics and alertmanager: not in the 31-route async list. Agreed. | confirmed (path:line refs and named symbols re-resolved at HEAD) |

FastAPI rule check: the "Concurrency and async / await" page says an `async def` path operation runs on the
event loop and a `def` one runs in the threadpool. Sync calls inside async functions must be offloaded
(`run_in_threadpool` / `anyio.to_thread.run_sync`). Every prescribed offload follows that pattern. B5 and
B9 must use `run_in_chat_thread`, which is the package rule, not the default limiter. The audit already
says this for B5.

##### Task 2

These verdicts were spot-checked against the code and the frontend callers (12 rows):
- `oidc/callback`, `oidc/login`, `logout`, `logout/all`, `mfa/disable`, `GET /api/speakers`, `/health/ready`;
- `stream-url`, `management/stuck`, `cleanup-orphaned`, `youtube/quota`, `retry`.

**Would adding a response_model change bodies and break the frontend? No, for all 15 NEEDS rows.**
- **Seven of them return a `JSONResponse`.** These are oidc login/callback (`oidc.py:128, :390`), logout,
  logout/all, mfa/disable, speakers, and the 503 branch of `/health/ready`. FastAPI does not validate or
  filter a returned `Response`, so the model would only document the body. It would also drift unless
  the cookie-on-injected-response refactor the audit proposes is done.
- **`Token` (`schemas/user.py:206-210`) matches the callback keys exactly.**
- **dict-returning rows:**
  - `stream-url` omits `delivery`/`mime` in the thumbnail branch (`single_file.py:302-305, 318-324`).
    A model with `None` defaults would emit `null` there. The frontend already tolerates that
    (`fileDetail/mediaStream.ts:76` `info?.delivery ?? 'progressive'`; `mediaUrl.ts:223-224`
    `data.mime ?? null`), so nothing breaks.
  - `retry` needs `task_id: str | None`, as the audit says.
  - `stuck`, `cleanup-orphaned`, `quota`, `cancel`, `force` and `recover` have no SPA caller.
- "No `MessageResponse` in schemas/": confirmed (`rg "class \w*Message\w*Response" app/schemas` gives
  0 hits).
- The 81 vs 82 reconciliation (the `/suggestions` 204): reproduced.

##### Task 3

These A1 rows were confirmed by `rg` over `frontend/src` (excluding generated and test files),
`docs-site/docs`, `scripts/`, `opentr.sh`, `opentranscribe.sh`, `docs/` and `backend/app`:
- files: subtitles, subtitles/validate, supported-formats (the frontend hits are CSS class names and the
  docs hits are anchor links), the 4 waveform routes, youtube/quota (repo doc only), info, status-detail
  (`LLMBedrockFields.svelte:96` is a CSS class), cancel, retry (the SPA uses `/my-files/{id}/retry`,
  `UserFileStatus.svelte:241`), management/stuck (perf driver only);
- search and speakers: rebuild cancel/rollback/finish, cleanup-orphaned-embeddings, cross-media x2,
  speaker-clusters/stats, assign-profile (backend-internal mentions only);
- tags and admin: tags/unused, tags/cleanup, fix-file, admin/stats, auth-config/status,
  admin/settings/media-sources (the SPA uses `/user-settings/media-sources`, `mediaSourcesApi.ts:49-74`),
  profile-embeddings/repair, imohash-recompute;
- the rest: by-content-type, asr-settings/local-models, auto-label and apply (the SPA only uses
  `/user-settings/auto-label`), llm-settings/status (`chat/+page.svelte:86` is a comment saying
  "not /llm-settings/status"), custom-vocabulary export/all, `DELETE /files/{uuid}/suggestions` (the
  frontend's `suggestions.ts` only GETs).

That is more than 20 rows.

Other Task 3 claims:
- **External protocols.** SCIM, SAML acs/sls, flower-authz, alertmanager (`main.py:482`) and HLS release
  (`lib/player/hlsRelease.ts:23`). There is no MCP router in `main.py`/`router.py`.
- **G2, G3, G6, G7, G8, G9 reproduced:**
  - G2: `/api/tasks/recover-stuck-tasks` and `/api/admin/users/search` credit param routes;
  - G3: `_Named.matches` ignores the HTTP method;
  - G6: `audit-route-coverage.py` strings credit SCIM `{id}` and fix-file;
  - G7: `endpoints()` reads only openapi.json;
  - G8: the HLS, cache, restriction and licence tests use `f"{base}/…"` or route tables;
  - G9: 89 xfails vs 54 findings.
- **Support-access xfails are stale.** `supportAccess.ts:141-148, 185, 202` calls them through `TENANT_BASE`.
- **Table B1 live gaps.** These have no request-issuing test: did-you-mean (only the integration test of
  the service), `locked-accounts/{id}/reset` (no test issues `…/reset` on that path),
  `data-integrity/counts` (listed only in `compliance_audit_routes.py:355` as `NOT_AUDITED`, never
  requested) and fix-inconsistent-files.
- **Table C rows read in full.**
  - media-duration-backfill (`admin_maintenance.py:205-207`), rollback (`search_rebuild.py:170-183`)
    and finalize (`embedding_migration.py:273-310`) are dispatch-only.
  - recluster (`speaker_clusters.py:127-155`) also pushes one "Queued" notification. That is still
    dispatch-only in substance.

##### Task 4

- **The 11 parameters**, the `custom_vocabulary` term_id PK with no uuid column, and the AuthConfig `id`
  fields (`schemas/auth_config.py:51,66`): confirmed.
- **ASR `_config_to_dict`** (`asr_config_state.py:74-77`) emits `id` and `user_id`. `shared_configs`
  (`asr_settings.py:121-125`) hands other users' configs to the caller. Confirmed.
- **The frontend types these fields.** `lib/api/asrSettings.ts:123,125` (`id: number`,
  `user_id: number`) and :412 (`active_config_id`). Dropping them is a frontend change (FE + BE-10), not a
  backend-only edit.
- **Search `file_id`** (`search_helpers.py:69-70`, `SearchHit.file_id: int`): confirmed. The frontend
  types it (`stores/search.ts:25,59`); its only reader is a test fixture (`searchTestFixtures.ts:27`).
  The route has no explicit `response_model`; it returns a dict, so nothing filters it.
- **Other int ids on the wire:** `llm_status.py:52,64,117` (`user_id`), `search_reindex.py:294`,
  `admin_timing.py:38-44` (dumps every column), `tasks.py:148` (`task_{file.id}`) and
  `audit_query.py:191` with `audit_export.py` fields. All confirmed.
- **`summary_status.py:111` is internal only:** the wire uses `file_uuid` at :84. Confirmed.
- **`Citation.id` is NOT a database key. CONFIRMED NOT A DEFECT.**
  - `citations.py:316`: `[build_citation(i, chunk) for i, chunk in enumerate(chunks, start=1)]`;
  - `:197` `"id": index`; `:263, :271` `"id": citation_id`, taken from `Overview.cited_entries`
    (the `[n]` marker).
  - `rg 'Citation\(|"id":' app/services/chat app/api/endpoints/chat` finds no other constructor.
- **My own sweep** (`rg '"(id|\w+_id)":\s*[A-Za-z_][\w.]*\.(id|\w+_id)\b' app/api`) found no
  wire leak the audit missed. The extra hits are filter kwargs (`media_collections_membership.py:372`),
  Celery ids, internal kwargs or OpenSearch query bodies.

---

#### 3. UNVERIFIED

- **Worst-case loop stall** for B2, B3, B4, B6 and the B9 DNS step against a slow or unreachable
  resolver. I measured nothing, and neither did the audit.
- **External callers of `cleanup-orphaned`.** "Operator runbooks and cron jobs" is a claim in the code
  with no artefact in the repo.
- **Whether the audit outbox recorder (`services/audit_spool`) is installed in the API process.** If it is
  not, `_audit_message` on the loop is a sync OpenSearch `index` call rather than a DB INSERT. Either way
  it is blocking I/O.
- **Task 2 media types.** I did not run the HLS relay, so the actual Content-Types are unverified (same
  as the audit).
- **Table C "only job" for the rows I did not read:** backup, mirror, directory-sync, retention, watch
  scan, recovery routes, reembed, speaker-attr start, storage sweep and data-integrity.
- **Whether `/api/admin/auth-config` consumers in the frontend key rows on the integer `id`.** No keyed
  `#each` was found, but the search was narrow.

---

### R3: concept sweep

Tree `/mnt/nvm/repos/transcribe-app/.claude/worktrees/be-1` @ `317e394d8` (clean apart from 3 untracked
inventory files under `docs/design/repo-hardening/inventory/`, not touched). Paths are relative to
`backend/` unless stated. Every "executed" result below was run by me with
(a BE-1 scratch script, not kept) (TESTING=True, scratch dirs, no DB,
no Redis, no docker). Nothing in any checkout was edited.

Scope reviewed: the 8 priority main-section items plus the security rows (reported to the owner privately). Not re-reviewed: §2
collection-term cap, §5 duration/byte/truncation/media-type rows, §7 digest row, §11 rows other than
`hold_guard`, §8–§10 negatives (only spot-checked where they touched a priority item).

Tally (main section, priority items): 0 refuted outright, 6 corrected (severity, scope or the
prescribed fix), 2 confirmed as written.

---

#### 1. Refuted or corrected

| # | Audit item | What is wrong | Evidence | Correction | verified |
|---|---|---|---|---|---|
| C1 | §5 `utils/time_format.py:83` `format_timestamp_with_tenths`: the prescribed fix | The defect is real (see confirmed K2), but **the prescribed fix breaks a pinned test.** "Round to integer tenths first (`total = round(seconds*10)`)" turns `3599.95` into `1:00:00.0`, and `tests/unit/test_formatting_service_duration.py:46` asserts `format_duration_with_millis(3599.95) == "59:59.9"`. | Executed the proposed arithmetic against every pinned value in that test: `round` fails on 3599.95 (`'1:00:00.0'` vs `'59:59.9'`). Truncating to tenths (`int(seconds*10 + 1e-9)`, then divmod 36000/600/10) passes all six pins and gives `59.96 -> 0:59.9`, `119.97 -> 1:59.9`, `3599.97 -> 59:59.9`. | Truncate to whole tenths, do not round. This also matches `format_timestamp_simple`, which truncates (`int(remaining_seconds)`), so the view stamp and the edit stamp keep agreeing (`test_the_view_path_and_the_edit_path_agree_past_one_hour`). Add a regression test for `59.96 -> "0:59.9"`. Owner BE-7. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| C2 | §6 export filename base: "LIVE DEFECT (live recordings with a dot in the title)" | **Too narrow: the summary export also cuts ordinary uploads.** Upload sets `title = Path(original_filename).stem` (`api/endpoints/files/upload.py:146`), so `Standup 10.30.mp3` gets the title `Standup 10.30`. `summarization.py:457-458` cuts `title or filename` at its last dot, giving `Standup 10-summary.md` for a non-live upload. The audit also **missed a 4th inline copy**: the bulk subtitle export `api/endpoints/files/subtitles.py:347-348`, and a 5th variant at `files/transcript_export.py:96` (the markdown front-matter title fallback, used only when `title` is NULL). | Executed: `upload summary: Standup 10-summary.md`, `transcript: Standup 10.30.txt`, `live transcript: Standup 10.txt`, `download_base_name('Standup 10.30', live=True) -> 'Standup 10.30'`, `download_base_name(<upload title>, live=False) -> 'Standup 10'`. | **The prescribed fix is wrong for the summary site.** `download_base_name(title or filename, live=...)` with `live=False` still cuts a title. Fix: the summary name is built from `download_base_name(media_file.filename, live=bool(media_file.live))` like the other two (or from `title` used verbatim, never cut). Route `subtitles.py:348` through `download_base_name` as well. No pinned test breaks: `tests/api/test_export_content_disposition.py` uses dot-free stems (`filename=f"{stem}.wav"`, `title=stem`). Owner BE-7. | confirmed (fixed on phase-0 by 73cdcc589) |
| C3 | §11 `services/hold_guard.py:129` `_IN_FLIGHT_STATUSES`: the consequence and the fix | **The stated consequence is wrong.** The audit says a held file in QUEUED or DOWNLOADING has "the background stages of that first run (summary, topics, speaker id) skipped, leaving a half-processed file". Those stages run after `apply_processing_status(media_file, FileStatus.COMPLETED)` (`tasks/transcription/storage.py:228`), so at check time the status is `completed`, which is frozen whatever the in-flight set holds. Skipping them is the **documented design**: `tasks/hold_skip.py:1-7` says "anything dispatched afterwards (a summary, topics, a voice match, an auto-label, a rescan) is a separate write and is skipped". The two-set divergence only changes the answer for a frozen check that runs **while** the file is QUEUED or DOWNLOADING (`auto_label_service.py:171,492`, `redaction_task.py:172` only on a re-run, `tag_files`). There it skips work, which is the conservative direction for a hold, and a QUEUED file has no transcript to label yet. **The fix is also wrong.** `service_token_queries.IN_FLIGHT_STATUSES` answers a different question ("the file still holds a worker slot") and includes CANCELLING. Importing it would make a held, cancelling file unfrozen. | `sed -n 335-345 services/hold_guard.py`; `rg -n "is_frozen\|frozen_states\|file_is_frozen" app` (8 call sites); `service_token_queries.py:28-35` docstring "Statuses a submitted file holds until it stops using a worker slot." | Reclassify from LATENT to a minor divergence with no demonstrated effect. If it is changed, add `FileStatus.QUEUED`/`DOWNLOADING` to the hold set using `FileStatus` values, without CANCELLING, and keep the two sets separate with a comment on what each one means. `tests/unit/test_hold_freeze_tasks.py:87-91` pins pending/processing as not frozen; adding queued does not break it. Owner BE-7. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| C4 | §4 file retry delays: the evidence and the fix | (a) "AUTH_OR_RATE_LIMIT → 3,600 … 39,600 s": values past `retry_count` 1 cannot be reached, because `should_retry` caps AUTH at `retry_count < 2` (`utils/error_classification.py:211-212`). Only 3600 and 10800 are used. (b) "OOM sweep … **uncapped**": in the default config it is capped by `system_settings_service.should_retry_file` (`task_recovery_retry.py:316`; default `transcription.max_retries` = 3, so 600/1200/2400 s). It is uncapped only when an admin sets `max_retries = 0` ("0 = unlimited"). (c) The `task_recovery_retry.py:369` log is not "a third figure". It is the same `2**n * 10 min` formula with the constant written inline. (d) **The prescribed fix regresses deliberate behaviour and breaks tests.** Moving the sweep to `transient_retry_delay` would give AUTH_OR_RATE_LIMIT (not in `_BACKOFF_SECONDS`, so `(15, 240)`) an 8-15 s backoff, replacing the deliberate 1 h / 3 h YouTube throttling backoff ("Very long backoff for auth/rate limit", `:229`). It would also break `tests/test_error_classification.py:163-181`, which pins `get_retry_delay` values (3600, 10800, 30/60/120/300). A jittered value compared against `time_since_failure` on every sweep tick would also make eligibility flap. | `rg -n "get_retry_delay\|transient_retry_delay" app` (2 sweep callers and 1 inline caller); `get_setting_int(db, "transcription.max_retries", 3)`. | Keep the divergence finding, with corrected evidence. Fix: one table of per-category `(base, ceiling)` in `utils/error_classification`, keeping AUTH_OR_RATE_LIMIT at hours. Both functions read it. The sweep keeps a deterministic delay and the inline path keeps jitter. Clamp the OOM sweep by the same ceiling. Replace the inline `* 10` in the log with `OOM_BACKOFF_BASE_MINUTES`. Owner BE-7, with JOB-1 for `core/task_config.py:160`. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| C5 | §4 three Retry-After parsers: the fix | Divergence confirmed (K5), but **"one parser: urllib3 `Retry().parse_retry_after`" breaks two pinned ASR tests and overturns a documented decision.** urllib3 2.8.0 raises `InvalidHeader` on `'1.5'`, and `tests/unit/test_asr_error_taxonomy.py:138-141` pins `"2.5" -> 2.5`. `:143-150` pins the HTTP-date form `-> None`, with the docstring at `services/asr/errors.py:110-114` giving the reason ("intentionally not"). | Executed (urllib3 2.8.0): `'1.5'`: stream None, asr 1.5, urllib3 InvalidHeader. HTTP-date +120 s: 119.66 / None / 119.66. `'99999999'`: 99999999 / 99999999 / 21600. `'٣'`: 3.0 / 3.0 / InvalidHeader. `'-1'`: None / None / InvalidHeader. | One wrapper in `utils/` that accepts decimal seconds (ASCII digits only, so `str.isdigit` accepting `'٣'` is fixed too) and, optionally, the HTTP-date form, with a cap the caller passes in. Changing the ASR HTTP-date behaviour is an owner decision; the two pinned tests must be rewritten in the same change. Owner BE-7 + owner. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| C6 | §3 search filter argument list: factual details | Small inaccuracies that a BE-7 implementer would trip on. (a) `_build_filters` has **7** call sites, not 6. `services/search/facets.py:194` is missing from the table. (b) `retrieve_chunks` (`chunk_retrieval.py:425`) passes `speakers` and then **three** positional `None`s. Only `retrieve_digests` (`:581`) passes four. (c) `count_matches` derives `include_quarantined=is_admin or bool(file_uuid)` at `hybrid_search_service.py:605`, not `:585` (`:585` is where the call starts). (d) Name twin: `services/search/query_syntax.py:285` defines a **different** `_build_filters(values)` (operator parse, returns `SyntaxFilters`), called at `:169`. Rename it while introducing the filter object, so nobody greps it into the wrong refactor. (e) `infile_paging.py:117` always passes `include_quarantined=True`. That is a scope decision the object must keep. | `rg -n "_build_filters\(" app` (8 lines: 7 calls of the service function, 1 of the twin). | Apply (a)-(e) to the BE-7 brief. The 13-field `SearchFilterParams` claim (`api/endpoints/search_params.py:30-46`; 14 including `collection_uuid`) is correct. Owner BE-7. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| C7 | §3 chat hidden-file filtering: the fix | Divergence confirmed (K6), but the fix as written leaves out two things it must also do. (1) `services/chat/retrieval_cache.cache_key` (`:132`) sits directly in front of `retrieve_chunks`/`retrieve_digests` and does not key on the hidden set. Today that is safe because the hidden drop runs after the cache. Once exclusion moves into the query, a hide or unhide inside the cache TTL serves stale hits unless a digest of the hidden set goes into the key. (2) `tests/unit/test_hidden_media_chat.py:146-157` mocks `retrieve_context`, then asserts that the post-filter drops the hidden hit and sets `meta["chunks_dropped_hidden"] == 1`. Deleting the post-filter fails that test, and the meta counter loses its source. | `sed -n 132-162 services/chat/retrieval_cache.py`; `sed -n 105-157 tests/unit/test_hidden_media_chat.py`. | Fix = carry `exclude_file_uuids` into both retrieval calls, add the hidden-set digest to `cache_key`, and rewrite the two tests (or keep the post-filter as a cheap belt-and-braces check and drop only the evidence loss). Owner BE-7. | confirmed (fix lane d518fa243 on phase-0 removed the post-filter; cache\_key caveat still to check by that lane) |
| C8 | §6 email case: the prescribed fix location | The defect is confirmed (K1). Putting "a `UserBase` field validator" on `UserBase` is wrong. `UserInDB(UserBase, ...)` and `User(UserInDB)` are **response** schemas (`schemas/user.py:146,194`). A validator on `UserBase.email` is inherited by them and would lower-case the displayed email of federated rows that are deliberately stored as-is (`schemas/user.py:149-161` explains why `UserInDB.email` is `str`). Changing `get_user_by_email` to case-insensitive breaks `tests/unit/test_user_queries.py:34-38`, which pins "`get_user_by_email(shouted) is None`". `db/lookup_indexes.py:18-20` records "two stored cases of one address are a data question for an administrator", which is a documented reason the lower index is not unique. Making it unique needs the collision report first, as the audit says. | `rg -n "^class \|EmailStr" app/schemas/user.py`; `sed -n 30-40 tests/unit/test_user_queries.py`. | Normalise in `UserCreate` and `UserUpdate` (the write schemas) and at every write site that bypasses them (OIDC/SAML/LDAP/PKI/SCIM provisioning, invitations). Point the exact-match lookups used for login and duplicate checks at `get_user_by_lower_email`, and update `test_user_queries.py` deliberately. The data migration and the unique index stay owner decisions. Owner BE-7 + owner. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| C9 | §6 language filter: scope of the fix | The defect is confirmed (K3). Two caveats. (1) `tests/unit/test_query_syntax.py:54-60` pins `lang:en-US -> "en-us"`, so the fix must update that test. (2) `normalize_language("xx")` returns `None`. Swapping `_parse_language` to `normalize_language` naively would silently drop an unknown `lang:` operator and widen the results. It must still raise `KEY_INVALID_LANGUAGE` on `None`. `lang:EN` is already lower-cased by `_parse_language`. Only the REST `?language=EN` parameter reaches OpenSearch unnormalised, and the SPA sends facet values (stored bare codes), so the REST half is reachable only by API clients. | Executed `_parse_language` vs `normalize_language`: `en-US -> 'en-us'/'en'`, `english -> 'english'/'en'`, `EN -> 'en'/'en'`, `pt-BR -> 'pt-br'/'pt'`, `xx -> 'xx'/None`. | As the audit says, plus: raise on `None`, and update the pinned test. Owner BE-7. | confirmed (path:line refs and named symbols re-resolved at HEAD) |

#### 2. Confirmed (my own reproduction)

| # | Item | Class (mine) | Reproduction and evidence | verified |
|---|---|---|---|---|
| K1 | §6 mixed-case email cannot log in (`api/endpoints/auth/registration.py:137` stores `user_in.email`; `core/security.py:380-381` and `auth/direct_auth.py:227` lower-case the input, then `WHERE email = :email` / `User.email == email`) | **LIVE DEFECT**, default config, local auth | `UserCreate(email="Bob.Smith@Example.COM", ...)` → `'Bob.Smith@example.com'` (executed; email-validator lower-cases the domain only). No `@validates`, event listener, CHECK or trigger on `user.email` (`rg -n "validates\|listens_for" app/models/user.py` → none). The SPA sends the typed value as-is (`frontend/src/routes/register/+page.svelte:45,96`, `<input type="email">`, no `toLowerCase`), and **immediately auto-logs-in with the same string** (`:100 login(email, password)`), so a user who registers `John.Smith@corp.com` fails the auto-login straight after registering. The existing test `tests/api/endpoints/test_auth_comprehensive.py:79-93` passes only because fixture emails are already lower case (it uppercases a lower-case stored email). Fix: see C8. | confirmed (fixed on phase-0 by 40ce70b44) |
| K2 | §5 `format_timestamp_with_tenths` renders `n:60.0` | **LIVE DEFECT**, default config | Executed: `[f(v) for v in (59.94, 59.95, 59.96, 119.97, 3599.97, 3659.99)]` → `['0:59.9', '0:60.0', '0:60.0', '1:60.0', '59:60.0', '1:00:60.0']`. Reaches the UI: `formatting_service.py:286-291` → `formatted_timestamp`/`display_timestamp` → `frontend/src/components/transcript/TranscriptSegmentList.svelte:477,519` renders `segment.display_timestamp` first. Engine segment times carry millisecond precision, so any segment starting in `[x:59.95, x+1:00)` shows it. Fix: C1. | confirmed (fixed on phase-0 by f4712f8cc) |
| K3 | §6 language filter values not normalised | **LIVE DEFECT** (minor: zero results) | `filters.py:145` `{"term": {"language": language}}` against `index_schema.py:305` `"language": {"type": "keyword"}` (no normalizer). Stored values are bare codes: `tasks/transcription/storage.py:210` `media_file.language = normalize_language(language)`, and `asr/types.py:91`. Executed parser comparison in C9. Validator disagreement executed: `user_settings_transcription_validators._validate_source_language("EN")` raises `HTTPException`; `ReprocessRequest.validate_language("EN")` → `'en'`. | confirmed (fixed on phase-0 by ea99021cf) |
| K4 | §6 export file names cut at the last dot | **LIVE DEFECT**, wider than stated (C2) | Executed in C2. | confirmed (fixed on phase-0 by 73cdcc589) |
| K5 | §4 three Retry-After parsers diverge | LATENT | Executed in C5. All of the audit's outputs reproduced exactly (`1.5`, HTTP-date, `99999999` → 21600, `'٣'`). | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| K6 | §3 chat drops hidden files after top-k; search excludes them in the query | LATENT (less evidence per turn) | `services/chat/context_prep.py:371-375` post-filters `result.chunks`/`digests`. `chunk_retrieval.py:425-433` and `:581-589` build filters with no `exclude_file_uuids`. Search excludes them in the query via `services/search/hidden_exclusion.exclude_files_clauses`. Unscoped turns only (`context_resolver.unscoped_hidden_file_uuids` returns an empty set when `file_uuids` is not None). The size of the loss was not measured. | confirmed (fixed on phase-0 by d518fa243) |
| K7 | §11 two in-flight sets exist and differ | Divergence confirmed; consequence corrected in C3 | `hold_guard.py:129` `{"pending","processing"}` vs `service_token_queries.py:29-35` (5 statuses). | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| K8 | §4 three retry-delay schedules exist | Divergence confirmed; evidence and fix corrected in C4 | `get_retry_delay` is used by the sweep (`task_detection_errors.py:237`) and stuck recovery (`task_recovery_stuck.py:286`); `transient_retry_delay` inline (`transcription_retry.py:319`); OOM sweep formula (`task_detection_errors.py:166`). A file reaches ERROR with `GPU_OOM` only from paths that write `retry_category` directly (`tasks/rediarize_task.py:550`, `tasks/transcription/dispatch.py:83`). The main pipeline's transient path retries inline and ends as `RETRIES_EXHAUSTED`, so the OOM sweep is mostly a rediarize and legacy-row path. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| K9 | §3 `SearchFilterParams` is unpacked into kwargs before the services | Confirmed | `api/endpoints/search_params.py:30-46` (dataclass) and `:134` (`"language": params.language` inside the kwargs dict). | confirmed (path:line refs and named symbols re-resolved at HEAD) |

#### 3. UNVERIFIED

- The chat evidence loss from the hidden-file post-filter (K6): no measurement possible without OpenSearch.
- K1 end-to-end (a real login with a mixed-case stored address): shown from executed normalisation, the quoted queries and the SPA's auto-login call. No DB login was run.
- The OOM-sweep reachability claim in K8 ("mostly rediarize and legacy rows") comes from an `rg` of `error_category =` writers, not from a run.
- Not re-reviewed (listed so nobody reads silence as agreement): §2 `MAX_VISIBLE_COLLECTION_TERMS`, §5 duration/byte/truncation/media-type rows, §7 digest row, the §11 rows other than `hold_guard`, `speaker_match_notify` cross-loop.

#### Negative results I re-derived

- "Choke-point calls omitting the tenant argument: file/collection 0/55, `get_collection_permission` 5/5": **reproduced** with my own AST walk over `app/` (counts: `get_file_by_uuid_with_permission` 39, `get_accessible_file_ids_subquery` 9, `get_collection_by_uuid_with_permission` 7, all passing `organization_id=`; `get_collection_permission` 5/5 omitting it, at `uuid_helpers.py:435,502`, `media_collections.py:174,273`, `media_collections_shares.py:138`). Note that the walk includes `app/tasks/`.
- "Login paths both lower-case the input": reproduced (`core/security.py:380`, `auth/direct_auth.py:227`). The asymmetry is at write time only.

---

### R4: dead code and splits

Tree `.claude/worktrees/be-1` @ 317e394d8, read-only. All commands were run from the worktree root
unless a path says otherwise. Scratch: (a BE-1 scratch script, not kept) (`tops.py` lists top-level
bindings, `deps.py` checks a split map for coverage and cross-part edges, `*.json` are the maps as
D states them, `vulture_nowl.txt`, `stale.txt`, `fo_*.json`).

#### Headline counts, re-derived

| Claim | A/D says | Reproduced | Command | verified |
|---|---|---|---|---|
| Fail-open handlers raw / reasoned / reported | 56 / 29 (5 in tasks) / 27 | 56 / 29 (5) / 27, same 27 rows | `python3 ~/.claude/skills/fail-open-audit/scripts/audit-fail-open.py backend/app [--include-reasoned] --json` | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| Overload-swallow allowlist entries | 27 | **23** | `rg -v '^\s*#\|^\s*$' backend/tests/unit/overload_swallow_allowlist.txt \| wc -l` | confirmed (23 by the stated command) |
| BLE001 baseline | 2 | 2 | `cat scripts/guards/baselines/broad_except.txt` | confirmed (2) |
| Whitelist entries / stale | 89 / 28 | 89 / 28, same 28 names | vulture with the guard's args and `--exclude '*/engine_client/_gen/*,*/vulture_whitelist.py'`, then `comm -23` (the exclude is required: `scripts/` holds the whitelist file, so without it every name reads as used) | confirmed (89 / 28 same 28 names) |
| Dead schema classes | 24 | 24, each has 0 references outside `app/schemas/` (only `__init__` re-exports and same-file field types), none in the generated contract `frontend/src/lib/api/generated/openapi.d.ts` | `rg -n "\b$s\b" backend scripts .claude/skills \| rg -v '^backend/app/schemas/'` per name | confirmed (24 schema classes: rg -nw outside app/schemas shows none; TS homonyms in frontend are separate types) |
| Duplicate baseline files under backend/app | 20 | 20 (45 counted clones) | `rg 'backend/app/' scripts/guards/baselines/duplicates.txt` | confirmed (20 files, 45 clones) |
| Files over 700 lines / in tasks/ | 32 / 5 | 32 / 5 | D's own `git ls-files ... wc -l` pipeline | n/a: not rerun here |
| Importers of moved `models/media.py` classes | 95 app / 204 tests / 4 scripts | 94 + 1 relative (`models/__init__.py`) / 204 / 4 | AST scan of `ImportFrom` with module `app.models.media` | confirmed (AST: FileStatus 70 app + 1 relative; models.media importers per R4) |
| `FileStatus` via `app.models.media` | 71 / 70 / 3 | 70 + 1 relative / 70 / 3 | same | confirmed (70 app + 70 test + 3 script by AST) |

---

#### 1. Refuted or corrected

##### A (dead code, fail-open, duplicates)

| # | Item | What A says | Evidence | Correction | verified |
|---|---|---|---|---|---|
| A1 | `services/privacy/label_reindex.py:527` LIVE DEFECT: severity | Outage marks up to 5,000 files checked, "not re-checked until the cursor wraps the whole library" | The defect is real (see 2.1). But `detect_label_drift` resets the cursor to 0 whenever a page is shorter than asked (`label_reindex.py:600-602`), and the beat runs every 6 h (`core/celery_beat.py:72`). With 5,000 or fewer voiceprint-labelled files, a failed tick costs exactly one tick (6 h); in general it costs ceil(N/5000) ticks. The drift scan is the **safety net** for a deployment's ceiling resolver or consent hook changing its answer (`services/search/notes/speaker-label-in-index.md:45-50`, `docs/design/v060_downstream_changes.md:76-80`). The OSS default registers neither, so drift there should be about zero. | Keep LIVE DEFECT (reachable: maintenance calls it before any OpenSearch health check, `tasks/search_maintenance_task.py:398-400`), but say "backstop delayed by one or more 6 h ticks; harm needs a non-default resolver or hook". | confirmed (fixed on phase-0 by 28155c774) |
| A2 | Same: the prescribed fix | "Narrow to the client-absent case; on a query failure re-raise" | A missing `transcript_chunks_all` alias makes `search` raise `NotFoundError`, and `NotFoundError` subclasses `TransportError` (`opensearch_service/client.py:58-67` comment). A bare re-raise would fail the scan with a logged traceback every tick on a deployment whose chunk index is absent. | Catch `NotFoundError` first and return `{}` (no chunks, which is true). Re-raise only `CLUSTER_UNAVAILABLE_ERRORS`. The proof test (cursor unchanged when `indexed_labels` raises) needs `db_session`, so it is a wave run, not a lane check (`tests/unit/test_privacy_label_resync.py:428` already injects `indexed_labels`). | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A3 | `services/privacy/policy.py:544` `filter_shareable_profiles` | Fix: "return the requester-owned subset (or fix the docstring)" | The `except` wraps the only read that knows ownership (`policy.py:532-543`). When it fails, the function cannot tell which profiles are the requester's. | Only the docstring fix is possible. Fix both docstrings: `policy.py:526` and `permission_service.py:234-235` ("The caller's own profiles always stay" is false on this path). | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A4 | ASR schemas (`schemas/asr_settings.py:156-336`): fix "wire them as `response_model`" | Drop-in wiring | `get_providers` adds `downloaded` per local model (`asr_provider_catalog.py:88-93`) and `asr_provider_policy.visible_providers` adds `allowed_for_users` (`services/asr_provider_policy.py:166-171`). Neither field is in `ASRModelInfo`/`ASRProviderInfo`, so a `response_model` strips them. The frontend reads both (`frontend/src/lib/api/asrSettings.ts:295,361`), and `:637` defaults a missing `downloaded` to **true**: every local model would show as downloaded, with no error. `UserASRSettingsResponse` also puts `id`/`user_id` ints on the wire (BE-10). | Not drop-in. Either update the schemas to the real output first (add `downloaded`, `allowed_for_users`, drop int ids per BE-10) and pin it with a contract test, or delete them. Wiring as-is breaks the model picker silently. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A5 | Custom-vocabulary schemas: fix "wire the schemas, delete the hand-rolled checks" | Drop-in wiring | The route answers **400** for every validation failure and 10 assertions pin it (`backend/tests/api/test_custom_vocabulary.py:102,130,136,144,150,194,201,257,307,317`); pydantic answers 422. The schema has no category-length check (`_MAX_CATEGORY_LEN`) and `CustomVocabularyResponse` has no `updated_at`, which `_term_to_dict` returns (`custom_vocabulary.py:79-92`). | Wiring changes the status-code contract (tests and any client) and drops `updated_at`. That needs an owner decision on 400 vs 422 plus schema fixes first. | confirmed (fixed on phase-0 by 21bfc81e8) |
| A6 | Same row: "UNVERIFIED what the DB does with a non-bool `is_active`" | Unverified | Reproduced without a DB. SQLAlchemy 2.0.58's `Boolean` bind processor (venv): `'yes'` and `'false'` raise `TypeError: Not a boolean value`, `2` raises `ValueError`. The column is `nullable=False` (`models/custom_vocabulary.py:54`), so `null` fails as an IntegrityError. Create stores `body.get("is_active", True)` as-is (`custom_vocabulary.py:188`), so a bad type becomes a **500**. Update does `bool(body["is_active"])` (`:248`), so `"false"` silently stores **True**. | Upgrade to LIVE DEFECT (default config, any authenticated user): bad input gives a 500 on create and an inverted value on update. Fix with a typed request model (see A5 for the 400/422 decision). Owner BE-7. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A7 | `api/error_handlers.py` test-only builders: "delete and update that guard's list" | The guard enumerates builder names | `test_no_exception_echo_in_response.py:127-131` says the scanner "does not hardcode this list ... it matches any attribute access on an object literally named `ErrorHandler`". There is no list to update. | Deleting needs `tests/unit/test_error_handlers.py` and `test_l2_gf_error_handlers.py` (16 references) and three docs that show the deleted builders: `app/README.md:213-215`, `app/api/README.md:340-343`, `app/utils/README.md:165`. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A8 | `supports_vocabulary` deletion blast radius | 13 methods in `services/asr/` + whitelist | Also overridden in `backend/scripts/oracle_to_rttm.py:52` (a concrete `ASRProvider`) and 4 test stubs (`tests/unit/_asr_stubs.py:25`, `test_forced_language_reaches_asr.py:67`, `test_speaker_audio_session_lifetime.py:452`, `test_asr_diarization_adapter.py:495`). Removing the abstract method breaks nothing, but leaves 5 dead overrides. | Delete those overrides in the same commit. | corrected: 12 defs in services/asr (not 13), +1 backend/scripts/oracle\_to\_rttm.py:52 and 4 test stubs |
| A9 | `core/security.py:310` `needs_rehash_for_fips_v3` deletion | "delete with tests" | It is in the mutation-tested `security` module: `scripts/mutation-baselines.tsv:84` records 243 mutants, `tests/unit/test_security_survivor_mutants.py` exists for its 20 mutants, and `scripts/triage-mutants.py:97` cites it. | Add to the blast radius: re-measure the `security` mutation row (owner SCR-1 or the mutation lane), and delete the survivor-mutant tests and the triage comment. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A10 | `/api/files/{uuid}/retry`: "delete or wire" | Presented as a new finding | Already tracked: `scripts/guards/baselines/usage.txt:43` (`endpoint-no-caller`) and `tests/unit/test_route_has_a_caller.py:270` (`_SUPERSEDED_OR_DUPLICATE_REASON`). Deleting it touches about 9 test files and fixtures: `test_files_management.py` (8 calls), `test_retry_replays_request.py:72,96`, `test_content_hold_guards.py:358`, `test_file_mutation_permissions.py:86`, `integration/test_compliance_audit_rows.py:610`, `fixtures/compliance_audit_routes.py:243`, `fixtures/platform_access_matrix_tables.py:149,316`, plus the usage baseline. | Same verdict, but cite the existing ratchet and list the touched tests. A also **missed a fourth divergence**: `/my-files` applies the retry ceiling to admins too (`user_files.py:401-412`, no `is_admin` check), while `/files` and `/tasks/retry` exempt admins (`management.py:262`, `tasks_file_repair.py:169`). | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A11 | `models/password_reset.py` drift: "a mixin with `index=True` fixes both" | Both token models fixed by one mixin | `EmailVerificationToken.user_id` has `index=True`, which implies the name `ix_email_verification_token_user_id`, but its migration creates `idx_email_verification_token_user` (`alembic/versions/v377_harden_user_auth_invariants.py:161-162`). A shared mixin leaves that half drifted. A also missed a second drift in the same model: `token_hash unique=True, index=True` implies a unique index `ix_password_reset_token_token_hash`, but v290 makes a UNIQUE constraint plus a **non-unique** index of that name (`v290_add_password_reset_tokens.py:24,30-31`). | The `user_id` index drift is confirmed (2.4). Severity: one instance of a documented, ungated class. `tests/unit/test_schema_drift.py:8-20` says about 295 index diffs exist from `idx_`/`ix_` naming, and "type and index drift is reported ... but not gated". That also answers A's "UNVERIFIED whether the schema-drift check ignores it": it does, by design. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A12 | `utils/task_utils.py` / duplicate count: "jscpd 23 pairs" | 23 pairs | Not re-run. The 20-file baseline does match. | UNVERIFIED (section 3). | confirmed (20 files match the baseline; 23 pairs not re-run) |
| A13 | Minor doc omission | `db/keyset.py:297` `next_cursor`: "docstring example at keyset.py:15 too" | `backend/app/db/README.md:321` also documents `next_cursor`. | Add the README to the deletion. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| A14 | Minor | `services/embeddings/registry.py:124` `pick_url` delete | `self._cursor` and `self._lock` exist only for `pick_url` (`registry.py:129-130`). | Delete them with it, or they become dead state. | confirmed (path:line refs and named symbols re-resolved at HEAD) |

##### D (large-file splits)

| # | Item | What D says | Evidence | Correction | verified |
|---|---|---|---|---|---|
| D1 | `api/websockets.py` global trap | Only `redis_client` (rebound by `setup_redis`) | `manager` is also replaced by tests and is read by **two** new parts: `endpoint` (`websocket_endpoint`, `_serve_authenticated`) and `redis_bridge` (`_dispatch_notification`). Tests that swap it: `fixtures/ws_handshake.py:66`, `api/test_websocket_admission.py:69`, `unit/test_websocket_gpu_admin_only.py:18`, `unit/test_websocket_session_revocation_fanout.py:126`. With `from .connection_manager import manager` in both parts, those setattrs reach neither copy. `setup_redis` (2 setattrs) is read by `endpoint`. `_subscriber_task` is also rebound by `setup_redis` (`websockets.py:379,397`) and set by a test. | Add `manager` and `setup_redis` to rule 2: `endpoint` and `redis_bridge` read `connection_manager.manager` and `redis_bridge.setup_redis` through the module. Also patched and imported: `verify_token`, `token_service`, `session_scope`, `capability_enabled`. Their readers are all in `handshake` (`websockets.py:544,551,576,642,695`), so those tests repoint to `handshake`. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| D2 | websockets test-site count | "22 setattr sites in 14 files" | `rg -c 'setattr\((ws_module\|ws\|websockets)\b' backend/tests` gives **27 sites in 8 files**. 12 test files import the module object. | Correct the numbers. Attributes patched: `manager` 4, `redis_client` 3, `session_scope` 3, `verify_token` 3, `WS_SEND_TIMEOUT_S` 3, `capability_enabled` 2, `setup_redis` 2, and 1 each `redis_subscriber`, `_subscriber_task`, `token_service`, `_try_authenticate_token`. | confirmed (rg -c setattr((ws\_module or ws or websockets) over backend/tests = 27 sites in 8 files) |
| D3 | `services/minio_service.py` test touch points | "`minio_client` patched by 7 test files"; "test str 52" | Tests also patch the **module object**: `rg -l 'setattr\(\s*minio_service\s*,' backend/tests` gives 29 files. Counts: `minio_client` 14, `delete_file` 10, `object_exists_and_size` 7, `get_internal_presigned_url` 5, `delete_prefix` 4, `get_presigned_download_url` 3, `upload_file_tuned` 2, `range_read` 2, `get_takedown_client` 2, and 1 each `upload_file`, `remove_object_reported`, `open_object_stream` (for example `fixtures/fake_tagging_store.py:158-159`). `minio_client` alone is patched in **17** test files (string or setattr). App code also reads `minio_service.minio_client` as an attribute: `services/minio_bucket_admin.py:44`, `app/scripts/scale_dataset/media_objects.py:51`. | The rule-2 design (one patch point in `storage.client`) still works, but the repoint list is about 4x larger than D states. Rule 5's module-object warning applies to minio too, not only websockets. | confirmed (rg -l setattr(minio\_service, over backend/tests = 29 files) |
| D4 | minio dependency list | "`object_controls` → `client`" | `set_object_legal_hold` reads `STORAGE_UNAVAILABLE_ERRORS` (AST, `deps.py`). | `object_controls` → `client`, `errors`. Still no cycle. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| D5 | `auth/password_policy.py` split: test impact | Only the test-only wrapper is mentioned | Tests call the moved **methods on the singleton or an instance**: `test_password_policy_profiles.py:167,221-223,229` (`password_policy.is_password_expired/expiry_cutoff/get_days_until_expiration/min_age_remaining`), `test_v440_migration_consistency.py:104-107` (`PasswordPolicy().is_password_expired`, `.min_age_remaining`), `test_password_policy_controls.py:119` and `test_password_policy_profile_mutants.py:187` (`password_policy.check_password_history`). The module-function calls via `policy_module.` move too (about 20 sites in `test_password_policy_mutants.py`, `test_password_policy_controls.py`, `test_account_lifecycle.py`). | Every one of these must be rewritten. Converting methods to functions that read the singleton is behaviour-preserving: `PasswordPolicy` has no instance state, and tests patch properties at class level (`test_v440_migration_consistency.py:99-100`). | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| D6 | Same: the mutation side effect | "two wrapper mutants disappear, re-measure the baseline" | `scripts/run-mutation-tests.sh:127` mutates only `app/auth/password_policy.py`. Moving expiry/min-age into `password_aging.py` and the reuse check into `password_history.py` takes the code that `test_password_policy_mutants.py` was written to kill (expiry boundary, tz normalisation, `history_count <= 0`; `mutation-baselines.tsv:87`) **out of the mutated module**. | The mutation lane must add `password_aging` (and the new `password_history` function) to `MODULES`/`MODULE_TESTS` in `run-mutation-tests.sh`, or this security-critical module loses mutation coverage without anyone noticing. Hand to SCR-1 / the mutation lane together with the re-measure. | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| D7 | password_policy map wording | "Each merges with its same-named wrapper" | `min_age_remaining` pairs with `password_min_age_remaining`, and `expiry_cutoff` with `password_expiry_cutoff`. Those names differ. | Name the surviving function for each pair explicitly. App importers use the wrapper names (`users_self_service.py:31`, `admin_audit_logs.py:18`, `login_completion.py:28-29`). | confirmed (path:line refs and named symbols re-resolved at HEAD) |

---

#### 2. Confirmed (with my reproduction)

##### 2.1 Fail-open, A section 1

- **`label_reindex.py:527` is reachable and advances the cursor on an outage.** `indexed_speaker_labels`
  returns `{}` from `except Exception` (`:526-528`). `detect_label_drift` treats a missing uuid as "no
  chunks", skips it (`:588-590`) and persists the cursor (`:603`). Its caller swallows only exceptions
  (`search_maintenance_task.py:345-348`), and runs this arm before the OpenSearch reachability check
  (`:398-400` vs `:426-431`). `opensearch_client` resolves live through the package `__getattr__`
  (`opensearch_service/__init__.py:98-111`), so the `if not opensearch_client` branch is the genuine
  "disabled" case. No test pins `{}` on error (`rg -n indexed_speaker_labels backend`). Verdict:
  LIVE DEFECT, severity as corrected in A1, fix as corrected in A2.
- `tenant_limits.py:260/290/331/349`: the defaults are the `_community_*` resolvers (`:191-196`), and the
  `except` blocks catch only resolver failures. NOT A DEFECT in OSS, as A says.
- `task_cancellation.py:206` + `task_liveness.py:336`: `supersede_run` drops the boolean. LATENT confirmed.
- `filter_shareable_profiles`: the docstring mismatch is confirmed. Only the fix changes (A3).
- Every row's path and line matches the auditor's output exactly (27 rows).

##### 2.2 Dead code (2a)

All DEAD rows reproduced with untruncated `rg -n '\bNAME\b' backend scripts .claude/skills docs docs-site/docs frontend/src`:

- `utils/benchmark_timing.py:124 pipeline_task_id()`: every other hit is the kwarg or parameter; no `benchmark_timing.pipeline_task_id(` call.
- `ingest_artifacts/recorded_date_service.py:200 provenance_payload`: the only imports of the name are
  `search.model_switch`'s twin (`search_models.py:320`, `test_model_switch.py:43`). `schemas/media.py:216`
  imports `provenance_from_columns`, a different name.
- `search/tenant_move_db.py:81 live_space_keys`: checked through all four module aliases (`db`, `move_db`;
  `tenant_move.py:46`, `tenant_move_end.py:29`, `space_admin.py:37`, `tasks/tenant_move_task.py:35`). No
  `.live_space_keys(` call, and the test fake `FakeMoveDb` (`tests/unit/_tenant_move_world.py`) does not define it.
- `chat/language.py:278 resolve_text_field_preset_for_locale`: only its own docstring, a comment and the whitelist.
- 24 schema classes: no `schemas.X` attribute use, no `getattr`/`__all__` enumeration in tests
  (`rg -n 'getattr\(.*schemas|schemas\.__all__' backend scripts`), absent from the generated contract.
  The one test that inspects `app.schemas.summary` checks only that three other names are *absent*
  (`test_transcript_summaries_index_retired.py:148-153`), so deleting `ActionItem`/`MajorTopic` is safe.
  `SummaryData` uses `list[Any]`, not those classes. `test_chat_recurrence.py:41` mentions `ActionItem`
  in a docstring only.
- `ConnectionTestResponse` duplicate: the contract shows `app__schemas__llm_settings__ConnectionTestResponse` and `app__schemas__watch_source__...` (openapi.d.ts:28685,28703).

##### 2.3 Test-only (2b) and stale whitelist (2d)

- `next_cursor`, `uuid_to_id`, `describe_failure`, `pick_url`, `handle_not_found` + 4 builders,
  `provenance_timespan`, `publish_live_session_revocation`, `licence_acceptance_queries.page`: no
  production call (`uuid_to_id` hits are local dict names; `scripts/cleanup-test-data.py:67`
  `'describe_failure'` belongs to a different module's name list).
- `needs_rehash_for_fips_v3` is redundant, re-measured with the venv's passlib 1.7.4. A 29,000-round
  pbkdf2 hash gives `needs_update=True` and `verify_and_update` rehashes it under **both** the FIPS
  context and the standard context shapes (`security.py:220-243`). A only measured the FIPS one.
- `ChatWarningCode` LATENT: confirmed. `test_chat_sse_contract.py` checks enum vs TS (`:252`) and
  `error` frame codes tree-wide (`:263-320`), but never the `warning` frames' literal codes.
- 3 seams missing from `extension_surface.txt` (`clear_voiceprint_consent_hooks`, `register_protected_table`,
  `clear_hooks`): confirmed absent and test-only. `register_protected_table` is documented as an edition
  seam (`db/CLAUDE.md:225`), so add it to the surface rather than moving it.
- 28 stale whitelist entries: the identical set. Classification spot-checked: the 10 "no definition"
  names have 0 `def`/`class` in `backend scripts`. The 14 "caller landed" names have production calls
  (for example `tenant_move_end.py:118 db.flip`, `space_admin.py:97,122`,
  `tenant_move_db.py:61,71,92,109,144`, `space_overview.py:159,204`). Nothing pins the whitelist
  contents (`test_guard_vulture.py` reads only its tag structure).

##### 2.4 Twins, password reset index, duplicates

- Three retry routes: status sets, 429 window and `reset_retry_count` differences are confirmed as
  stated (`management.py:236-240,249`; `user_files.py:364,372-391`; `tasks_file_repair.py:159`).
  Frontend callers are confirmed (`UserFileStatus.svelte:241`, `AdminTaskHealthPanel.svelte:172`).
- `password_reset_token.user_id`: model has no index (`models/password_reset.py:22-24`). v290 creates
  `ix_password_reset_token_user_id` (`:32-33`), the released v0.6.1 schema has it (`:5851`), and no
  later revision drops it (`rg -n ix_password_reset_token alembic`).
- `auth/oidc/config.py` nested `_get`/`_get_bool`/`_get_int` give the same result as
  `DynamicAuthSettings.get/get_bool/get_int` (`core/auth_settings.py:82-158`), traced branch by branch.
- `gdpr_erasure_steps.py:261-269` / `user_deletion_service.py:193-199`: identical tag blocks, confirmed.

##### 2.5 D: symbol maps and cycles (AST: `tops.py` + `deps.py`, maps transcribed from D)

| File | Every top-level name exactly once | Cross-part edges (logger excluded) | Cycle | verified |
|---|---|---|---|---|
| `auth/password_policy.py` | yes (28 bindings: kept 22, aging 4 wrappers + 4 methods, history 1 + 1 method) | aging → policy singleton; history → policy (existing). `password_policy` imports only `password_blocklist`, `config`, `env`, `process_auth_settings`, and none of those import it back | none | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `api/websockets.py` | yes (31 names; uncovered/unknown/dup all empty) | endpoint→{connection_manager, handshake, redis_bridge}; redis_bridge→connection_manager (`manager`); handshake→none; connection_manager→none | none | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/minio_service.py` | yes (41 names + the `urllib3.disable_warnings` statement) | objects→{client, errors}; presigned→{client, errors, objects}; object_controls→{client, errors}; temp_audio→{client, errors, objects} | none | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `models/media.py` | yes (5 classes, 3 constants, 1 function, 1 statement) | Every relationship is a string, and no class body loads another of the four by name (AST). `MediaFile` needs `text` (CheckConstraints), `TranscriptSegment` needs `sa_text`, `Task` needs `text`, `Index`, `OwnerSinceMixin`, `TASK_ACTIVE_INDEX` | none | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/privacy/purge.py` | yes (35 names, incl. `RESIDUAL_KEYS` deleted) | purge→purge_scope; purge_report→purge_scope. `purge_pending`'s lazy uses (`TargetOutcome`, `OPENSEARCH`, `VOICEPRINTS`, `PurgeScope`, `audit_purge`, `read_record`, `write_record`; `purge_pending.py:161,210-248`) all land in purge_scope/purge_report. `measure.py` has no `app` imports | none; the purge↔purge_pending cycle goes away as D says | confirmed (path:line refs and named symbols re-resolved at HEAD) |
| `services/erasure_ledger_service.py` | yes (34 names) | ledger→ledger_journal (`_append_journal`, `_journal_backend`, `_file_journal_records`, `_object_journal_records`, `journal_path`); ledger_queries→none | none | confirmed (path:line refs and named symbols re-resolved at HEAD) |

- `models/media.py` keeps every table in the metadata: `models/__init__.py:36-41` imports all five names, and
  `alembic/env.py:50-68` builds `target_metadata` from `import app.models` (load-bearing, per its comment).
  Any `import app.models.<x>` runs the package `__init__` first. So a split metadata stays complete as long
  as `__init__` imports the new modules, which is D's instruction. No new module name collides with an
  existing one (`ls backend/app/models`).
- Logger placement is correct in every map: the parts that log (`purge_report`, `ledger`, the minio
  `objects`/`presigned`/`object_controls`, every websockets part) are exactly the ones D gives a `logger`.
- `RESIDUAL_KEYS` (purge.py:700) and `ProfileEmbeddingService.get_profile_embedding` (profile_embedding_service.py:702)
  are dead: 1 and 0 references respectively outside the definition. The `_rowcount` twins are identical
  apart from the docstring.

##### 2.6 D: LIVE DEFECT `api/endpoints/summarization.py:623`

Confirmed by reading the code; no stack run. `identify_speakers` checks
`is_llm_available(user_id=user_id, task=LLMTask.SUMMARY)`. `is_llm_available` passes `task` to
`LLMService.create_from_settings` (`services/llm_service.py:347`), which resolves the user's per-task
assignment (`llm_factory.py:94,405-420`). The task it dispatches resolves `SPEAKER_SUGGESTIONS`
(`tasks/speaker_identification_task.py:275,544`), and the bulk path checks `SPEAKER_SUGGESTIONS`
(`bulk_action_handlers.py:283`). `trigger_summarization` (`:126`) correctly uses `SUMMARY`. The one test
on this route mocks `is_llm_available` without asserting the `task` argument
(`test_auto_llm_optouts.py:211-224`), so the fix breaks no test. A cheap red test: patch
`is_llm_available` with an `AsyncMock` and assert `task=LLMTask.SPEAKER_SUGGESTIONS`; no DB needed for
the assertion, though the route fixture itself uses the DB. Class: LIVE DEFECT under a non-default
config, as D says.

---

#### 3. UNVERIFIED (not reproduced here)

- jscpd pair count (23) and the per-pair "same behaviour" verdicts in A section 3, apart from the
  oidc/saml helpers and the tag-delete block (checked).
- `content_audit` "12 call sites ignore the return value".
- `test_llm_connection` twin routes (A also left this unverified).
- D splits not assigned to this review: `auth/audit.py`, `chat/messages.py`, `summarization.py` (map),
  `file_cleanup_service.py`, `opensearch_service/client.py`, `redaction/service.py`,
  `profile_embedding_service.py` (beyond the `get_profile_embedding` dead method). No map coverage or
  cycle check was run on them.
- That any split actually imports. Like D, I checked AST name graphs, not a built tree. Each split
  commit still has to import `app.main` (`TESTING=True ...`) and collect the unit suite.
- The runtime outcome of a non-string `category` on `POST /api/custom-vocabulary` (Postgres
  assignment cast of int to varchar); needs a DB.

#### Negative results (checked, nothing wrong)

- None of the 24 dead schemas is reachable through `response_model`, `Body`, `model_validate`, a
  `schemas.X` attribute, `getattr`, a test enumerating `__all__`, or the generated contract.
- No hidden module-object caller of `tenant_move_db.live_space_keys` (four aliases checked).
- No name clash: `password_history.py` already defines `check_password_against_history`, not
  `check_password_history`.
- `PasswordPolicy` carries no instance state, so turning its methods into singleton-reading functions
  changes no behaviour.
- The `opensearch_client` rebind trap is already solved for the package import
  (`__getattr__` in `opensearch_service/__init__.py`), as D states.
