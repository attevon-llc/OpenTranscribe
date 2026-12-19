"""The test and release pipeline: one DAG runner over the existing test and release scripts.

``ot-pipeline`` (this folder) is the entry point. ``legs.toml`` is the leg table, ``model`` loads
and validates it, ``scheduler`` runs the DAG under the resource pool, ``runner`` runs one leg and
writes the timeline. No module here holds test logic: every leg's command is an existing script.
Operator guide: ``docs-site/docs/developer-guide/test-pipeline.md``.
"""
