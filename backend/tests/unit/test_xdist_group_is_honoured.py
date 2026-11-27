"""An ``xdist_group`` mark must actually reach the ``--dist loadgroup`` scheduler.

pytest-xdist groups a marked test by rewriting ``item._nodeid`` to ``<nodeid>@<group>`` on the
worker. pytest 9.2.0 moved the node id to ``Node._id``, so with pytest-xdist 3.8.0 that
assignment is silently dropped and every grouped test is scheduled as if unmarked
(pytest-dev/pytest#15303, pytest-dev/pytest-xdist#1407). Nothing errors: tests that share
mutable state just start running concurrently, and the suite fails somewhere unrelated (the
dependency refresh of 2026-11-27 lifted the 9.1.1 hold and produced 307 teardown errors and
the deadlocks the DDL groups exist to prevent).

This is the runtime proof, independent of what the requirement files say: under the default
addopts it runs on an xdist worker and reads its own scheduled node id.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.xdist_group("xdist_group_probe")


def test_an_xdist_group_mark_reaches_the_loadgroup_scheduler(request):
    if not hasattr(request.config, "workerinput"):
        pytest.skip("not running on an xdist worker (-n0); nothing schedules groups")
    # The worker resets ``dist`` to "no" and keeps the controller's choice as ``loadgroup``.
    if not request.config.getoption("loadgroup"):
        pytest.skip("not running under --dist loadgroup")

    assert request.node.nodeid.endswith("@xdist_group_probe"), (
        f"node id {request.node.nodeid!r} carries no group suffix: this pytest / "
        "pytest-xdist pair ignores xdist_group (pytest-dev/pytest#15303)"
    )
