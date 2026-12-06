"""The engine's provisioning-time conversion (`scripts/model_parity/convert_engine_set.py`, RF-E4).

The conversion itself is replaced by a stub, so these run without torch; what is proven is the
contract around it: a source is loaded only when it is the pinned file, an output is moved into
place only when it is the pinned bytes, and the committed manifest pins what the mirror built.
"""

from __future__ import annotations

import hashlib
import sys
import tomllib
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_DIR = _REPO / "scripts" / "model_parity"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import convert_engine_set as ces

SOURCE = b"pinned pickle bytes"
OUTPUT = b"converted safetensors bytes"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(output: bytes = OUTPUT) -> dict:
    return {
        "sets": {
            "demo": {
                "dir": "demo",
                "revision": "r1",
                "files": [
                    {"name": "pytorch_model.bin", "size": len(SOURCE), "sha256": _sha(SOURCE)}
                ],
                "converted": [
                    {
                        "name": "model.safetensors",
                        "from": ["pytorch_model.bin"],
                        "kind": "pickle-to-safetensors",
                        "size": len(output),
                        "sha256": _sha(output),
                    }
                ],
            }
        }
    }


def _set_dir(root: Path, source: bytes = SOURCE) -> Path:
    directory = root / "demo" / "r1"
    directory.mkdir(parents=True)
    (directory / "pytorch_model.bin").write_bytes(source)
    return directory


class _Stub:
    """A converter that records its calls and writes `data`."""

    def __init__(self, data: bytes = OUTPUT) -> None:
        self.data = data
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, source: Path, target: Path) -> None:
        self.calls.append((source, target))
        target.write_bytes(self.data)


def test_a_source_that_is_not_its_pin_is_never_loaded(tmp_path: Path) -> None:
    _set_dir(tmp_path, source=b"a different pickle")
    stub = _Stub()
    with pytest.raises(ces.ConversionError, match="not the pinned file"):
        ces.convert_set(_manifest(), "demo", tmp_path, converters={"pickle-to-safetensors": stub})
    assert stub.calls == []


def test_the_pinned_output_is_moved_into_place(tmp_path: Path) -> None:
    directory = _set_dir(tmp_path)
    stub = _Stub()
    report = ces.convert_set(
        _manifest(), "demo", tmp_path, converters={"pickle-to-safetensors": stub}
    )
    assert (directory / "model.safetensors").read_bytes() == OUTPUT
    assert not (directory / "model.safetensors.partial").exists()
    assert stub.calls == [
        (directory / "pytorch_model.bin", directory / "model.safetensors.partial")
    ]
    assert report == [
        f"model.safetensors: converted from pytorch_model.bin (sha256 {_sha(OUTPUT)})"
    ]


def test_an_output_that_differs_from_its_pin_is_not_served(tmp_path: Path) -> None:
    directory = _set_dir(tmp_path)
    stub = _Stub(data=b"what another library version wrote")
    with pytest.raises(ces.ConversionError, match="nothing was moved into place"):
        ces.convert_set(_manifest(), "demo", tmp_path, converters={"pickle-to-safetensors": stub})
    assert not (directory / "model.safetensors").exists()
    assert not (directory / "model.safetensors.partial").exists()


def test_a_converted_set_is_kept_and_check_reports_a_missing_one(tmp_path: Path) -> None:
    directory = _set_dir(tmp_path)
    stub = _Stub()
    with pytest.raises(ces.ConversionError, match="not the pinned conversion"):
        ces.convert_set(
            _manifest(), "demo", tmp_path, check=True, converters={"pickle-to-safetensors": stub}
        )
    (directory / "model.safetensors").write_bytes(OUTPUT)
    report = ces.convert_set(
        _manifest(), "demo", tmp_path, check=True, converters={"pickle-to-safetensors": stub}
    )
    assert report == [f"model.safetensors: already converted (sha256 {_sha(OUTPUT)})"]
    assert stub.calls == []


def test_the_engine_manifest_pins_the_mirrors_gliner_conversion() -> None:
    manifest = tomllib.loads((_REPO / "engine" / "models" / "manifest.toml").read_text("utf-8"))
    gliner = manifest["sets"]["gliner-pii"]
    [converted] = gliner["converted"]
    assert converted["from"] == ["pytorch_model.bin"]
    assert converted["kind"] in ces.CONVERTERS
    # `convert_for_mirror.py convert gliner-pii`'s convert.json (torch 2.11.0, safetensors 0.8.0).
    assert converted["sha256"] == "fb7c68d5e0e61d637a468f84a12267388e82a12ff0e6a055139e0d9d4b82f6e4"
    assert converted["size"] == 664_113_304
    assert "pytorch_model.bin" in {f["name"] for f in gliner["files"]}
