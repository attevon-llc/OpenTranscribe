"""Session-aborting e2e guards whose message survives pytest-xdist.

``pytest.exit()`` raised inside an xdist WORKER (from an autouse session fixture, say) ends that
worker's session as if it had finished, while the item it was setting up is still scheduled on
it. The controller then trips ``assert not crashitem`` in ``DSession.worker_workerfinished``
(pytest-xdist 3.8 ``dsession.py``) and the whole run dies as
``INTERNALERROR> AssertionError: ('<nodeid>', <WorkerController gwN>)``, with the guard's own
message nowhere in the output. That cost a debugging lane on 2026-12-09: a stack whose
``allow_registration`` had been switched off read as a crash in an unrelated playback test.

Kept dependency-free (pytest only) so ``tests/unit/tooling/test_e2e_session_guards.py`` can run both
plugins in a real xdist session without the e2e conftest's stack-bound imports.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Generator

import pytest


class WorkerExitReporter:
    """Turn a worker's ``pytest.exit`` into a reported stop of the whole run.

    A worker sends ``session.shouldstop`` with ``workerfinished``; the controller stops the run
    with ``Interrupted: <reason>`` instead of asserting on the pending item. Register it on
    workers only: elsewhere ``pytest.exit`` already prints its message.
    """

    @pytest.hookimpl(wrapper=True)
    def pytest_runtestloop(self, session: pytest.Session) -> Generator[None, object, object]:
        try:
            return (yield)
        except pytest.exit.Exception as exc:
            worker = getattr(session.config, "workerinput", {}).get("workerid", "worker")
            session.shouldstop = f"pytest.exit on {worker}: {exc.msg}"
            raise


class ControllerPreflight:
    """Run a whole-session stack check once, in the controller, before any worker exists.

    ``DSession.pytest_sessionstart`` (which spawns the workers) is ``trylast``, so this plain
    ``pytest_sessionstart`` runs first, and ``pytest.exit`` there is an ordinary early exit:
    the message on stderr and the given return code, with no worker spawned. Workers skip it,
    so the check also runs once per run instead of once per worker.

    Args:
        check: Returns why the stack cannot support the run, or None when it can.
    """

    def __init__(self, check: Callable[[pytest.Config], str | None]) -> None:
        self._check = check

    @pytest.hookimpl
    def pytest_sessionstart(self, session: pytest.Session) -> None:
        config = session.config
        if hasattr(config, "workerinput") or config.option.collectonly:
            return
        problem = self._check(config)
        if problem:
            pytest.exit(f"E2E preflight: {problem}", returncode=3)
