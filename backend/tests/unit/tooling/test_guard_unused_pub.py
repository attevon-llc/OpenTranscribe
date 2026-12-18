"""Tests for ``scripts/guards/check_unused_pub.py`` (unused ``pub`` items across engine crates).

A fake ``rust-analyzer`` on PATH answers ``--version`` and, for ``scip``, copies a SCIP index
built in the test (with the guard's own generated protobuf module) to the ``--output`` path.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest
from _guard_harness import load_guard

guard = load_guard("check_unused_pub.py")
scip = guard.load_scip()

LIB_A = "crates/a/src/lib.rs"
LIB_B = "crates/b/src/lib.rs"
TEST_A = "crates/a/tests/it.rs"
SRC_A = (
    "pub fn lonely() {}\n"
    "pub fn shared() {}\n"
    "pub(crate) fn narrow() {}\n"
    "pub struct Thing;\n"
    "impl Thing {\n"
    "    pub fn method(&self) {}\n"
    "}\n"
    "#[cfg(test)]\n"
    "mod tests {\n"
    "    pub fn helper() {}\n"
    "}\n"
)
SYM = "rust-analyzer cargo a 0.1.0 "


def _occ(doc, line, start, end, symbol, *, definition):
    occ = doc.occurrences.add()
    occ.range.extend([line, start, end])
    occ.symbol = symbol
    occ.symbol_roles = 1 if definition else 0


def build_index(*, shared_used_by: str | None = LIB_B, thing_used_by: str | None = None):
    index = scip.Index()
    a = index.documents.add()
    a.relative_path = LIB_A
    _occ(a, 0, 7, 13, f"{SYM}lonely().", definition=True)
    _occ(a, 1, 7, 13, f"{SYM}shared().", definition=True)
    _occ(a, 2, 15, 21, f"{SYM}narrow().", definition=True)
    _occ(a, 3, 11, 16, f"{SYM}Thing#", definition=True)
    _occ(a, 5, 11, 17, f"{SYM}impl#[`Thing`]method().", definition=True)
    _occ(a, 9, 11, 17, f"{SYM}tests/helper().", definition=True)
    _occ(a, 4, 5, 10, f"{SYM}Thing#", definition=False)  # a use inside the library itself
    for symbol, path in ((f"{SYM}shared().", shared_used_by), (f"{SYM}Thing#", thing_used_by)):
        if path is not None:
            doc = next((d for d in index.documents if d.relative_path == path), None)
            if doc is None:
                doc = index.documents.add()
                doc.relative_path = path
            _occ(doc, 0, 0, 3, symbol, definition=False)
    return index


def plant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index, *, version: str = guard.PIN):
    root = tmp_path / "repo"
    engine = root / "engine"
    (engine / "crates/a/src").mkdir(parents=True)
    (engine / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")
    (engine / LIB_A).write_text(SRC_A, encoding="utf-8")
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool = bin_dir / "rust-analyzer"
    tool.write_text(
        "#!/bin/bash\n"
        f'if [[ "$1" == "--version" ]]; then echo "rust-analyzer {version} (abc 2026-07-14)"; exit 0; fi\n'
        'while [[ $# -gt 0 ]]; do [[ "$1" == "--output" ]] && out="$2"; shift; done\n'
        f'cp "{tmp_path / "index.scip"}" "$out"\n',
        encoding="utf-8",
    )
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path / "target"))
    return root


def run(root: Path, *extra: str) -> int:
    code: int = guard.main(["--root", str(root), "--baseline", str(root / "b.txt"), *extra])
    return code


def test_planted_unused_pub_items_fail_and_are_named(tmp_path, monkeypatch, capsys):
    root = plant(tmp_path, monkeypatch, build_index())
    assert run(root) == 1
    err = capsys.readouterr().err
    assert "a::lonely" in err
    assert "a::Thing::method" in err
    assert "a::Thing" in err
    assert "a::shared" not in err  # used from crate b
    assert "a::narrow" not in err  # pub(crate) is not a pub item
    assert "a::tests" not in err and "helper" not in err  # inside a test module


def test_the_same_item_used_from_a_second_crate_passes(tmp_path, monkeypatch):
    index = build_index(thing_used_by=LIB_B)
    # lonely and method stay unused, so record them and check only Thing leaves the findings.
    root = plant(tmp_path, monkeypatch, index)
    assert (
        run(
            root,
            "--write-baseline",
            "--reason",
            "the unused pub items of the engine, RS-4 narrows them",
        )
        == 0
    )
    lines = (root / "b.txt").read_text(encoding="utf-8").splitlines()
    assert sorted(line.split("\t")[0] for line in lines) == ["a::Thing::method", "a::lonely"]
    assert run(root) == 0


def test_a_use_from_the_packages_own_tests_dir_counts(tmp_path, monkeypatch, capsys):
    root = plant(tmp_path, monkeypatch, build_index(shared_used_by=TEST_A))
    assert run(root) == 1
    assert "a::shared" not in capsys.readouterr().err


def test_a_use_inside_the_library_src_does_not_count(tmp_path, monkeypatch, capsys):
    root = plant(tmp_path, monkeypatch, build_index(shared_used_by="crates/a/src/other.rs"))
    assert run(root) == 1
    assert "a::shared" in capsys.readouterr().err


def test_stale_baseline_line_fails_and_tighten_repairs_it(tmp_path, monkeypatch):
    root = plant(tmp_path, monkeypatch, build_index())
    reason = "the unused pub items of the engine, RS-4 narrows them"
    assert run(root, "--write-baseline", "--reason", reason) == 0
    with (root / "b.txt").open("a", encoding="utf-8") as handle:
        handle.write(f"a::gone\t1\t{reason}\n")
    assert run(root) == 1
    assert run(root, "--tighten") == 0
    assert run(root) == 0


def test_empty_reports_baselined_findings_and_writes_nothing(tmp_path, monkeypatch):
    root = plant(tmp_path, monkeypatch, build_index())
    assert run(root, "--write-baseline", "--reason", "the unused pub items, RS-4 narrows them") == 0
    before = (root / "b.txt").read_text(encoding="utf-8")
    assert run(root) == 0
    assert run(root, "--empty") == 1
    assert (root / "b.txt").read_text(encoding="utf-8") == before


def test_wrong_tool_version_exits_2(tmp_path, monkeypatch):
    root = plant(tmp_path, monkeypatch, build_index(), version="0.0.1")
    assert run(root) == 2


def test_missing_tool_exits_2(tmp_path, monkeypatch):
    root = plant(tmp_path, monkeypatch, build_index())
    (tmp_path / "bin" / "rust-analyzer").unlink()
    assert run(root) == 2


def test_an_index_without_documents_exits_2(tmp_path, monkeypatch):
    root = plant(tmp_path, monkeypatch, scip.Index())
    assert run(root) == 2


def _allow(root: Path, text: str) -> None:
    path = root / "scripts/guards/allowlists/rust_unused_pub.txt"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")


def test_an_allowlisted_public_signature_item_passes_and_the_rest_still_fail(
    tmp_path, monkeypatch, capsys
):
    root = plant(tmp_path, monkeypatch, build_index())
    _allow(root, "a::Thing\t1\tpublic-signature: the return type of a::shared\n")
    assert run(root, "--empty") == 1
    err = capsys.readouterr().err
    assert "a::lonely" in err
    assert "a::Thing::method" in err
    assert "a::Thing: " not in err
    _allow_all = (
        "a::Thing\t1\tpublic-signature: the return type of a::shared\n"
        "a::Thing::method\t1\tpublic-signature: named by a::shared\n"
        "a::lonely\t1\tpublic-signature: named by a::shared\n"
    )
    (root / "scripts/guards/allowlists/rust_unused_pub.txt").write_text(_allow_all, "utf-8")
    assert run(root, "--empty") == 0


def test_a_stale_allowlist_line_fails(tmp_path, monkeypatch, capsys):
    root = plant(tmp_path, monkeypatch, build_index(thing_used_by=LIB_B))
    _allow(root, "a::Thing\t1\tpublic-signature: the return type of a::shared\n")
    assert run(root, "--empty") == 1
    assert "a::Thing: stale allowlist entry" in capsys.readouterr().err


def test_an_allowlist_reason_without_its_class_exits_2(tmp_path, monkeypatch, capsys):
    root = plant(tmp_path, monkeypatch, build_index())
    _allow(root, "a::Thing\t1\tit is fine\n")
    assert run(root) == 2
    assert "public-signature" in capsys.readouterr().err


def test_a_use_from_a_module_of_the_packages_binary_counts(tmp_path, monkeypatch, capsys):
    """``src/main.rs`` is another crate: its ``mod cli;`` is not library code."""
    root = plant(tmp_path, monkeypatch, build_index(shared_used_by="crates/a/src/cli.rs"))
    src = root / "engine/crates/a/src"
    (src / "main.rs").write_text("mod cli;\nfn main() {}\n", encoding="utf-8")
    assert run(root) == 1
    assert "a::shared" not in capsys.readouterr().err
    # The same file declared by the library too is library code: the use no longer counts.
    (src / "lib.rs").write_text("mod cli;\n" + SRC_A, encoding="utf-8")
    index = build_index(shared_used_by="crates/a/src/cli.rs")
    for doc in index.documents:
        if doc.relative_path == LIB_A:
            for occ in doc.occurrences:
                if occ.symbol_roles == 1:
                    occ.range[0] += 1
    (tmp_path / "index.scip").write_bytes(index.SerializeToString())
    assert run(root) == 1
    assert "a::shared" in capsys.readouterr().err
