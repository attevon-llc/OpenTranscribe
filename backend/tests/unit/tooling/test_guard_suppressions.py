"""Tests for ``scripts/guards/check_suppressions.py``.

The guard counts suppressions that lack a rule code (and, for ``noqa``, a written reason).
A guard that matches nothing reports a clean tree, so each kind has a must-fire fixture.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

_WHY = "suppression-counts: count at landing, only falls"
_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_suppressions.py"
_BASELINE = _REPO / "scripts" / "guards" / "baselines" / "suppressions.txt"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_suppressions_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None, f"cannot load {_SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()


def _hard(sites: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for site in sites:
        if site.hard:
            counts[site.kind] = counts.get(site.kind, 0) + 1
    return counts


def _hard_py(source: str, rel: str) -> dict[str, int]:
    return _hard(guard.python_sites(source, rel))


def _hard_web(source: str) -> dict[str, int]:
    return _hard(guard.line_sites(source, "frontend/src/x.svelte"))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kind", "line"),
    [
        ("noqa", "x = 1  # noqa\n"),
        ("noqa", "x = 1  # noqa: E501\n"),
        ("noqa", "x = 1  # noqa: BLE001, S110\n"),
        ("noqa", "x = 1  # noqa: S603 # nosec B603\n"),
        ("noqa", "# ruff: noqa\n"),
        ("type-ignore", "x = f()  # type: ignore\n"),
        ("nosec", "x = f()  # nosec\n"),
    ],
)
def test_python_violation_fires(kind: str, line: str) -> None:
    assert _hard_py(line, "f.py").get(kind) == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "line",
    [
        "x = 1  # noqa: E501 - generated URL, cannot wrap\n",
        "x = 1  # noqa: BLE001, S110 best-effort cleanup must not raise\n",
        "x = f()  # type: ignore[assignment]\n",
        "x = f()  # type: ignore[attr-defined, misc]\n",
        "x = f()  # nosec B603\n",
        "x = f()  # nosec: B603\n",
        "x = 1  # an ordinary comment about noqa or type: ignore in prose\n",
    ],
)
def test_python_compliant_passes(line: str) -> None:
    assert _hard_py(line, "f.py") == {}


@pytest.mark.unit
def test_python_strings_are_not_comments() -> None:
    source = 's = "x = 1  # noqa"\nt = """\n# type: ignore\n# nosec\n"""\n'
    assert _hard_py(source, "f.py") == {}


@pytest.mark.unit
def test_python_untokenisable_source_raises() -> None:
    with pytest.raises(guard.bl.ScanError):
        _hard_py("x = (\n", "broken.py")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kind", "source"),
    [
        ("eslint-disable", "/* eslint-disable */\n"),
        ("eslint-disable", "// eslint-disable-next-line\nlet a;\n"),
        ("eslint-disable", "let a; // eslint-disable-line -- because\n"),
        ("eslint-disable", "<!-- eslint-disable -->\n"),
        ("ts-ignore", "// @ts-ignore\nlet a;\n"),
        ("ts-ignore", "/* @ts-ignore */\n"),
        ("svelte-ignore", "<!-- svelte-ignore -->\n"),
    ],
)
def test_web_violation_fires(kind: str, source: str) -> None:
    assert _hard_web(source).get(kind) == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "source",
    [
        "// eslint-disable-next-line @typescript-eslint/no-explicit-any\n",
        "/* eslint-disable no-console */\n",
        "// eslint-disable-line svelte/prefer-svelte-reactivity -- reason\n",
        "<!-- svelte-ignore a11y_autofocus -->\n",
        "<!-- svelte-ignore a11y-click-events-have-key-events -->\n",
        "// eslint-enable\n",
        "// @ts-expect-error library types are wrong\n",
    ],
)
def test_web_compliant_passes(source: str) -> None:
    assert _hard_web(source) == {}


def _tree(tmp_path: Path, files: dict[str, str | bytes]) -> list[str]:
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    return list(files)


@pytest.mark.unit
def test_scan_keys_and_scope(tmp_path: Path) -> None:
    files = _tree(
        tmp_path,
        {
            "backend/app/a.py": "x = 1  # noqa\ny = 2  # noqa\n",
            "frontend/src/lib/a.ts": "// @ts-ignore\n",
            "frontend/src/lib/ok.ts": "// eslint-disable-next-line no-console\n",
            "docs/notes.json": '{"a": "# noqa"}\n',
            "frontend/other/out_of_scope.ts": "// @ts-ignore\n",
        },
    )
    assert guard.scan(tmp_path, files) == {
        "noqa::backend/app/a.py": 2,
        "ts-ignore::frontend/src/lib/a.ts": 1,
    }


@pytest.mark.unit
def test_scan_unreadable_file_fails_closed(tmp_path: Path) -> None:
    files = _tree(tmp_path, {"backend/app/bad.py": b"x = 1  # \xff\xfe\n"})
    with pytest.raises(guard.bl.ScanError):
        guard.scan(tmp_path, files)
    with pytest.raises(guard.bl.ScanError):
        guard.scan(tmp_path, ["backend/app/missing.py"])


def _baselines(tmp_path: Path) -> list[str]:
    return [
        "--baseline",
        str(tmp_path / "base.txt"),
        "--reasons-baseline",
        str(tmp_path / "reasons.txt"),
        "--counts-baseline",
        str(tmp_path / "counts.txt"),
        "--allowlist",
        str(tmp_path / "allow.txt"),
    ]  # fmt: skip - one case per line reads best


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: list[str], *args: str) -> int:
    monkeypatch.setattr(guard, "list_files", lambda _root: files)
    code: int = guard.main(["--root", str(tmp_path), *_baselines(tmp_path), *args])
    return code


@pytest.mark.unit
def test_planted_violation_fails_then_baseline_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _tree(tmp_path, {"backend/app/_probe.py": "x = 1  # noqa\n"})
    assert _run(tmp_path, monkeypatch, files) == 1
    assert (
        _run(
            tmp_path,
            monkeypatch,
            files,
            "--write-baseline",
            "--reason",
            "suppression: reason to be added",
        )
        == 0
    )
    assert _run(tmp_path, monkeypatch, files) == 0
    (tmp_path / "backend/app/_probe.py").write_text(
        "x = 1  # noqa\ny = 1  # noqa\n", encoding="utf-8"
    )
    assert _run(tmp_path, monkeypatch, files) == 1, "growth past the baseline must fail"


@pytest.mark.unit
def test_stale_and_loosened_entries_fail_and_tighten_repairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = _tree(
        tmp_path,
        {
            "backend/app/a.py": "x = 1  # noqa\ny = 1  # noqa\n",
            "backend/app/b.py": "x = 1  # noqa\n",
        },
    )
    assert (
        _run(
            tmp_path,
            monkeypatch,
            files,
            "--write-baseline",
            "--reason",
            "suppression: reason to be added",
        )
        == 0
    )
    (tmp_path / "backend/app/a.py").write_text("x = 1  # noqa\n", encoding="utf-8")  # loosened
    (tmp_path / "backend/app/b.py").write_text("x = 1\n", encoding="utf-8")  # stale
    assert _run(tmp_path, monkeypatch, files) == 1
    err = capsys.readouterr().err
    assert "below the baseline" in err
    assert "stale baseline entry" in err
    assert _run(tmp_path, monkeypatch, files, "--tighten") == 0
    assert _run(tmp_path, monkeypatch, files) == 0
    assert (tmp_path / "base.txt").read_text(encoding="utf-8").count("\n") == 1


@pytest.mark.unit
def test_unreadable_file_exits_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = _tree(tmp_path, {"backend/app/bad.py": b"\xff\xfe"})
    assert _run(tmp_path, monkeypatch, files) == 2


@pytest.mark.unit
def test_real_repo_passes_with_committed_baseline() -> None:
    assert _BASELINE.is_file(), "the committed baseline is missing"
    assert guard.main(["--root", str(_REPO)]) == 0


# (kind, bad file name, bad content, good content): each kind is exercised on disk, alone.
_PER_KIND = [
    ("noqa", "a.py", "x = 1  # noqa\n", "x = 1  # noqa: E501 - generated URL\n"),
    ("noqa", "a.py", "x = 1  # noqa: E501\n", "x = 1  # noqa: E501 - generated URL\n"),
    ("type-ignore", "a.py", "x = f()  # type: ignore\n", "x = f()  # type: ignore[misc]\n"),
    ("nosec", "a.py", "x = f()  # nosec\n", "x = f()  # nosec B603\n"),
    ("eslint-disable", "a.ts", "/* eslint-disable */\n", "/* eslint-disable no-console */\n"),
    (
        "eslint-disable",
        "a.ts",
        "// eslint-disable-next-line\nlet a;\n",
        "// eslint-disable-next-line no-console\nlet a;\n",
    ),
    (
        "eslint-disable",
        "a.svelte",
        "<!-- eslint-disable -->\n",
        "<!-- eslint-disable no-console -->\n",
    ),
    (
        "ts-ignore",
        "a.ts",
        "// @ts-ignore\nlet a;\n",
        "// @ts-expect-error wrong upstream type\nlet a;\n",
    ),
    (
        "svelte-ignore",
        "a.svelte",
        "<!-- svelte-ignore -->\n<p></p>\n",
        "<!-- svelte-ignore a11y_autofocus -->\n<p></p>\n",
    ),
    (
        "svelte-ignore",
        "a.svelte",
        "<!-- svelte-ignore\n-->\n",
        "<!-- svelte-ignore a11y-autofocus -->\n",
    ),
]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kind", "name", "bad", "good"),
    _PER_KIND,
    ids=[f"{k}-{i}" for i, (k, *_r) in enumerate(_PER_KIND)],
)
def test_each_kind_on_disk_fires_alone_and_stays_clean_when_written_properly(
    tmp_path: Path, kind: str, name: str, bad: str, good: str
) -> None:
    prefix = "backend/app/" if name.endswith(".py") else "frontend/src/lib/"
    rel = prefix + name
    files = _tree(tmp_path, {rel: bad})
    assert guard.scan(tmp_path, files) == {f"{kind}::{rel}": 1}
    (tmp_path / rel).write_text(good, encoding="utf-8")
    assert guard.scan(tmp_path, files) == {}


@pytest.mark.unit
def test_type_ignore_codes_counts_each_code_and_ignores_strings() -> None:
    src = (
        "a = f()  # type: ignore[arg-type]\n"
        "b = g()  # type: ignore[attr-defined, misc]\n"
        "c = h()  # type: ignore[arg-type]  # why\n"
        's = "# type: ignore[assignment]"\n'
        "d = k()  # type: ignore\n"
    )
    assert guard.type_ignore_codes(src, "f.py") == {"arg-type": 2, "attr-defined": 1, "misc": 1}


def _git_tree(tmp_path: Path, body: str) -> Path:
    import subprocess

    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "m.py").write_text(body, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


@pytest.mark.unit
def test_new_type_ignore_fails_and_baselined_one_passes_but_cannot_grow(tmp_path: Path) -> None:
    root = _git_tree(tmp_path, "x = f()  # type: ignore[arg-type]\n")
    base, ti = root / "s.txt", root / "ti.txt"
    base.write_text("")
    ti.write_text("")
    argv = ["--root", str(root), *_baselines(root), "--type-ignore-baseline", str(ti)]
    argv[argv.index("--baseline") + 1] = str(base)
    assert guard.main([*argv, "--write-baseline", "--only", "counts", "--reason", _WHY]) == 0
    assert guard.main(argv) == 1
    ti.write_text("backend/app/m.py::arg-type\t1\treasoned ignore existing at landing\n")
    assert guard.main(argv) == 0
    (root / "backend/app/m.py").write_text(
        "x = f()  # type: ignore[arg-type]\ny = f()  # type: ignore[arg-type]\n", encoding="utf-8"
    )
    assert guard.main(argv) == 1


@pytest.mark.unit
def test_type_ignore_allowlist_entry_passes_and_stale_one_fails(tmp_path: Path) -> None:
    root = _git_tree(tmp_path, "x = f()  # type: ignore[import-untyped]\n")
    base, ti, allow = root / "s.txt", root / "ti.txt", root / "ti_allow.txt"
    base.write_text("")
    ti.write_text("")
    allow.write_text(
        "backend/app/m.py::import-untyped\t1\tstub-gap https://github.com/o/r/issues/1 no stubs\n"
    )
    argv = [
        "--root",
        str(root),
        *_baselines(root),
        "--type-ignore-baseline",
        str(ti),
        "--type-ignore-allowlist",
        str(allow),
    ]  # fmt: skip - one case per line reads best
    assert guard.main([*argv, "--write-baseline", "--only", "counts", "--reason", _WHY]) == 0
    assert guard.main(argv) == 0
    (root / "backend/app/m.py").write_text("x = 1\n", encoding="utf-8")
    assert guard.main(argv) == 1


@pytest.mark.unit
def test_empty_reports_the_baselined_suppression_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = _tree(tmp_path, {"backend/app/_probe.py": "x = 1  # noqa\n"})
    reason = ("--reason", "suppression: reason to be added")
    assert _run(tmp_path, monkeypatch, files, "--write-baseline", *reason) == 0
    before = (tmp_path / "base.txt").read_text(encoding="utf-8")
    assert _run(tmp_path, monkeypatch, files) == 0
    capsys.readouterr()
    assert _run(tmp_path, monkeypatch, files, "--empty") == 1
    captured = capsys.readouterr()
    assert "backend/app/_probe.py" in captured.out + captured.err
    assert (tmp_path / "base.txt").read_text(encoding="utf-8") == before


# --- the kinds XL-S added: a rule and a written reason, in every language -------------------------

_SITE_CASES = [
    # (path, bad source, good source): the bad one has the rule but no reason
    ("a.py", "x = f()  # nosec B603\n", "x = f()  # nosec B603 fixed argv, no user input\n"),
    ("a.py", "x = 1  # fmt: skip\n", "x = 1  # fmt: skip - aligned table reads better\n"),
    ("a.py", "x = 1  # pragma: no cover\n", "x = 1  # pragma: no cover - only on windows\n"),
    ("a.py", "k = 'a'  # gitleaks:allow\n", "k = 'a'  # gitleaks:allow - public test key\n"),
    (
        "a.sh",
        "# shellcheck disable=SC2086\nx $y\n",
        "# shellcheck disable=SC2086 # word split wanted\nx $y\n",
    ),
    (
        "a.sh",
        "# shellcheck disable\nx $y\n",
        "# shellcheck disable=SC2086 # word split wanted\nx $y\n",
    ),
    (
        "Dockerfile",
        "# hadolint ignore=DL3006\nFROM x\n",
        "# base is pinned by the build arg\n# hadolint ignore=DL3006\nFROM x\n",
    ),
    (
        "Dockerfile",
        "# trivy:ignore:AVD-DS-0002\nFROM x\n",
        "# trivy:ignore:AVD-DS-0002 -- test image runs as root\nFROM x\n",
    ),
    (
        "Dockerfile",
        "# dockerfile-exempt:\nFROM x\n",
        "# dockerfile-exempt: upstream uid is fixed\nFROM x\n",
    ),
    ("a.css", "/* stylelint-disable */\n", "/* stylelint-disable color-no-hex -- brand mark */\n"),
    (
        "a.css",
        "/* stylelint-disable color-no-hex */\n",
        "/* stylelint-disable color-no-hex -- brand mark */\n",
    ),
    (
        "a.md",
        "<!-- markdownlint-disable MD033 -->\n",
        "<!-- markdownlint-disable MD033 -- inline html is the point -->\n",
    ),
    (
        "a.ts",
        "// @ts-expect-error\nlet a;\n",
        "// @ts-expect-error library types are wrong\nlet a;\n",
    ),
    (
        "a.ts",
        "// eslint-disable-next-line no-console\n",
        "// eslint-disable-next-line no-console -- cli output\n",
    ),
    ("a.sh", "x $y  # gitleaks:allow\n", "x $y  # gitleaks:allow -- documented placeholder\n"),
]  # fmt: skip - one case per line reads best


def _sites(name: str, source: str) -> list[Any]:
    if name.endswith(".py"):
        return list(guard.python_sites(source, name))
    prefix = "frontend/src/" if name.endswith(".ts") else ""
    return list(guard.line_sites(source, prefix + name))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("name", "bad", "good"),
    _SITE_CASES,
    ids=[f"{n}-{i}" for i, (n, *_r) in enumerate(_SITE_CASES)],
)
def test_unreasoned_site_is_found_and_a_written_reason_clears_it(
    name: str, bad: str, good: str
) -> None:
    found = _sites(name, bad)
    assert found, "the suppression was not seen at all"
    assert all(not s.reasoned for s in found), found
    assert found and all(s.reasoned for s in _sites(name, good)), _sites(name, good)


@pytest.mark.unit
def test_comment_above_is_a_reason() -> None:
    src = "# the sourced file reads this\n# shellcheck disable=SC2034\nA=1\n"
    assert [s.reasoned for s in guard.line_sites(src, "a.sh")] == [True]


@pytest.mark.unit
@pytest.mark.parametrize(
    "above",
    [
        "#!/bin/bash",
        "#!/usr/bin/env bash",
        "# -*- coding: utf-8 -*-",
        "# vim: set ft=sh sw=2 :",
        "# mypy: ignore-errors",
        "# pylint: disable=all",
    ],
)
def test_a_shebang_or_tool_directive_above_is_not_a_reason(above: str) -> None:
    src = f"{above}\n# shellcheck disable=SC2086\nx $y\n"
    sites = guard.line_sites(src, "a.sh")
    assert [s.reasoned for s in sites] == [False], sites


@pytest.mark.unit
def test_directive_words_in_strings_and_prose_are_not_suppressions() -> None:
    py = 's = "# fmt: skip"\nt = """\n# shellcheck disable=SC1\n# pragma: no cover\n"""\n'
    assert guard.python_sites(py, "a.py") == []
    assert guard.line_sites("Prose about fmt: skip and shellcheck disable.\n", "a.sh") == []


@pytest.mark.unit
def test_rust_expect_counts_outside_test_code_only() -> None:
    src = '#[expect(dead_code, reason = "x")]\nfn a() {}\n#[cfg(test)]\nmod t {\n#[expect(unused)]\n}\n'
    assert len(guard.line_sites(src, "engine/crates/c/src/lib.rs")) == 1
    assert guard.line_sites(src, "engine/crates/c/tests/it.rs") == []


@pytest.mark.unit
def test_tree_of_names_the_tree() -> None:
    assert guard.tree_of("backend/app/a.py") == "backend/app"
    assert guard.tree_of("backend/alembic/a.py") == "backend/other"
    assert guard.tree_of("engine/xtask/a.rs") == "engine/crates"
    assert guard.tree_of("opentr.sh") == "repo"


@pytest.mark.unit
def test_unreasoned_site_fails_naming_file_and_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = _tree(tmp_path, {"scripts/x.sh": "# shellcheck disable=SC2086\nx $y\n"})
    assert _run(tmp_path, monkeypatch, files) == 1
    assert "[reason] shellcheck-disable::scripts/x.sh" in capsys.readouterr().err
    (tmp_path / "scripts/x.sh").write_text("# shellcheck disable=SC2086 # split wanted\nx $y\n")
    assert _run(tmp_path, monkeypatch, files) == 1  # reasoned now, but still a new suppression
    err = capsys.readouterr().err
    assert "[reason]" not in err
    assert "[count] shellcheck-disable::scripts" in err


@pytest.mark.unit
def test_new_reasoned_suppression_needs_an_allowlist_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ok = "# shellcheck disable=SC2086 # split wanted\nx $y\n"
    files = _tree(tmp_path, {"scripts/x.sh": ok})
    write = ("--write-baseline", "--only", "counts", "--reason", _WHY)
    assert _run(tmp_path, monkeypatch, files, *write) == 0
    assert _run(tmp_path, monkeypatch, files) == 0
    (tmp_path / "scripts/y.sh").write_text(ok)
    files.append("scripts/y.sh")
    assert _run(tmp_path, monkeypatch, files) == 1
    allow = tmp_path / "allow.txt"
    allow.write_text(
        "shellcheck-disable::scripts\t1\tphase-review y.sh mirrors x.sh for the installer\n"
    )
    assert _run(tmp_path, monkeypatch, files) == 0
    (tmp_path / "scripts/y.sh").write_text("x $y\n")
    assert _run(tmp_path, monkeypatch, files) == 1, (
        "an allowlist entry with no suppression is stale"
    )


@pytest.mark.unit
def test_empty_prints_the_true_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    files = _tree(tmp_path, {"scripts/x.sh": "# shellcheck disable=SC2086 # split wanted\nx $y\n"})
    write = ("--write-baseline", "--only", "counts", "--reason", _WHY)
    assert _run(tmp_path, monkeypatch, files, *write) == 0
    assert _run(tmp_path, monkeypatch, files) == 0
    assert _run(tmp_path, monkeypatch, files, "--empty") == 1
    assert "[count] shellcheck-disable::scripts: 1" in capsys.readouterr().err


@pytest.mark.unit
def test_given_files_are_checked_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = _tree(
        tmp_path,
        {"backend/app/bad.py": "x = 1  # noqa\n", "backend/app/ok.py": "x = 1\n"},
    )
    assert _run(tmp_path, monkeypatch, files, "backend/app/bad.py") == 1
    assert _run(tmp_path, monkeypatch, files, "backend/app/ok.py") == 0, (
        "a violation in a file that was not given is the push stage's to report"
    )
    assert _run(tmp_path, monkeypatch, files) == 1


@pytest.mark.unit
def test_given_files_ignore_stale_baseline_rows_of_other_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _tree(
        tmp_path,
        {"backend/app/old.py": "x = 1  # noqa\n", "backend/app/ok.py": "x = 1\n"},
    )
    write = ("--write-baseline", "--reason", "suppression: written before the rule existed")
    assert _run(tmp_path, monkeypatch, files, *write) == 0
    (tmp_path / "backend/app/old.py").write_text("x = 1\n")
    assert _run(tmp_path, monkeypatch, files, "backend/app/ok.py") == 0
    assert _run(tmp_path, monkeypatch, files, "backend/app/old.py") == 1, (
        "the given file's own stale row is reported"
    )


@pytest.mark.unit
def test_given_files_count_the_tree_only_when_a_file_gained_a_suppression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ok = "# shellcheck disable=SC2086 # split wanted\nx $y\n"
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    files = _tree(tmp_path, {"scripts/x.sh": ok, "scripts/y.sh": "echo hi\n"})
    write = ("--write-baseline", "--only", "counts", "--reason", _WHY)
    assert _run(tmp_path, monkeypatch, files, *write) == 0
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "base"], check=True)
    (tmp_path / "scripts/x.sh").write_text(ok + "echo more\n")
    assert _run(tmp_path, monkeypatch, files, "scripts/x.sh") == 0
    (tmp_path / "scripts/y.sh").write_text(ok)
    assert _run(tmp_path, monkeypatch, files, "scripts/y.sh") == 1, (
        "a second suppression of the kind is a new count and needs an allowlist entry"
    )


@pytest.mark.unit
def test_given_files_refuse_tighten_and_write_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _tree(tmp_path, {"backend/app/ok.py": "x = 1\n"})
    assert _run(tmp_path, monkeypatch, files, "backend/app/ok.py", "--tighten") == 2


@pytest.mark.unit
def test_mypy_file_pragma_is_counted_as_its_own_kind() -> None:
    sites = guard.python_sites("# mypy: disable-error-code=attr-defined\nx = 1\n", "t.py")
    assert [site.kind for site in sites] == ["mypy-pragma"]
    assert not guard.python_sites("x = 'mypy: disable-error-code=misc'\n", "t.py")


@pytest.mark.unit
def test_nosec_for_a_skipped_bandit_id_is_reported_dead() -> None:
    line = "import subprocess  # nosec B404 -- fixed argv\n"
    skipped = frozenset({"B404"})
    assert _hard(guard.python_sites(line, "f.py", skipped)) == {"nosec-dead": 1}
    assert _hard(guard.python_sites(line, "f.py")) == {}
    live = "x = f()  # nosec B603 -- fixed argv\n"
    assert _hard(guard.python_sites(live, "f.py", skipped)) == {}


@pytest.mark.unit
def test_bandit_skips_are_read_from_the_repo_config() -> None:
    assert "B404" in guard.bandit_skips(_REPO)
