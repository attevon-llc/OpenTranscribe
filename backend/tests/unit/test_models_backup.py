"""Plan, secret exclusion, verification and card rendering of scripts/ops/models-backup.py."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "ops" / "models-backup.py"
spec = importlib.util.spec_from_file_location("models_backup", SCRIPT)
assert spec is not None and spec.loader is not None
mb = importlib.util.module_from_spec(spec)
sys.modules["models_backup"] = mb
spec.loader.exec_module(mb)

REV = "a" * 40


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@pytest.fixture
def cache(tmp_path):
    c = tmp_path / "cache"
    hub = c / "whisper-hf" / REV
    hub.mkdir(parents=True)
    (hub / "model.safetensors").write_bytes(b"weights")
    (hub / "token").write_text("SECRET")
    (hub / "x.pem").write_text("SECRET")
    exp = c / "whisper-native" / "whisper-tiny" / REV
    exp.mkdir(parents=True)
    (exp / "weights.safetensors").write_bytes(b"w")
    (exp / "manifest.json").write_text(json.dumps({"dtype": "f16"}))
    i8 = c / "whisper-native" / "whisper-tiny" / (REV + "-i8")
    i8.mkdir()
    (i8 / "manifest.json").write_text(json.dumps({"dtype": "i8"}))
    return c


MANIFEST = {
    "sets": {
        "whisper-tiny-native": {
            "repository": "openai/whisper-tiny",
            "revision": REV,
            "dir": "whisper-hf",
            "license": "Apache-2.0",
            "files": [{"name": "model.safetensors", "sha256": sha(b"weights")}],
        },
        "absent-set": {
            "repository": "x/y",
            "revision": "b" * 40,
            "dir": "nowhere",
            "license": "MIT",
        },
    }
}


def test_discover_skips_secrets_absent_sets_and_groups_export_revisions(cache):
    units = {u.name: u for u in mb.discover(cache, MANIFEST)}
    assert set(units) == {"whisper-tiny-native", "whisper-tiny-engine-export"}
    assert units["whisper-tiny-native"].revs[0].files == ["model.safetensors"]
    assert [r.revision for r in units["whisper-tiny-engine-export"].revs] == [REV, REV + "-i8"]


def test_select_rejects_unknown(cache):
    units = mb.discover(cache, MANIFEST)
    assert [u.name for u in mb.select(units, "whisper-tiny-native")] == ["whisper-tiny-native"]
    with pytest.raises(SystemExit):
        mb.select(units, "nope")


def _args(cache, dest, dry):
    import argparse

    return argparse.Namespace(cache=cache, dest=dest, sets="all", dry_run=dry, docs=None)


def _repo(tmp_path, monkeypatch):
    (tmp_path / "engine/models").mkdir(parents=True)
    (tmp_path / "engine/models/manifest.toml").write_text(
        f'''[sets.whisper-tiny-native]
repository = "openai/whisper-tiny"
revision = "{REV}"
dir = "whisper-hf"
license = "Apache-2.0"
[[sets.whisper-tiny-native.files]]
name = "model.safetensors"
sha256 = "{sha(b"weights")}"
'''
    )
    (tmp_path / "engine/Cargo.toml").write_text('version = "9.9.9"\n')
    monkeypatch.setattr(mb, "REPO", tmp_path)


def test_dry_run_writes_nothing(cache, tmp_path, monkeypatch, capsys):
    _repo(tmp_path, monkeypatch)
    dest = tmp_path / "dest"
    assert mb.run(_args(cache, dest, True)) == 0
    assert not dest.exists()
    assert "whisper-tiny-native/" + REV in capsys.readouterr().out


def test_real_run_copies_verifies_and_never_copies_secrets(cache, tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch)
    dest = tmp_path / "dest"
    assert mb.run(_args(cache, dest, False)) == 0
    assert (dest / "whisper-tiny-native" / REV / "model.safetensors").read_bytes() == b"weights"
    assert not (dest / "whisper-tiny-native" / REV / "token").exists()
    assert not (dest / "whisper-tiny-native" / REV / "x.pem").exists()
    assert "whisper-tiny-engine-export" in (dest / "README.md").read_text()
    card = (dest / "whisper-tiny-engine-export" / "MODEL_CARD.md").read_text()
    assert "export-whisper --model whisper-tiny --dtype i8" in card
    assert "not measured yet" in card


def test_corrupt_source_fails_verification(cache, tmp_path, monkeypatch):
    _repo(tmp_path, monkeypatch)
    (cache / "whisper-hf" / REV / "model.safetensors").write_bytes(b"corrupt")
    assert mb.run(_args(cache, tmp_path / "dest", False)) == 1


def test_card_names_nvidia_licence_and_results():
    unit = mb.Unit("nemotron-x", "hub", "nemotron-x")
    rev = mb.Rev("r1", Path("/nonexistent"), [])
    sset = {
        "repository": "nvidia/x",
        "revision": "r1",
        "license": "LicenseRef-NVIDIA-Open-Model-License",
        "acceptance": {
            "licence_id": "nvidia-open-model-license",
            "file": "README.md",
            "url": "https://nvidia.example/l",
        },
    }
    card = mb.render_card(
        unit,
        sset,
        [(rev, {"README.md": "ab" * 32}, "F16")],
        commit="c0ffee",
        version="1",
        results=["`d.md`: | x | WER 5.1 |"],
    )
    assert "nvidia-open-model-license" in card and "https://nvidia.example/l" in card
    assert "WER 5.1" in card and "not measured yet" not in card


def test_safetensors_dtype_reads_header_and_tolerates_junk(tmp_path):
    hdr = json.dumps({"a": {"dtype": "F16"}, "b": {"dtype": "F16"}, "c": {"dtype": "F32"}}).encode()
    f = tmp_path / "m.safetensors"
    f.write_bytes(len(hdr).to_bytes(8, "little") + hdr)
    assert mb.safetensors_dtype(f) == "F16/F32"
    f.write_bytes(b"weights")
    assert mb.safetensors_dtype(f) == "unknown"
