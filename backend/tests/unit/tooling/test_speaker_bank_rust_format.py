"""The Rust writer and the Python reader agree on the bank's file format (plan A.4.2, RC-0)."""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import store

_FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "speaker_bank"


def test_the_rust_written_format_fixture_is_read_bit_equal():
    """Written by ``cargo test -p ot-engine-diar --test bank_format`` from the same logical content."""
    py_tensors, py_meta = store.read_tensors(_FIXTURES / "py_written.safetensors")
    rs_tensors, rs_meta = store.read_tensors(_FIXTURES / "rust_written.safetensors")
    assert rs_meta == py_meta
    assert set(rs_tensors) == set(py_tensors)
    for name, value in py_tensors.items():
        assert rs_tensors[name].dtype == value.dtype
        assert rs_tensors[name].tobytes() == value.tobytes()
