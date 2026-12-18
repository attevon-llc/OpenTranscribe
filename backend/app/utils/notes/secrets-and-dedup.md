# utils: encryption, secret hand-off, dedup fingerprints

Detail moved out of `backend/app/utils/CLAUDE.md`.

## `encryption.py`

AES-256-GCM with legacy Fernet auto-detect (never assume a single format). Every stored secret
(ASR/LLM keys, S3/SMB creds, OIDC refresh/ID tokens) goes through it.

- New writes are `v4:` (per-secret key from `ENCRYPTION_KEY` via HKDF-SHA256, microseconds).
- `v3:` rows (PBKDF2-SHA256, 600k iterations, ~350 ms CPU) still decrypt through `_v3_key`, an
  `lru_cache` keyed on (master key, salt): never call `_derive_key_v3` on a read path directly,
  and never cache plaintext. Nothing re-encrypts on read; a row becomes v4 when its owner saves it.
- Changing `HKDF_INFO_V4`, `SALT_SIZE` or `PBKDF2_ITERATIONS_V3` orphans stored ciphertext;
  `tests/unit/llm/test_encryption_key_derivation.py` pins golden vectors of both versions.
- `decrypt_api_key` / `decrypt_value` return `None` ONLY for an empty input. A wrong key, wrong
  AAD or corrupt value raises `SecretDecryptionError` (an `EncryptionError`, not a `ValueError`);
  `main.py` renders it as 409 `stored_value_unreadable`. Never catch it to mean "unset" without
  logging, and never write back over the stored ciphertext after one.

## `task_secret_handoff.py`

The only way a secret reaches a Celery task. A task argument is written to the broker, survives
retries and shows in monitoring, so a credential is never one. `stash_task_secret({...},
context=...)` stores it AES-GCM encrypted in Redis with a TTL (`TASK_SECRET_HANDOFF_TTL_SECONDS`,
derived from the retry/queue budget in `core/constants/jobs.py`); the context (for example
user+file) is the GCM associated data, so a ref replayed elsewhere fails to decrypt. It returns an
opaque ref; the task calls `fetch_task_secret(ref, context=...)` (non-consuming, so retries work)
and `discard_task_secret(ref)` on success or terminal failure, but not while a `Retry` is
propagating. `tests/unit/media_sources/test_media_credentials_handoff.py` AST-scans `app/` and fails on any task
parameter or `.delay`/`apply_async` argument named like a secret.

## Dedup fingerprints

Both dedup columns hold the same *kind* of value and neither is collision-resistant.
`MediaFile.imohash` (via `services/files/imohash_service.py`) is the server-computed sampled
fingerprint; `MediaFile.file_hash` is the *client-declared* one, which since #342 the browser
computes with the same imohash algorithm (whole-file SHA-256 threw `NotReadableError` above ~4 GB
and the swallowed error silently disabled duplicate detection on the largest uploads).
`services/files/file_hash.py::check_duplicate_by_fingerprint` matches **either** column so rows
predating the change (SHA-256 in `file_hash`) keep deduplicating. Never use either for
security-sensitive equality.
