# 06 Backend code structure

## Goal
After the modular rewrite, the Python ML removal and the DB work, the backend should read as one
consistent design: each module has one concern, there is no dead code, and the layering is clear.

## Evidence
- Large mixed-concern modules (800-990 lines):
  - `core/constants.py`;
  - `api/websockets.py`;
  - `services/minio_service.py`;
  - `models/media.py`;
  - `services/erasure_ledger_service.py`;
  - `services/gdpr_erasure_service.py`;
  - `auth/password_policy.py`.
- Code that once served the Python ML pipeline (adapters, fallbacks, settings) may still exist with no callers.
- The DB lanes added ratchets for SQL placement and query bounds. Nothing equivalent covers the
  layering between the API, services, tasks and the engine client.

## Approach
1. **Read-only audit** with the repo's `codebase-audit` and `dead-code-audit` skills:
   - dead code;
   - duplicates;
   - fail-open handlers;
   - layering breaks;
   - settings read nowhere.
2. **Layering contract.** Write down the allowed imports (`api -> services -> repositories`; `tasks -> services`;
   no `api` import in services). Enforce it with `import-linter` contracts in pre-commit.
3. **Split by concern, not by line count.** Each large module gets a split plan. `constants.py` splits by domain.
4. **Delete dead code** in the same lane that proves it is dead (with the guards for decorators, string dispatch and `__all__`).
5. **Search filter arguments as one parameter object.** The transcript and summary search legs repeat the same
   long filter-argument list (`summary_plane_search.py` duplicates baseline raised 1 to 2 on 2026-12-13 when a
   three-way clone was split). One typed filter object removes the clones and lets that baseline fall.
6. **Strict typing:** move toward mypy `strict` per package, with a ratchet of packages that pass.

## Lanes
- BE-1: audit (read-only).
- BE-2: import-linter contracts.
- BE-3..n: one lane per module group split.
- BE-dead: dead-code removal.
- BE-types: typing ratchet.

## Done when
- import-linter is green in pre-commit.
- The audit's dead code is removed.
- No module mixes unrelated concerns (reviewer check).
- The mypy strict package list grows.

## Depends on
02 (fast trusted tests). Runs beside 07: different directories.
