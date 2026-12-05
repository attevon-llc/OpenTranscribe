"""A file the Python path served fails an engine level; the proof lands in ``metrics.json``."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
_UUID = "123e4567-e89b-12d3-a456-426614174000"


def _load(name: str) -> ModuleType:
    sys.path.insert(0, str(_SCRIPTS))
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(str(_SCRIPTS))


@pytest.fixture
def eb() -> ModuleType:
    return _load("bench_parallel.engine_backend")


def test_every_file_on_the_requested_runtime_passes(eb):
    sel = eb.Selection("engine", "parakeet")
    assert eb.asr_provenance_verdict([["ot-engine/scriptrs"], ["ot-engine/scriptrs"]], sel) == "yes"


def test_one_python_served_file_fails_the_level(eb):
    sel = eb.Selection("engine", "whisper")
    rows = [["ot-engine/ct2"], ["faster-whisper"]]
    assert eb.asr_provenance_verdict(rows, sel) == "fallback"


@pytest.mark.parametrize("rows", [[], [[""]], [[]]])
def test_no_rows_or_an_empty_provider_fails_closed(eb, rows):
    assert eb.asr_provenance_verdict(rows, eb.Selection("engine", "whisper")) == "fallback"


def test_the_wrong_engine_family_runtime_fails(eb):
    sel = eb.Selection("engine", "parakeet")
    assert eb.asr_provenance_verdict([["ot-engine/ct2"]], sel) == "fallback"


def test_a_pinned_runtime_narrows_the_family(eb):
    sel = eb.Selection("engine", "whisper", asr_runtime="native")
    assert eb.asr_provenance_verdict([["ot-engine/ct2"]], sel) == "fallback"
    assert eb.asr_provenance_verdict([["ot-engine/native"]], sel) == "yes"


def test_the_python_backend_and_external_family_assert_nothing_about_asr(eb):
    assert eb.asr_provenance_verdict([["faster-whisper"]], eb.Selection("python")) == "yes"
    assert eb.asr_provenance_verdict([["assemblyai"]], eb.Selection("engine", "external")) == "yes"


def test_the_query_is_restricted_to_this_runs_files_and_rejects_injection(eb):
    assert _UUID in eb.asr_provenance_sql([_UUID])
    with pytest.raises(ValueError):
        eb.asr_provenance_sql(["x'; DROP TABLE media_file; --"])


def test_metrics_json_records_selection_identity_and_verdict(tmp_path, capsys):
    report_files = _load("bench_parallel.report_files")
    models = _load("bench_parallel.models")
    batch = models.BatchResult(batch_size=1, wall_start=0.0, wall_end=10.0, wall_elapsed=10.0)
    batch.file_results.append(models.FileResult(_UUID, "a.wav", 100.0, status="completed"))
    meta = {
        "selection": {"pipeline_backend": "engine", "asr_family": "whisper"},
        "identity": {"commit": "abc", "gpu": {"name": "X", "pci_bus_id": "00000000:41:00.0"}},
        "asr_provenance": "fallback",
    }
    report_files.write_reports([batch], tmp_path, run_label="t", run_meta=meta)
    doc = json.loads((tmp_path / "metrics.json").read_text())
    assert {k: doc[k] for k in meta} == meta
