# Services

Business logic, one package per domain (files, speakers, search, chat, redaction, watch sources,
and so on). API handlers and Celery tasks call services; services call the repository layer and
the engine client.

- [`CLAUDE.md`](CLAUDE.md): the service map, LLM features and ingestion.
- Pluggable providers have their own guides: [`asr/CLAUDE.md`](asr/CLAUDE.md) and
  [`diarization/CLAUDE.md`](diarization/CLAUDE.md).
- [Architecture](../../../docs-site/docs/developer-guide/architecture.md).
