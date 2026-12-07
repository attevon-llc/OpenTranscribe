"""Branches that run only when the environment is degraded or incomplete."""

from __future__ import annotations

import sys

import pytest

from app.utils import diarization_metrics


def test_cpwer_names_the_missing_meeteval_dependency(monkeypatch):
    monkeypatch.setitem(sys.modules, "meeteval", None)
    monkeypatch.setitem(sys.modules, "meeteval.wer", None)

    with pytest.raises(ImportError, match="meeteval is required for cpWER"):
        diarization_metrics.cpwer([], [])
