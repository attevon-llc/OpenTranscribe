<div align="center">
  <img src="../.github/assets/logo-banner.png" alt="OpenTranscribe Logo" width="400">

  # Backend
</div>

The FastAPI API, Celery workers and PostgreSQL / OpenSearch / Silo object storage plumbing behind OpenTranscribe.
The backend installs no ML runtime: transcription, diarization, speaker embeddings, search
embeddings and redaction run in the Rust engine (`engine/`). The current release version is in the
repository-root `VERSION` file.

## Run it

Always go through the project script, never bare `docker compose`:

```bash
./opentr.sh start dev            # start the dev stack (migrations run on startup)
./opentr.sh logs backend         # follow the API logs
./opentr.sh shell backend        # shell inside the container
./opentr.sh restart-backend      # restart the API and workers
```

The API is at `http://localhost:5174/api`. Interactive docs are at `/api/docs` and `/api/redoc`
unless the deployment is hardened (`ENABLE_API_DOCS=true` publishes them anyway). The committed
OpenAPI contract is `backend/openapi.json`; regenerate it with
`backend/venv/bin/python scripts/build/generate-openapi.py --write`.

## Where to read next

- [`CLAUDE.md`](CLAUDE.md): backend orientation, conventions and the map of nested guides under
  `app/`, `alembic/` and `tests/`.
- [Architecture](../docs-site/docs/developer-guide/architecture.md) and the
  [queue map](../docs-site/docs/developer-guide/queue-map.md): services, queues and data flow.
- [Testing](../docs-site/docs/developer-guide/testing.md) and
  [`tests/CLAUDE.md`](tests/CLAUDE.md): markers, gates and fixtures.
- [`alembic/CLAUDE.md`](alembic/CLAUDE.md) and [`app/db/CLAUDE.md`](app/db/CLAUDE.md): schema changes.
- [`scripts/README.md`](scripts/README.md): utility scripts that ship inside the backend image.
