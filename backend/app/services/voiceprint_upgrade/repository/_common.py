"""Shared by the repository modules: the page bound and the JSON encoder."""

from __future__ import annotations

import json
from collections.abc import Iterable
from collections.abc import Mapping
from typing import Any

from sqlalchemy.engine import CursorResult
from sqlalchemy.engine import Result

#: The largest page any listing returns; a caller asking for more gets this many.
MAX_PAGE = 1000


def page(limit: int) -> int:
    """Clamp a requested page size to ``1..MAX_PAGE``."""
    return max(1, min(int(limit), MAX_PAGE))


def to_json(value: Mapping[str, Any] | Iterable[Any]) -> str:
    """JSON text for a ``CAST(:x AS jsonb)`` parameter."""
    return json.dumps(value)


def rows_changed(result: Result[Any]) -> int:
    """Rows an ``UPDATE`` / ``DELETE`` matched (``Result`` narrowed to the cursor it really is)."""
    if not isinstance(result, CursorResult):
        raise TypeError("rows_changed needs the result of an UPDATE or DELETE")
    return int(result.rowcount or 0)
