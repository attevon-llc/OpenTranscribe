# Startup work and replicas (the lifespan audit)

Moved from `backend/app/db/CLAUDE.md`.

Every step of `app/main.py`'s lifespan is one of: in the migrate step, elected once per boot
window (`utils/boot_once.run_once_per_boot`, Redis `SET NX EX`, fails open), dispatched to
Celery, or deliberately per process. Add a new startup step to this table with its decision.

| Step | Decision | Why |
|---|---|---|
| `configure_api_threadpool`, `_validate_production_secrets` | per process | process-local state / config check |
| `run_migrations()` (+ v230 repair, concurrent index retries, role reconcile, idle timeout) | migrate step; lifespan only when `RUN_MIGRATIONS_ON_STARTUP=true` | schema is once per deploy; lock-bounded either way |
| `init_db` seed | migrate step; lifespan inline when self-migrating, else elected (`seed_initial_data`) | the elected fallback covers a Job that only ran `alembic upgrade head` |
| `_enforce_database_role_or_exit`, `_log_tenancy_mode_at_startup`, `_log_password_blocklist_status` | per process | checks/logs this process's own role and config |
| `_register_chat_usage_hook`, PII / reranker warm-ups | per process | in-memory registries and models |
| `ensure_indices_exist` (creates `speakers_v5` through `ensure_speaker_index_v5`, then `ensure_alias_on_v5`) | per process | idempotent no-ops once present; a replica that loses the create race (`resource_already_exists_exception`) reads the winner's `_meta` back, and the alias move is one atomic `_aliases` request, so every replica ends on the same index. A fresh install creates only `speakers_v5`; an upgraded one keeps its legacy index for the voiceprint upgrade to read |
| `check_and_repair_indices` + chunk index repair | elected (`opensearch_repair_indices`) | expensive, shared cluster state |
| speaker profile sync | elected dispatch to Celery | |
| derived-cache retention PUT | per process | one idempotent PUT re-reading the admin setting |
| legacy derived/audio cache reclaims | elected (`legacy_cache_reclaim`) | list+delete bucket objects; check-then-set flags |
| `_clear_stale_task_state` | elected (concurrency audit M4) | |
| `_setup_minio` bucket create/CORS/lifecycle/public-policy sweep, quarantine backfill | elected (`media_bucket_setup`) | shared bucket |
| presign identity (`ensure_presign_identity`) | per process | memoized in-process; each replica signs with it |
| startup recovery dispatch | elected (`startup_recovery_dispatch`) | the task lock stops overlap, not a second run after the first |
| search maintenance, availability reconcile, tag tenant repair, neural bootstrap | elected | |
| thumbnail migration / backfill, imohash recompute, chat source backfill dispatches | elected (`thumbnail_migration_dispatch`, `imohash_recompute_dispatch`, `chat_source_backfill_dispatch`) after their done-flag checks (`thumbnail_webp_migration_done`, `thumbnail_backfill_done`, the imohash flag, `chat_derived_sources_backfill_complete`) | each walks the library once, then sets its flag (scale plan 5.2) |
| embedding normalization dispatch | elected (concurrency audit M12) | |
| voiceprint upgrade detection (`_run_voiceprint_upgrade_detect`) | elected (`voiceprint_upgrade_detect`) | reads v5 `_meta.migrated_from` and the legacy indices; `create_run_if_absent`'s one-open-run index makes a second asker read the first run; only a new run gets a step |

Pinned by `tests/unit/startup/test_startup_elections.py`.
