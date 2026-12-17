"""``canonical_array_casts`` equates only the dump-restore re-spelling of a literal list.

The pairs are real ``pg_get_constraintdef`` / ``pg_indexes`` lines from the W0 matrix red
(leg 1.10): the created form read from a migrated database, the restored form read from a
database the released schema dump was replayed into.
"""

from __future__ import annotations

import pytest

from tests.unit.tooling._catalog_text import canonical_array_casts

_CREATED_CHECK = (
    "erasure_ledger ck_erasure_ledger_deferred_reason CHECK (((deferred_reason IS NULL) OR "
    "((deferred_reason)::text = ANY ((ARRAY['legal_hold'::character varying, "
    "'error'::character varying, 'grace_period'::character varying])::text[]))))"
)
_RESTORED_CHECK = (
    "erasure_ledger ck_erasure_ledger_deferred_reason CHECK (((deferred_reason IS NULL) OR "
    "((deferred_reason)::text = ANY (ARRAY[('legal_hold'::character varying)::text, "
    "('error'::character varying)::text, ('grace_period'::character varying)::text]))))"
)
_CREATED_INDEX = (
    "CREATE UNIQUE INDEX uq_task_active_per_file_type ON public.task USING btree "
    "(media_file_id, task_type) WHERE ((status)::text = ANY ((ARRAY['pending'::character "
    "varying, 'in_progress'::character varying])::text[]))"
)
_RESTORED_INDEX = (
    "CREATE UNIQUE INDEX uq_task_active_per_file_type ON public.task USING btree "
    "(media_file_id, task_type) WHERE ((status)::text = ANY (ARRAY[('pending'::character "
    "varying)::text, ('in_progress'::character varying)::text]))"
)


@pytest.mark.parametrize(
    ("created", "restored"),
    [(_CREATED_CHECK, _RESTORED_CHECK), (_CREATED_INDEX, _RESTORED_INDEX)],
    ids=["check", "partial-index"],
)
def test_the_restored_spelling_reads_as_the_created_one(created, restored):
    assert restored != created
    assert canonical_array_casts(restored) == created
    assert canonical_array_casts(created) == created


def test_a_different_value_set_still_differs():
    dropped = _RESTORED_CHECK.replace(", ('error'::character varying)::text", "")
    assert dropped != _RESTORED_CHECK
    assert canonical_array_casts(dropped) != _CREATED_CHECK

    renamed = _RESTORED_CHECK.replace("'grace_period'", "'grace'")
    assert canonical_array_casts(renamed) != _CREATED_CHECK


def test_a_different_value_order_still_differs():
    swapped = _RESTORED_CHECK.replace("'legal_hold'", "'@'").replace("'error'", "'legal_hold'")
    swapped = swapped.replace("'@'", "'error'")
    assert canonical_array_casts(swapped) != _CREATED_CHECK


def test_a_different_cast_still_differs():
    as_name = _RESTORED_CHECK.replace(")::text, (", ")::name, (").replace(")::text]", ")::name]")
    assert canonical_array_casts(as_name) != _CREATED_CHECK


def test_a_mixed_cast_list_is_left_alone():
    mixed = "x = ANY (ARRAY[('a'::character varying)::text, ('b'::bpchar)::text])"
    assert canonical_array_casts(mixed) == mixed


def test_an_escaped_quote_inside_a_value_is_kept():
    restored = "x = ANY (ARRAY[('it''s'::character varying)::text, ('b'::character varying)::text])"
    created = "x = ANY ((ARRAY['it''s'::character varying, 'b'::character varying])::text[])"
    assert canonical_array_casts(restored) == created
