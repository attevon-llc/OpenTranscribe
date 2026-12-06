"""The worker-shutdown flag and the celery signal that arms it (issues #782, #809).

The flag is the whole of `app.core.worker_shutdown`: `worker_shutting_down` fires BEFORE the
pool has drained the in-flight task, so its handler arms a flag and nothing else; the
cooperative checkpoints (`raise_if_shutting_down`, the engine job stream's
`shutdown_requested` poll) stand the running stage down. There is no model to release on a
worker any more (the engine owns the GPU), so nothing else may be wired to the signal.
"""

from __future__ import annotations

import importlib

import pytest

from app.core import worker_shutdown as ws


@pytest.fixture(autouse=True)
def _reset_flag():
    """The flag is a process-wide singleton; every test starts and ends clear."""
    ws._SHUTDOWN.clear()
    yield
    ws._SHUTDOWN.clear()


@pytest.mark.unit
class TestShutdownFlag:
    def test_mark_shutting_down_sets_the_flag(self):
        assert ws.shutdown_requested() is False
        ws.mark_shutting_down()
        assert ws.shutdown_requested() is True

    def test_checkpoint_raises_once_the_flag_is_armed_and_not_before(self):
        ws.raise_if_shutting_down("decode")
        ws.mark_shutting_down()
        with pytest.raises(ws.TranscriptionAbortedError, match="decode"):
            ws.raise_if_shutting_down("decode")

    def test_the_module_has_no_release_machinery(self):
        assert not hasattr(ws, "release_worker_resources")
        assert not hasattr(ws, "release_embedding_cache_only")


@pytest.mark.unit
class TestCelerySignalWiring:
    """Proven by firing the real celery signal, not by searching the source for
    `@x.connect` (a decorator no code path reaches would still match a grep)."""

    def test_worker_shutting_down_signal_arms_the_flag(self):
        pytest.importorskip("celery")
        import celery.signals as signals

        importlib.import_module("app.core.celery")  # importing connects the worker signals
        assert ws.shutdown_requested() is False

        signals.worker_shutting_down.send(sender=None)

        assert ws.shutdown_requested() is True
