"""The privacy lists' opaque cursor round-trips an id and refuses anything it did not make."""

from __future__ import annotations

import pytest

from app.services.privacy import id_cursor

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("last_id", [1, 42, 2**31 - 1])
def test_a_cursor_round_trips_its_id(last_id):
    assert id_cursor.decode_cursor(id_cursor.encode_cursor(last_id)) == last_id


@pytest.mark.parametrize("bad", ["!!", "aWQ6", "aWQ6LTE", "MTIz", "aWQ6MA", "aWQ6eA"])
def test_a_foreign_or_malformed_cursor_is_refused(bad):
    with pytest.raises(id_cursor.InvalidCursorError):
        id_cursor.decode_cursor(bad)


def test_no_cursor_is_the_first_page_and_limits_are_clamped():
    assert id_cursor.decode_cursor(None) is None
    assert id_cursor.decode_cursor("") is None
    assert [id_cursor.clamp_limit(v) for v in (None, 0, 7, 1000)] == [50, 1, 7, 100]


def test_next_cursor_continues_after_the_last_row_of_a_full_page_only():
    assert id_cursor.next_cursor([9, 8, 7], 3) == id_cursor.encode_cursor(7)
    assert id_cursor.next_cursor([9, 8], 3) is None
    assert id_cursor.next_cursor([], 3) is None
