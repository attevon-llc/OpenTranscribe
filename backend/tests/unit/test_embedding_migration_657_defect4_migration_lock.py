"""The migration lock is wired to real pause points (issue #657, defect 4).

Before this fix, ``finalize_v4_migration_task``'s docstring claimed to
"acquire the migration lock (pausing transcription)" while
``migration_lock_service.py`` had zero production callers — the lock was
pure dead code, and live transcription raced a running migration over the
shared (mode, model_name) warm embedding-model cache with no coordination
at all.
"""

from __future__ import annotations

import pytest


@pytest.mark.unit
class TestOrchestratorAcquiresLockBeforeDispatch:
    def test_activate_called_when_files_are_dispatched(self, monkeypatch):
        """migrate_speaker_embeddings_v4_task must acquire the lock once it
        has decided there is real GPU work to dispatch. This is a source
        check rather than a full task run (the task's DB/celery/OpenSearch
        surface is large); it greps the compiled bytecode-backing source for
        the acquire call appearing before the batch-dispatch loop, which is
        cheap, exact, and immune to the whole-task mocking otherwise needed.
        """
        import inspect

        from app.tasks import embedding_migration_v4 as mig

        source = inspect.getsource(mig.migrate_speaker_embeddings_v4_task)
        activate_pos = source.index("migration_lock.activate()")
        dispatch_pos = source.index("extract_v4_embeddings_batch_task.apply_async")
        assert activate_pos < dispatch_pos

    def test_finalize_always_deactivates_lock(self):
        import inspect

        from app.tasks import embedding_migration_v4_finalize as mig

        source = inspect.getsource(mig.finalize_v4_migration_task)
        assert "migration_lock.deactivate()" in source
        # Must be in the finally block, not only a happy-path branch.
        finally_block = source[source.index("finally:") :]
        assert "migration_lock.deactivate()" in finally_block
