"""Behavior of ``scripts/guards/check_layout.py``: planted layout violations fail, the real tree passes."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.support._guard_harness import REPO
from tests.unit.support._guard_harness import load_guard
from tests.unit.support._guard_harness import make_tree

guard = load_guard("check_layout")


def _git_tree(tmp_path: Path, files: list[str]) -> Path:
    root = make_tree(tmp_path / "repo", dict.fromkeys(files, "x\n"))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


def _run(root: Path, rule: str, baseline: Path, *extra: str) -> int:
    code: int = guard.main(
        ["--rule", rule, "--root", str(root), "--baseline", str(baseline), *extra]
    )
    return code


CLEAN = [
    "README.md",
    "backend/app/services/audio/__init__.py",
    "backend/app/services/audio/probe.py",
    "backend/app/services/CLAUDE.md",
    "backend/app/main.py",
]


@pytest.mark.parametrize(
    ("rule", "planted"),
    [
        ("backend", "backend/app/services/new_flat_module.py"),
        ("root", "stray-notes.md"),
        ("backend", "backend/app/services/audio/Bad-Name.py"),
        ("backend", "backend/app/new_top_level/__init__.py"),
    ],
)
def test_planted_layout_violation_fails_and_names_the_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rule: str, planted: str
) -> None:
    root = _git_tree(tmp_path, [*CLEAN, planted])
    baseline = tmp_path / "baseline.txt"
    assert _run(root, rule, baseline) == 1
    assert planted.split("/")[0] in capsys.readouterr().err


def test_the_failure_names_the_exact_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _git_tree(tmp_path, [*CLEAN, "backend/app/services/new_flat_module.py"])
    assert _run(root, "backend", tmp_path / "b.txt") == 1
    assert "backend/app/services/new_flat_module.py" in capsys.readouterr().err


def test_clean_tree_passes(tmp_path: Path) -> None:
    root = _git_tree(tmp_path, CLEAN)
    assert _run(root, "backend", tmp_path / "b.txt") == 0
    assert _run(root, "root", tmp_path / "r.txt") == 0


def test_domain_folder_without_init_and_tasks_base_fail(tmp_path: Path) -> None:
    root = _git_tree(
        tmp_path, [*CLEAN, "backend/app/tasks/jobs/run.py", "backend/app/tasks/base.py"]
    )
    found = guard.rule_backend(["backend/app/tasks/jobs/run.py", "backend/app/tasks/base.py"])
    assert set(found) == {"backend/app/tasks/jobs", "backend/app/tasks/base.py"}
    assert _run(root, "backend", tmp_path / "b.txt") == 1


def test_scripts_loose_file_and_mixed_style_name_fail() -> None:
    found = guard.rule_scripts(
        [
            "scripts/README.md",
            "scripts/loose.sh",
            "scripts/dev/ok-name.sh",
            "scripts/dev/mixed-style_name.sh",
            "scripts/pkg/__init__.py",
            "scripts/pkg/bad-module.py",
        ]
    )
    assert set(found) == {
        "scripts/loose.sh",
        "scripts/dev/mixed-style_name.sh",
        "scripts/pkg/bad-module.py",
    }


def test_frontend_and_tests_rules() -> None:
    assert set(
        guard.rule_frontend(
            [
                "frontend/src/components/Flat.svelte",
                "frontend/src/components/legal-hold/A.svelte",
                "frontend/src/components/ui/B.svelte",
                "frontend/src/app.html",
                "frontend/src/stray.test.ts",
                "frontend/stray.json",
                # Contract C20: the overlay imports these by alias, so they stay flat.
                "frontend/src/lib/axios.ts",
                "frontend/src/lib/axios.serverBusy.test.ts",
                "frontend/src/lib/edition.ts",
                "frontend/src/stores/toast.ts",
                "frontend/src/stores/toast.test.ts",
                "frontend/src/stores/settingsModalStore.ts",
                # Not the contract: another name, or the right name in the wrong layer.
                "frontend/src/lib/axiosHelpers.ts",
                "frontend/src/stores/axios.ts",
                "frontend/src/components/toast.ts",
            ]
        )
    ) == {
        "frontend/src/components/Flat.svelte",
        "frontend/src/components/legal-hold",
        "frontend/src/stray.test.ts",
        "frontend/stray.json",
        "frontend/src/lib/axiosHelpers.ts",
        "frontend/src/stores/axios.ts",
        "frontend/src/components/toast.ts",
    }
    assert set(
        guard.rule_tests(
            [
                "backend/tests/unit/conftest.py",
                "backend/tests/unit/test_x.py",
                "backend/tests/unit/auth/test_y.py",
                "backend/tests/test_z.py",
                "backend/tests/e2e/test_w.py",
                "backend/tests/shard_manifest.py",
                "backend/tests/.env.test.example",
            ]
        )
    ) == {"backend/tests/unit/test_x.py", "backend/tests/test_z.py"}


def test_frontend_convention_and_build_check_dirs_are_allowed() -> None:
    assert (
        guard.rule_frontend(
            [
                "frontend/src/conventions/a.test.ts",
                "frontend/src/build-checks/b.test.ts",
            ]
        )
        == {}
    )


def test_vitest_default_mock_folder_is_allowed_beside_a_frontend_module() -> None:
    # Vitest loads a default mock only from ``__mocks__`` beside the mocked file; a folder with
    # any other non-camelCase name is still a violation (the control).
    assert guard.rule_frontend(
        [
            "frontend/src/lib/__mocks__/axios.ts",
            "frontend/src/stores/__mocks__/toast.ts",
            "frontend/src/stores/__fixtures__/toast.ts",
        ]
    ) == {"frontend/src/stores/__fixtures__": 1}


def test_baselined_violation_passes_and_stale_entry_fails_and_tighten_repairs(
    tmp_path: Path,
) -> None:
    root = _git_tree(tmp_path, [*CLEAN, "stray.md"])
    baseline = tmp_path / "r.txt"
    assert (
        guard.main(
            [
                "--rule",
                "root",
                "--root",
                str(root),
                "--baseline",
                str(baseline),
                "--write-baseline",
                "--reason",
                "a root entry that ROOT-2 moves in phase 2",
            ]
        )
        == 0
    )
    assert _run(root, "root", baseline) == 0
    subprocess.run(["git", "rm", "-q", "-f", "stray.md"], cwd=root, check=True)
    assert _run(root, "root", baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8") == ""
    baseline.write_text("gone.md\t1\ta reason that is real enough\n", encoding="utf-8")
    assert _run(root, "root", baseline) == 1
    assert _run(root, "root", baseline, "--tighten") == 0


def test_unreadable_baseline_exits_2(tmp_path: Path) -> None:
    root = _git_tree(tmp_path, CLEAN)
    baseline = tmp_path / "bad.txt"
    baseline.write_text("not a baseline line\n", encoding="utf-8")
    assert _run(root, "root", baseline) == 2


def test_not_a_git_repo_exits_2(tmp_path: Path) -> None:
    assert _run(tmp_path, "root", tmp_path / "b.txt") == 2


@pytest.mark.parametrize("rule", sorted(guard.RULES))
def test_real_repo_passes_against_committed_baseline(rule: str) -> None:
    assert guard.main(["--rule", rule, "--root", str(REPO)]) == 0


def test_dockleignore_is_no_longer_an_allowed_root_entry(tmp_path: Path) -> None:
    root = _git_tree(tmp_path, [*CLEAN, ".dockleignore"])
    assert _run(root, "root", tmp_path / "baseline.txt") == 1


def test_an_allowlisted_root_entry_passes_and_a_stale_allowlist_line_fails(tmp_path: Path) -> None:
    root = _git_tree(tmp_path, [*CLEAN, "tools/spike/a.rs"])
    allow = root / "scripts" / "guards" / "allowlists" / "layout_root.txt"
    allow.parent.mkdir(parents=True)
    allow.write_text("tools\t1\treasoned-exemption: a benchmark leg runs its binary\n")
    assert _run(root, "root", tmp_path / "baseline.txt") == 0
    subprocess.run(["git", "rm", "-q", "-r", "--cached", "tools"], cwd=root, check=True)
    assert _run(root, "root", tmp_path / "baseline.txt") == 1
