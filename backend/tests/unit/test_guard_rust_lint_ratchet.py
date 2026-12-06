"""Tests for ``scripts/guards/check_rust_lint_ratchet.py`` (rustc lint counts in engine/).

``parse`` is exercised on canned ``cargo --message-format=json`` lines, so the tests need no cargo.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "guards" / "check_rust_lint_ratchet.py"
LINT = "missing_debug_implementations"


def _load():
    spec = importlib.util.spec_from_file_location("_check_rust_lint_ratchet_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()


def _message(path: str, line: int, code: str = LINT, column: int = 1) -> str:
    return json.dumps(
        {
            "reason": "compiler-message",
            "message": {
                "message": "type does not implement `Debug`",
                "code": {"code": code},
                "spans": [
                    {
                        "file_name": path,
                        "line_start": line,
                        "column_start": column,
                        "is_primary": True,
                    }
                ],
            },
        }
    )


def test_counts_unique_spans_per_crate() -> None:
    out = "\n".join(
        [
            _message("crates/ot-engine-core/src/a.rs", 10),
            _message("crates/ot-engine-core/src/a.rs", 10),  # the same span from a test target
            _message("crates/ot-engine-core/src/b.rs", 3),
            _message("crates/ot-engine-vad/src/c.rs", 7),
        ]
    )
    assert guard.parse(out) == {
        f"ot-engine-core::{LINT}": 2,
        f"ot-engine-vad::{LINT}": 1,
    }


def test_other_lints_kernel_sources_and_dependencies_are_not_counted() -> None:
    out = "\n".join(
        [
            _message("crates/ot-engine-core/src/a.rs", 1, code="dead_code"),
            _message("kernels/ot-whisper-kernels/src/x.rs", 1),
            _message("../../kernels/ot-whisper-kernels/src/y.rs", 1),
            _message("/home/user/.cargo/registry/src/dep/src/lib.rs", 1),
            json.dumps({"reason": "compiler-artifact"}),
            "Compiling something",
        ]
    )
    assert guard.parse(out) == {}


def test_unreadable_json_is_an_error_not_a_pass() -> None:
    with pytest.raises(guard.bl.ScanError):
        guard.parse("{not json")
