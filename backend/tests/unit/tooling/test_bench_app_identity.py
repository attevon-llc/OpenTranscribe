"""metrics.json records the application's own version and commit, not only the harness's.

The v0.7.0 baseline-3 run wrote the bench client's checkout commit as ``identity.commit`` while
the stack under test ran a different build; nothing in the file said which.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"


class _Resp:
    def __init__(self, doc: object) -> None:
        self._doc = doc

    def raise_for_status(self) -> None:
        return None

    def json(self) -> object:
        return self._doc


@pytest.fixture
def backend_api(monkeypatch):
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    for name in list(sys.modules):
        if name.split(".")[0] == "bench_parallel":
            monkeypatch.delitem(sys.modules, name)
    return importlib.import_module("bench_parallel.backend_api")


def test_the_app_identity_is_what_the_backend_reports(backend_api, monkeypatch):
    urls: list[str] = []

    def _get(url: str, **_kw: object) -> _Resp:
        urls.append(url)
        return _Resp({"version": "0.8.0", "git_sha": "abc1234", "build_time": "t", "x": 1})

    monkeypatch.setattr(backend_api.requests, "get", _get)
    got = backend_api.get_app_identity("http://bench:5174/")
    assert urls == ["http://bench:5174/api/version"]
    assert got == {"version": "0.8.0", "git_sha": "abc1234", "build_time": "t"}


def test_an_answer_without_a_version_is_refused(backend_api, monkeypatch):
    monkeypatch.setattr(backend_api.requests, "get", lambda *_a, **_k: _Resp({"status": "ok"}))
    with pytest.raises(RuntimeError, match="no version"):
        backend_api.get_app_identity("http://bench")
