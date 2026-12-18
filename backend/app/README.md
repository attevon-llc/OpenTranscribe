# Backend application package

The FastAPI application (`main.py`) and everything it imports. Layout:

| Directory | Holds |
|---|---|
| `api/` | Routers and endpoint handlers, thin over services |
| `auth/` | Login methods, MFA, tokens, privilege model |
| `core/` | Settings, constants, Celery wiring |
| `db/` | Engine, sessions, keyset paging, repository helpers |
| `models/` | SQLAlchemy ORM models |
| `schemas/` | Pydantic request and response contracts |
| `services/` | Business logic, one package per domain |
| `tasks/` | Celery tasks and queues |
| `engine_client/` | Client for the Rust engine |
| `middleware/`, `startup/`, `utils/` | Request middleware, boot steps, shared helpers |

Start with [`../CLAUDE.md`](../CLAUDE.md); each directory above has its own `CLAUDE.md` (or
README) with the rules for that layer. Architecture overview:
[developer guide](../../docs-site/docs/developer-guide/architecture.md).
