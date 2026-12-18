"""The live golden generators refuse a reference that is not the pinned one.

``scripts/bench/live_goldens/refs.toml`` pins each reference implementation by commit and by the sha256
of every file a generator loads. A generator that ran against a different file would write goldens
the Rust ports are then "proven" against, so the check has to fail closed.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
GOLDENS = REPO / "scripts" / "bench" / "live_goldens"


def _load_refs():
    spec = importlib.util.spec_from_file_location("live_goldens_refs", GOLDENS / "refs.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


refs = _load_refs()


def _pinned_tree(tmp_path: Path, ref_id: str) -> Path:
    """Writes files whose hashes equal the pins' by patching a copy of refs.toml to the content."""
    ref = refs.load_refs()[ref_id]
    lines = ["schema = 'ot-live-refs/v1'", f"[ref.{ref_id}]", "repo = 'x/y'", "commit = 'c'"]
    lines += ["licence = 'MIT'", f"[ref.{ref_id}.files]"]
    for rel in ref["files"]:
        file = tmp_path / "refs" / ref_id / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"content of {rel}\n")
        lines.append(f"'{rel}' = '{refs.sha256_file(file)}'")
    toml = tmp_path / "refs.toml"
    toml.write_text("\n".join(lines) + "\n")
    return toml


def test_a_file_with_the_pinned_hash_is_accepted(tmp_path):
    toml = _pinned_tree(tmp_path, "silero_vad")

    root = refs.reference_root("silero_vad", tmp_path / "refs", toml)

    assert root == tmp_path / "refs" / "silero_vad"


def test_a_file_whose_hash_differs_is_refused(tmp_path):
    toml = _pinned_tree(tmp_path, "silero_vad")
    (tmp_path / "refs" / "silero_vad" / "src" / "silero_vad" / "utils_vad.py").write_text(
        "edited\n"
    )

    with pytest.raises(refs.RefError, match="utils_vad.py has sha256"):
        refs.reference_root("silero_vad", tmp_path / "refs", toml)


def test_a_missing_file_is_refused(tmp_path):
    toml = _pinned_tree(tmp_path, "silero_vad")
    (tmp_path / "refs" / "silero_vad" / "src" / "silero_vad" / "utils_vad.py").unlink()

    with pytest.raises(refs.RefError, match="is missing"):
        refs.reference_root("silero_vad", tmp_path / "refs", toml)


def test_every_pin_is_a_full_commit_and_a_sha256():
    pins = refs.load_refs()
    assert {"whisper_streaming", "silero_vad", "sherpa_onnx", "diart"} <= set(pins)
    for ref_id, ref in pins.items():
        assert len(ref["commit"]) == 40, ref_id
        assert ref["files"], ref_id
        for rel, digest in ref["files"].items():
            assert len(digest) == 64 and set(digest) <= set("0123456789abcdef"), (ref_id, rel)
