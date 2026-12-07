"""Operator and benchmark scripts must exit nonzero when any item failed."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"operator_script_{name}", _SCRIPTS / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _error_file() -> MagicMock:
    file = MagicMock()
    file.id = 7
    file.uuid = "00000000-0000-0000-0000-000000000007"
    file.filename = "a.mp4"
    file.source_url = "https://youtube.com/watch?v=x"
    file.user_id = 1
    return file


def test_fix_error_status_exits_nonzero_when_reset_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load("fix_error_status")
    category = MagicMock(value="network")
    monkeypatch.setattr(sys, "argv", ["fix_error_status.py"])
    monkeypatch.setattr(mod, "create_engine", MagicMock())
    monkeypatch.setattr(mod, "sessionmaker", MagicMock())
    monkeypatch.setattr(
        mod, "_categorize_files", lambda db, files: ([], [(_error_file(), category)], [])
    )
    monkeypatch.setattr(mod, "reset_file_for_retry", lambda *a, **k: False)
    assert mod.main() == 1


def test_fix_error_status_exits_zero_when_nothing_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load("fix_error_status")
    monkeypatch.setattr(sys, "argv", ["fix_error_status.py"])
    monkeypatch.setattr(mod, "create_engine", MagicMock())
    monkeypatch.setattr(mod, "sessionmaker", MagicMock())
    monkeypatch.setattr(mod, "_categorize_files", lambda db, files: ([], [], []))
    assert mod.main() == 0


def test_retry_youtube_exits_nonzero_when_reset_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load("retry_youtube_auth_errors_staggered")
    session = MagicMock()
    chain = session.query.return_value.filter.return_value.order_by.return_value
    chain.all.return_value = [_error_file()]
    monkeypatch.setattr(sys, "argv", ["retry.py", "--batch-size", "1", "--delay", "0"])
    monkeypatch.setattr(mod, "create_engine", MagicMock())
    monkeypatch.setattr(mod, "sessionmaker", MagicMock(return_value=lambda: session))
    monkeypatch.setattr(mod, "reset_file_for_retry", lambda *a, **k: False)
    assert mod.main() == 1
