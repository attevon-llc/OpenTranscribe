"""The shared transfer bound stops a source at the ceiling and the deadline (U-10)."""

from __future__ import annotations

import io

import pytest

from app.utils import bounded_transfer
from app.utils.bounded_transfer import TransferBudget
from app.utils.bounded_transfer import TransferLimitError
from app.utils.bounded_transfer import copy_bounded
from app.utils.bounded_transfer import iter_bounded


def test_copy_within_the_ceiling_is_exact():
    src, dst = io.BytesIO(b"x" * 2500), io.BytesIO()

    assert copy_bounded(src, dst, TransferBudget(2500), chunk_size=1000) == 2500
    assert dst.getvalue() == b"x" * 2500


def test_copy_stops_at_the_ceiling_without_reading_the_rest():
    src, dst = io.BytesIO(b"x" * 10_000), io.BytesIO()

    with pytest.raises(TransferLimitError):
        copy_bounded(src, dst, TransferBudget(2500), chunk_size=1000)

    assert src.tell() == 3000  # the chunk that crossed the line, and nothing after it
    assert len(dst.getvalue()) == 2000


def test_a_source_that_lies_about_its_size_is_stopped_by_the_stream():
    budget = TransferBudget(100)
    budget.check_declared(50)  # the listing said 50 bytes

    with pytest.raises(TransferLimitError):
        list(iter_bounded([b"a" * 60, b"b" * 60], budget))


def test_a_declared_size_over_the_ceiling_is_refused_before_any_byte():
    with pytest.raises(TransferLimitError):
        TransferBudget(100).check_declared(101)


def test_no_ceiling_is_unbounded():
    budget = TransferBudget(None)
    budget.check_declared(10**12)

    assert b"".join(iter_bounded([b"a" * 10, b"b" * 10], budget)) == b"a" * 10 + b"b" * 10


def test_a_stalled_transfer_hits_the_deadline(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(bounded_transfer.time, "monotonic", lambda: now[0])
    budget = TransferBudget(None, deadline_s=30)

    budget.add(1)
    now[0] = 131.0

    with pytest.raises(TransferLimitError):
        budget.add(1)
