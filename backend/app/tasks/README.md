# Celery tasks

Background work: the transcription pipeline, indexing, notifications and maintenance. Handlers
enqueue; workers here run it, dispatching media work to the Rust engine.

- [`CLAUDE.md`](CLAUDE.md): the pipeline, queue definitions, and GPU scaling.
- [Queue map](../../../docs-site/docs/developer-guide/queue-map.md): queues and which worker serves each.
