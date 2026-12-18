"""Tests for ``scripts/guards/check_buf_lint.py`` (the buf lint ratchet over engine/proto).

The guard shells out to ``buf``; these tests put a fake ``buf`` executable that prints canned
JSON findings on PATH, so they need neither the real binary nor the network. A separate check
runs the committed baseline against the committed proto text when the real pinned ``buf`` is
installed.
"""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "guards" / "check_buf_lint.py"
REASON = "contract names predate buf lint"


def _load():
    spec = importlib.util.spec_from_file_location("_check_buf_lint_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()

FINDING = {
    "path": "engine/proto/ot_engine/v1/engine.proto",
    "start_line": 59,
    "type": "SERVICE_SUFFIX",
    "message": 'Service name "Jobs" should be suffixed with "Service".',
}


def _fake_buf(directory: Path, findings: list[dict[str, object]], version: str) -> None:
    """Install a ``buf`` that answers ``--version`` and prints ``findings`` for ``lint``."""
    body = "\n".join(json.dumps(f) for f in findings)
    script = directory / "buf"
    script.write_text(
        "#!/bin/bash\n"
        f'if [[ "$1" == "--version" ]]; then echo "{version}"; exit 0; fi\n'
        f"cat <<'JSON'\n{body}\nJSON\n"
        f"exit {100 if findings else 0}\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def _repo(tmp_path: Path, findings: list[dict[str, object]], version: str | None = None) -> Path:
    root = tmp_path / "repo"
    module = root / "engine" / "proto"
    module.mkdir(parents=True)
    (module / "buf.yaml").write_text("version: v2\n", encoding="utf-8")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    _fake_buf(bindir, findings, version or guard.PINNED_BUF)
    return root


def _run(root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *extra: str) -> int:
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    code: int = guard.main(["--root", str(root), "--baseline", str(root / "b.txt"), *extra])
    return code


def test_new_finding_fails_against_an_empty_baseline(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [FINDING])
    assert _run(root, monkeypatch, tmp_path) == 1
    assert "new violation" in capsys.readouterr().err


def test_baselined_finding_passes_and_a_second_one_fails(tmp_path, monkeypatch):
    root = _repo(tmp_path, [FINDING])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    assert _run(root, monkeypatch, tmp_path) == 0
    other = {**FINDING, "message": 'Service name "Media" should be suffixed with "Service".'}
    _fake_buf(tmp_path / "bin", [FINDING, other], guard.PINNED_BUF)
    assert _run(root, monkeypatch, tmp_path) == 1


def test_line_numbers_do_not_change_the_key(tmp_path, monkeypatch):
    root = _repo(tmp_path, [FINDING])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    _fake_buf(tmp_path / "bin", [{**FINDING, "start_line": 400}], guard.PINNED_BUF)
    assert _run(root, monkeypatch, tmp_path) == 0


def test_fixed_finding_leaves_a_stale_baseline_entry_that_tighten_removes(tmp_path, monkeypatch):
    root = _repo(tmp_path, [FINDING])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    _fake_buf(tmp_path / "bin", [], guard.PINNED_BUF)
    assert _run(root, monkeypatch, tmp_path, "--tighten") == 0
    assert (root / "b.txt").read_text(encoding="utf-8").strip() == ""


def test_wrong_buf_version_is_an_error_not_a_pass(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [], version="0.0.1")
    assert _run(root, monkeypatch, tmp_path) == 2
    assert "required" in capsys.readouterr().err


def test_missing_buf_is_an_error_not_a_pass(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [])
    (tmp_path / "bin" / "buf").unlink()
    assert _run(root, monkeypatch, tmp_path) == 2
    assert "not on PATH" in capsys.readouterr().err


def test_output_that_is_not_json_findings_is_an_error(tmp_path, monkeypatch):
    root = _repo(tmp_path, [])
    (tmp_path / "bin" / "buf").write_text(
        '#!/bin/bash\nif [[ "$1" == "--version" ]]; then echo "'
        + guard.PINNED_BUF
        + '"; exit 0; fi\necho "not json"\nexit 100\n',
        encoding="utf-8",
    )
    assert _run(root, monkeypatch, tmp_path) == 2


def test_write_baseline_without_a_real_reason_is_refused(tmp_path, monkeypatch):
    root = _repo(tmp_path, [FINDING])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", "todo") == 2


def test_empty_reports_the_baselined_finding_and_writes_nothing(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [FINDING])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    before = (root / "b.txt").read_text(encoding="utf-8")
    assert _run(root, monkeypatch, tmp_path) == 0
    capsys.readouterr()
    assert _run(root, monkeypatch, tmp_path, "--empty") == 1
    assert "new violation" in capsys.readouterr().err
    assert (root / "b.txt").read_text(encoding="utf-8") == before
