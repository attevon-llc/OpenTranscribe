"""No migration's ``op.execute`` SQL holds a ``:name`` that ``text()`` would bind.

``op.execute(str)`` wraps the string in ``sqlalchemy.text()``, which reads ``:ids`` as a bind
parameter even inside a ``--`` comment, so a migration fails on every database with "A value is
required for bind parameter" (v473's ``ANY(:ids)`` comment did). Each revision's ``upgrade`` and
``downgrade`` run against a recording ``op``; ``::`` casts and ``\\:`` escapes are not binds.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text

pytestmark = pytest.mark.unit

_VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
_REVISIONS = sorted(_VERSIONS.glob("v*.py"))


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_mig_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _executed_sql(module: ModuleType, direction: str) -> list[str]:
    recorder = MagicMock()
    # Guards that count rows before a destructive downgrade must see an empty table.
    recorder.get_bind.return_value.exec_driver_sql.return_value.scalar.return_value = 0
    vars(module)["op"] = recorder
    getattr(module, direction)()
    return [
        c.args[0] for c in recorder.execute.call_args_list if c.args and isinstance(c.args[0], str)
    ]


def test_the_scan_sees_revisions_and_their_sql():
    assert len(_REVISIONS) > 100
    assert _executed_sql(_load(_VERSIONS / "v473_add_service_tokens.py"), "upgrade")


@pytest.mark.parametrize("path", _REVISIONS, ids=lambda p: p.stem)
def test_revision_sql_binds_nothing(path: Path):
    module = _load(path)
    stray = {
        direction: sorted(text(sql)._bindparams)
        for direction in ("upgrade", "downgrade")
        for sql in _executed_sql(module, direction)
        if text(sql)._bindparams
    }
    assert not stray, f"{path.stem}: text() would bind {stray}; reword or escape as \\:name"
