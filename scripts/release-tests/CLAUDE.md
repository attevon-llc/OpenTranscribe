# scripts/release-tests — release rehearsal harness

Moved intact from `scripts/CLAUDE.md`. The staged release orchestrator is `scripts/release/` (see `scripts/release/CLAUDE.md`); this directory is what its `rehearse` stage drives.

- **Release rehearsals** — `release-tests/`: `test-fresh-install.sh`, `test-upgrade.sh`
  (both auto-detect FROM/TO — see `lib/versions.sh`), and `test-lite-mode.sh` (no
  FROM/TO to detect — always rehearses the CURRENT `VERSION`'s `--lite` deployment shape
  against mocked cloud ASR + mocked LLM), with `lib/guardrails.sh` as the
  safety firewall and `lib/{compose-patch,api-client,assertions,versions,model-cache}.sh`.

  ⚠️ **Scenario D, `test-cold-model-download.sh`, is the ONLY thing that runs
  `scripts/ops/download-models.sh` from an empty cache, and `rehearse` runs it first.** v0.6.0 shipped a
  pyannote group that exits 1 for every user while A-C passed, because they install with
  `OPENTRANSCRIBE_UNATTENDED=1` (the installer then skips `download_ai_models`) and seed a warm
  cache. Provisioning is engine-only now: D runs this checkout's `scripts/ops/download-models.sh` once (the
  engine image's `models pull | convert | export-whisper | verify` for every set a default install provisions (not the `optional` or licensed ones unless `OT_ENGINE_OPTIONAL_SETS` names them), then the
  `punkt_tab` data), CPU-only, against the backend and engine images under test; every `docker run` it
  makes goes through a labelling shim on PATH so a deadline stops exactly those containers.
  `lib/cold-model-download.py verify` checks the cache independently (pinned sizes, the converted
  GLiNER-PII safetensors, the native Whisper export, a marker entry per set, `punkt_tab`).
  A passing D exports
  `OT_COLD_CACHE_SEED` and Scenario A seeds from it. Needs no token; with `DOWNLOADER_IMAGE=`,
  `OT_ENGINE_IMAGE=`, `DOWNLOADER_SH=` or `OT_RELEASE_TEST_ALLOW_STALE_IMAGE=` it can fail but
  never pass. It replaced the old model-download test script (`:latest`, `--gpus all`, wired into
  nothing), which was deleted. Tests: `backend/tests/unit/tooling/test_release_cold_model_download.py`.
  Do not "speed it up" by seeding the cache: an empty cache is the whole measurement. The BYTES come from this host by default (owner rule: no internet before publish): `models pull` reads a loopback mirror of the verified engine cache (`lib/model-mirror.py` via `HF_ENDPOINT`, hashes checked as against the Hub; URL sets and `punkt_tab` copied in first); `OT_COLD_CACHE_SOURCE=internet` downloads. It
  refuses a non-empty root, bounds the run (`OT_COLD_CACHE_PROVISION_TIMEOUT_S`,
  `OT_COLD_CACHE_DEADLINE_S`; a deadline is rc 124 or missing, never a pass), and `--purge-cache` removes the cache with the
  image under test by ID. `rehearse` runs it BEFORE stopping the live stack and seeds A only when
  both D criteria pass. CPU-only: a GPU-only downloader regression is not covered.

  **Where the rehearsal's wall clock actually goes, and why it is near its floor.** Measured on
  a green run: **~30 min total — fresh ~2 min, upgrade ~24 min, lite ~3 min.** So the upgrade
  scenario is ~80%, and it is two hops (`ver_upgrade_sources` derives `{v0.4.1, v0.3.3}` for a
  v0.5.0 TO). The obvious saving is to drop the second hop; **don't** — `lib/versions.sh`'s own
  header is the reason: v0.3.3 shipped only 2 Alembic revisions and bootstrapped its schema from
  `database/init_db.sql`, so it is the **only** source that exercises the pre-Alembic bootstrap
  path. The two rejected alternatives are recorded there too, one of which
  (`{v0.4.1, v0.4.0}`) buys a second hop whose Alembic chain is *identical* — two hops' price for
  one hop's coverage. A patch-level TO already collapses to one hop on its own.

  For **iteration** (not for a release), `OT_UPGRADE_SOURCE_MINORS=1` halves it — verified:

  ```bash
  ./scripts/release-tests/test-upgrade.sh --list-sources                     # v0.4.1, v0.3.3
  OT_UPGRADE_SOURCE_MINORS=1 ./scripts/release-tests/test-upgrade.sh --list-sources   # v0.4.1
  ```

  ⚠️ A source must be INSTALLABLE, not just published (`ver_release_installable`): our backend +
  frontend AND every third-party image its own compose pins. MinIO withdrew its community images,
  so every release before v0.6.0 (`quay.io/minio/minio` / `minio/minio`) is skipped by name
  (rehearsal run 2's v0.5.1 hop died on that pull). A series with no installable release is then
  SUBSTITUTED (owner decision 2026-12-10): the next-older installable release that is not already
  a hop and whose Alembic head (`ver_tag_alembic_head`, read from the tag with `git archive`)
  differs from every hop's. A v0.7.0 TO derives `{v0.6.1, v0.6.0}` (heads v457, v449); the
  roll-up REPORT.md and hops.tsv carry the substitution note.

  ⚠️ Never cut a release on a single-hop rehearsal, and the harness now enforces it:
  `ver_upgrade_source_plan` exits 3 (not measured) when fewer than `OT_UPGRADE_SOURCE_MINORS`
  installable sources with distinct heads exist. One hop is accepted only for a patch TO, an
  explicit `OT_UPGRADE_SOURCE_MINORS=1`, a `FROM_VERSIONS` pin, or a first release. The hop you
  would drop is the one covering the
  schema shape least like today's. Roughly 38% of the remaining time is **real transcription**,
  which is the thing being rehearsed and is not overhead to remove.

  ⚠️ **The Docker Hub tag memo (`lib/versions.sh`'s `ver_hub_has`) lives in
  `${OT_HUB_CACHE_DIR:-$XDG_CACHE_HOME/opentranscribe}/hub-tags` and entries EXPIRE
  (`OT_HUB_CACHE_TTL_S`, default 6 h).** It used to be `${TEST_ROOT:-${TMPDIR:-/tmp}}/.hub-tags`,
  wrong in both directions at once: `TEST_ROOT` is a per-run timestamped directory, so a
  rehearsal re-probed every tag and the memo saved nothing in the case it exists for; and with
  `TEST_ROOT` unset (`release.sh status`, `scripts/release/90-promote.sh`) it fell back to a bare `/tmp` file
  that **never expired**, so a cached "no" for a tag published five minutes later stayed "no"
  forever — which makes a real published release invisible to the tooling that decides what to
  rehearse against. Entries are `<image> <yes|no> <epoch>`; a stampless (pre-TTL) entry is
  treated as expired, not fresh. `backend/tests/unit/tooling/test_hub_tag_cache_ttl.py` sources the real
  function against a fake `docker` and counts probes — a grep for the TTL variable would pass
  against a version that defines it and never reads it.

  **Seed model caches through `lib/model-cache.sh`.** `mc_seed_cache` hardlinks the big trees
  (free, nothing rewrites them) and the engine's pinned weights (written only as `.partial` then
  renamed); the files the engine writes in place (`MC_ENGINE_WRITABLE`) and every file under 1 MiB
  are real copies. The cache must be on the same filesystem as `models/` (default runs folder:
  `<main checkout>/.test-runs`), or seeding refuses. Chown/chmod of a cache goes through
  `mc_scoped_chown_script`, which skips multiply-linked files (they are the live `models/` inodes). `.seeded-from-live` means "seeded", not "seeded
  completely", so `mc_topup_from_live` fills what a cache from an older revision lacks. (The
  NLTK library is gone, so hardlinked `nltk_data` is harmless: the engine reads `punkt_tab` as
  plain data.)

  ⚠️ **A pipeline failure must dump diagnostics BEFORE teardown.** The report used to say only
  `file <uuid> ended in status=error`; the real cause lived in `media_file.last_error_message`
  and the worker logs, both destroyed by the cleanup that followed. That cost a full re-run to
  learn anything, and made a harness bug look like a product bug. `ac_dump_failure_diagnostics`
  (`lib/api-client.sh`) prints every error-ish field of the file record — located **by name**,
  since that column has been renamed once already — and tails each pipeline worker.
  Independently of any one file, `gr_preflight` registers `gr_capture_stack_diagnostics`
  (`lib/stack-evidence.sh`) as an EXIT check: every scenario run, pass or fail, writes
  `docker ps -a`, each container's state and its log to `$TEST_ROOT/diagnostics/` while the stack
  is still up. `scripts/release/65-rehearse.sh` tears scenarios down with `OT_RELEASE_TEST_KEEP_EVIDENCE=1`, which
  removes only `install/`; it used to delete A's and C's whole TEST_ROOT, REPORT.md included
  (rehearsal run 2).

  ⚠️ **A bare non-fatal-by-design helper call under `set -euo pipefail` silently truncates every
  phase after it, with no error trace.** `dbs_diff_fingerprints()` (`lib/db-snapshot.sh`) is
  documented as informational — its non-zero return isn't meant to be fatal, `as_record` has
  already logged the PASS/FAIL either way — but `test-upgrade.sh` called it bare (unwrapped in
  `if ... ; then`) at two sites. The first digest mismatch tripped `set -e` and killed the script
  mid-phase-15: phases 16-18 (three phases, 8+ assertions, including the only checks that prove a
  rollback actually serves a real user's data) never ran, and all that surfaced was a bare exit 1
  (#617). Fixing that exposed the identical shape one phase later — an unguarded `curl` against
  the frontend with no readiness wait (unlike the backend's `ac_wait_for_health`), which died the
  instant the frontend wasn't yet reachable and truncated phases 17-18 the same way (#618). Both
  were diagnosed from `$TEST_ROOT/.phase/`: the absence of a `NN.done` marker is what proved which
  phase never ran, since the log itself gave no clue. When adding a new assertion, intermediate
  helper call, or `curl` to `test-fresh-install.sh`/`test-upgrade.sh`, wrap anything whose failure
  is meant to be recorded-not-fatal in `if ... ; then ... fi` — the pattern
  `selftest-rollback-fault-injection.sh` already uses correctly — rather than trusting a bare
  non-zero exit to fail loudly; under this harness's default `set -e` it fails silently instead.

- **Rollback branch per hop** (`lib/update-commands.sh`, owner decision 2026-12-10). `update
  --version`/`--rollback` are images-only, so across a release that adds an app image (v0.7.0's
  `opentranscribe-engine`; `rb_repos_the_to_adds` compares the FROM tag's compose files with the
  TO's) the product refuses before stopping anything. For such a hop phase 14b asserts B-1..B-8 as
  that refusal against the RUNNING TO stack (plain and `--force-downgrade`; containers, API, rows
  and frontend unchanged) and phase 16's FROM-image checks are N/A. A same-topology hop keeps the
  full phase 15-16 rollback. REPORT.md names the branch each hop took.

- **Stack ownership** (`lib/stack-ownership.sh`; 2026-12-10 a killed rehearsal left 20 containers
  and 11 volumes that blocked every later run). `gr_preflight` writes
  `$OT_TEST_RUNS_DIR/.stack-owners/<project>.owner` before the first `up` and holds an flock on
  `<project>.lock`. Under `scripts/release/65-rehearse.sh` (`OT_RELEASE_TEST_TEARDOWN_ON_EXIT=1`) the EXIT check
  tears the project down after the diagnostics capture, signals included; standalone runs leave it
  up. Later preflights, `--cleanup` and `reap-abandoned-stacks.sh` reap a recorded project whose
  lock is free (marker-probed, labelled only). No record or a live owner still refuses;
  `otfresh-*`, `transcribe-app` and `*homepage*` are never reaped. Tests:
  `backend/tests/unit/tooling/test_release_stack_ownership.py`, selftest case 11.

- **Harness self-test** — `scripts/release-tests/selftest-cleanup.sh` (29 checks). Run it
  after ANY change to `lib/guardrails.sh`: it exercises the code that deletes
  volumes, and caught the live-data marker check deleting a volume it should have
  refused (the marker was read from the host, where the root-owned mountpoint made
  every volume look unmarked). Cases 8-10 (issue #598) cover the rollback tail's
  additional guardrails (`gr_assert_target_is_test_database`,
  `gr_fingerprint_repo_backups`/`gr_assert_repo_backups_untouched`,
  `gr_assert_not_repo_cwd`) — the tail runs `DROP DATABASE`, which none of the
  earlier cases needed to guard against.
  `scripts/release-tests/selftest-rollback-fault-injection.sh` (6 cases, ~1 minute) is the
  sibling for `lib/db-snapshot.sh`: it proves `test-upgrade.sh`'s rollback-tail
  assertions can actually FAIL (a truncated dump, a stale comparison oracle, a
  skipped damage step) against a throwaway isolated Postgres container, never the
  4-hour scenario. Run it after any change to `lib/db-snapshot.sh` or to
  `test-upgrade.sh`'s phases 13-17. It also pins a real, measured finding: a
  plain-format `pg_dump` truncated mid-`COPY` replays with exit 0 and silently
  wrong data — psql treats an unterminated `COPY ... FROM stdin` at EOF as simply
  ending the copy, not a parse error — so that fault mode's rehearsal assertion
  is a content digest, never `restore`'s exit code.

## v0.6.0 feature checks (`lib/feature-checks.sh`)

Each scenario ends with a phase that calls `fc_run_all <mode>`: fresh install **phase 07** (`full`),
upgrade **phase 11b** (`upgrade`, forward path only; it skips itself under `--only-rollback` and always
runs before the rollback tail, which restores the pre-upgrade backup over its irreversible purge), lite
**phase 07b** (`lite`, read-only subset). The summary is its own last phase (fresh 08, lite 07c, upgrade
18), so the checks are counted in the scenario's exit code and need no new release criterion: they are
part of the existing rehearse outcome. Resumable like every phase (`.phase/<n>.done`).

| Check function | Proves | fresh | upgrade | lite |
|---|---|---|---|---|
| `fc_check_schema_and_head` | DB at the alembic head derived from the graph (floor v449) and the five v449 `speaker` columns | yes | yes | yes |
| `fc_check_upgrade_backfill` | `system_settings` `privacy.identity_source_backfill` recorded; pre-upgrade speakers kept `display_name` | no | yes | no |
| `fc_check_privacy_api` | `GET/PUT /admin/privacy-policy` round trip (and 422s), `GET /privacy/effective` shape | yes | yes | yes |
| `fc_check_org_endpoints_404` | organization routes answer 404 on a community install | yes | yes | yes |
| `fc_check_aws_bucket_message` | AWS ASR test with no bucket fails naming `AWS_TRANSCRIBE_BUCKET` | yes | yes | yes |
| `fc_check_post_processing` | two labels: every notification stage is terminal and not failed; Gender row `skipped` when attributes pre-exist | yes | yes | yes |
| `fc_check_thumbnail` | the newest completed VIDEO (FAIL, never skip, when none completed: the scenario uploads `release-test-clip-v.mp4`) has a stored thumbnail object, read through the app's storage client (`os-probe.py thumbnail`), non-empty and whose magic bytes are WebP (`RIFF....WEBP`). Thumbnail failure is logged by the app, never raised; the engine refuses to start serving media with an FFmpeg that lacks libwebp, so this is the end-to-end proof that thumbnails reach storage | yes | yes | yes |
| `fc_check_neural_index` | the chunk index (`os-probe.py embeddings`) holds chunks for the newest completed file with speakers and every one carries an `embedding_model` (the app's own text-only marker); FAIL on zero chunks or any text-only chunk while neural search is enabled; a deployment that disables it by configuration is recorded as an explicit SKIP naming the setting, never a pass. Polled up to `FC_EMBED_TIMEOUT_S` (indexing is a follow-on task) | yes | yes | yes |
| `fc_check_exports` | txt/json/csv/srt/vtt/md and docx/pdf (via the job stream) are real files (magic bytes, headings) | yes | yes | yes |
| `fc_check_voiceprints_toggle` | voiceprints off hides a voice-made name, on restores it (seeded by SQL, row restored after) | yes | yes | no |
| `fc_check_label_index_resync` | on the REAL chunk index (`lib/os-probe.py` inside the backend container): a SQL-only name change is seen by the app's own drift scan; hiding then showing voiceprints makes the label leave then re-enter the index through the actual resync worker, and the drift scan is clean after each | yes | yes | no |
| `fc_check_audited_purge` | purge refused while on (409), then accepted; per-store counts, `residual_ok`, audit reference and audit-store event; name reverted. Also on real OpenSearch: an UNSTAMPED speaker document is gone from every index afterwards, a decoy outside the scope stays, and the status residual names all ten measures (incl. speaker/profile/cluster docs), each 0 | yes | yes | no |
| `fc_check_upgrade_populated` | the upgrade ran over a populated database: row counts of media_file, transcript_segment, speaker and task before and after (none empty before, none lost); the v449 record's `stamped` equals the speakers carrying an `identity_source`; v448 resolved duplicate and superseded active `task` rows seeded BEFORE the upgrade (older failed `superseded by <id>`, newest kept, nothing deleted), the unique index exists, no active duplicate remains and a second one is refused | no | yes | no |
| `fc_check_gpu_pipeline` | the newest completed file has segments, speakers and a diarization engine, and the worker log holds no torchcodec failure. Fails (never skips) when `TEST_USE_GPU=true` and the card is not visible; records an explicit SKIP only for the documented `--cpu` opt-out | yes | yes | no |

`lib/os-probe.py` is piped into `docker exec -i <container> python -` by `fc_probe`: it reads the stores the API does not expose (chunk and speaker indices) and prints one JSON object; every verdict is still a predicate in `feature-checks.py`. `FC_SELFTEST_VERBOSE=1 selftest-feature-checks.sh` prints the FAIL lines of any control that misbehaved.

What it does **not** prove: no real voiceprint match is driven (the name is seeded), the audit-store
readback and the "attributes pre-exist" branch SKIP where the deployment cannot exercise them, and the
lite scenario skips the mutating checks, the GPU check and the populated-upgrade check. Also not proven:
the chunk-index relabel is driven through the instance voiceprint switch only (the user and
organization switches share the code but are not flipped here); the purge check removes documents it
seeds itself, never a real embedding it did not write; the GPU check does not
compare transcript text with a reference (quality is `benchmark_rag`/the DER gates); the v448 index
build is exercised on a corpus of a few rows, so its lock time on a large `task` table is unmeasured.
Decisions live in `lib/feature-checks.py` (a good and a bad
case each: `backend/tests/unit/tooling/test_release_feature_checks.py`); `selftest-feature-checks.sh` runs every
check against an in-memory backend model, clean and then with one defect injected at a time.
