"""The chat provenance backfill is exempt from the hold freeze for the right reason (issue #1213).

It is not a rebuild of a derived copy: it withdraws the text of answers, including answers linked
to a held recording, the way the live erasure path does. The exemption must say so, so a reader of
the table is not told the task only recomputes something harmless.
"""

from __future__ import annotations

from fixtures.hold_freeze_task_tables import TASK_EXEMPT

KEY = "tasks/chat/source_backfill.py::backfill_chat_sources"


def test_the_exemption_names_what_the_task_destroys_and_for_whom():
    reason = TASK_EXEMPT[KEY]

    assert "withdraws answer text" in reason
    assert "held" in reason
    assert "erasure" in reason
    assert "rebuilds a derived copy" not in reason
