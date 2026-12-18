"""Branches that run only when the environment is degraded or incomplete."""

from __future__ import annotations

import sys

import pytest

from tests.fixtures import diarization_scoring


def test_cpwer_names_the_missing_meeteval_dependency(monkeypatch):
    monkeypatch.setitem(sys.modules, "meeteval", None)
    monkeypatch.setitem(sys.modules, "meeteval.wer", None)

    with pytest.raises(ImportError, match="meeteval is required for cpWER"):
        diarization_scoring.cpwer([], [])
