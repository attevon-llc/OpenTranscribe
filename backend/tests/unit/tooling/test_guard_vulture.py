"""Behavioural tests for ``scripts/guards/check_vulture.py``.

Each case builds a throwaway tree and runs the real guard (and so the real, pinned vulture)
against it, so a guard that scans nothing, ignores the whitelist or lets a registered route
count as dead fails here.
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest

from tests.unit.tooling._guard_harness import GUARDS_DIR
from tests.unit.tooling._guard_harness import load_guard
from tests.unit.tooling._guard_harness import target_tree

guard = load_guard("check_vulture.py")

UNUSED = "def _unused_probe_function():\n    pass\n"
KEY = "backend/app/_probe.py::function::_unused_probe_function"
TAGGED_WHITELIST = (
    "from types import SimpleNamespace\n_ = SimpleNamespace()\nW = (\n"
    "    # [test-observation] a unit test asserts the invariant through this helper\n"
    "    _._unused_probe_function,\n)\n"
)
REASON = "residual after the dead-code pass; delete or whitelist when touched"


def _tree(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    return target_tree(tmp_path, guard.TARGETS, files)


def _run(root: Path, baseline: str = "", *extra: str, stale: str = "") -> int:
    path = root / "baseline.txt"
    path.write_text(baseline, encoding="utf-8")
    stale_path = root / "stale.txt"
    stale_path.write_text(stale, encoding="utf-8")
    code: int = guard.main(
        [
            "--root",
            str(root),
            "--baseline",
            str(path),
            "--stale-baseline",
            str(stale_path),
            *extra,
        ]
    )
    return code


def test_planted_unused_function_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    assert _run(root) == 1
    assert f"{KEY}: 1 finding(s) (new violation" in capsys.readouterr().err


def test_generated_engine_stubs_are_not_scanned(tmp_path: Path) -> None:
    # grpcio-tools output (scripts/build/gen-engine-proto.sh) defines servicers nobody calls by name.
    root = _tree(tmp_path, {"backend/app/engine_client/_gen/engine_pb2_grpc.py": UNUSED})
    assert _run(root) == 0


def test_used_function_passes(tmp_path: Path) -> None:
    body = "def helper():\n    return 1\n\n\nVALUE = helper()\n"
    root = _tree(tmp_path, {"backend/app/ok.py": body})
    assert _run(root) == 0


def test_whitelisted_name_passes(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "backend/app/_probe.py": UNUSED,
            guard.WHITELIST: TAGGED_WHITELIST,
        },
    )
    assert _run(root) == 0


#: The whitelisted function has a caller, so vulture reports nothing without the whitelist.
CALLED = UNUSED + "\n\n_unused_probe_function()\n"
STALE_KEY = f"{guard.WHITELIST}::whitelist::_unused_probe_function"
STALE_REASON = "stale when the whitelist check landed; the owner of the whitelist deletes it"


def test_whitelisted_name_that_is_no_longer_needed_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, {"backend/app/_probe.py": CALLED, guard.WHITELIST: TAGGED_WHITELIST})
    assert _run(root) == 1
    err = capsys.readouterr().err
    assert "stale entry in scripts/guards/vulture_whitelist.py" in err
    assert f"{STALE_KEY}: 1 stale whitelist entry (new violation" in err


def test_baselined_stale_name_passes_and_tighten_drops_it_once_deleted(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/app/_probe.py": CALLED, guard.WHITELIST: TAGGED_WHITELIST})
    baselined = f"{STALE_KEY}\t1\t{STALE_REASON}\n"
    assert _run(root, stale=baselined) == 0
    assert _run(root, "", "--empty", stale=baselined) == 1
    (root / guard.WHITELIST).write_text("W = ()\n", encoding="utf-8")
    assert _run(root, stale=baselined) == 1
    assert _run(root, "", "--tighten", stale=baselined) == 0
    assert (root / "stale.txt").read_text(encoding="utf-8") == ""


def test_whitelisted_attribute_is_needed_though_its_kind_is_not_ratcheted(tmp_path: Path) -> None:
    body = "class Box:\n    def __init__(self) -> None:\n        self.unread_attr = 1\n\n\nBox()\n"
    whitelist = TAGGED_WHITELIST.replace("_unused_probe_function", "unread_attr")
    root = _tree(tmp_path, {"backend/app/_probe.py": body, guard.WHITELIST: whitelist})
    assert _run(root) == 0


def test_decorated_route_handler_passes(tmp_path: Path) -> None:
    body = (
        "from fastapi import APIRouter\n\nrouter = APIRouter()\n\n\n"
        "@router.get('/x')\ndef handler():\n    return 1\n"
    )
    root = _tree(tmp_path, {"backend/app/routes.py": body})
    assert _run(root) == 0


def test_baselined_finding_passes_and_extra_one_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    assert _run(root, f"{KEY}\t1\t{REASON}\n") == 0
    (root / "backend/app/_probe.py").write_text(
        UNUSED + "\n\ndef _another_unused():\n    pass\n", encoding="utf-8"
    )
    assert _run(root, f"{KEY}\t1\t{REASON}\n") == 1


def test_stale_entry_fails_and_tighten_repairs(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/app/ok.py": "X = 1\n"})
    stale = f"{KEY}\t1\t{REASON}\n"
    assert _run(root, stale) == 1
    assert _run(root, stale, "--tighten") == 0
    assert (root / "baseline.txt").read_text(encoding="utf-8") == ""


def test_class_body_variable_is_out_of_scope(tmp_path: Path) -> None:
    body = "class Model:\n    never_read_field: int = 0\n\n\nM = Model()\n"
    root = _tree(tmp_path, {"backend/app/m.py": body})
    assert _run(root) == 0


def test_tests_directory_is_not_scanned(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/t.py": UNUSED})
    assert _run(root) == 0


def test_missing_targets_fail_closed(tmp_path: Path) -> None:
    assert _run(tmp_path) == 2


@pytest.mark.parametrize(
    "block",
    [
        "    _._unused_probe_function,\n",
        "    # a plain comment with a long enough explanation but no tag at all\n"
        "    _._unused_probe_function,\n",
        "    # [extension-seam]\n    _._unused_probe_function,\n",
        "    # [extension-seam] too short\n    _._unused_probe_function,\n",
        "    # [other-tag] a long enough reason that names an unknown class of entry\n"
        "    _._unused_probe_function,\n",
    ],
    ids=["no-comment", "no-tag", "no-reason", "short-reason", "unknown-tag"],
)
def test_whitelist_block_without_tag_and_reason_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], block: str
) -> None:
    whitelist = f"from types import SimpleNamespace\n_ = SimpleNamespace()\nW = (\n{block})\n"
    root = _tree(tmp_path, {"backend/app/_probe.py": UNUSED, guard.WHITELIST: whitelist})
    assert _run(root) == 1
    assert "untagged vulture whitelist block" in capsys.readouterr().err


def test_second_block_is_checked_independently(tmp_path: Path) -> None:
    whitelist = (
        "from types import SimpleNamespace\n_ = SimpleNamespace()\nW = (\n"
        "    # [extension-seam] the cloud edition registers this at startup\n"
        "    _._unused_probe_function,\n"
        "    # no tag on this one even though it has a comment\n"
        "    _._another,\n)\n"
    )
    root = _tree(tmp_path, {"backend/app/_probe.py": UNUSED, guard.WHITELIST: whitelist})
    assert _run(root) == 1


def test_shipped_whitelist_is_fully_tagged() -> None:
    path = GUARDS_DIR / "vulture_whitelist.py"
    assert guard.whitelist_problems(path.read_text(encoding="utf-8")) == []


def test_empty_reports_the_baselined_finding_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    baseline = f"{KEY}\t1\t{REASON}\n"
    assert _run(root, baseline) == 0
    capsys.readouterr()
    assert _run(root, baseline, "--empty") == 1
    assert f"{KEY}: 1 finding(s) (new violation" in capsys.readouterr().err
    assert (root / "baseline.txt").read_text(encoding="utf-8") == baseline


def test_the_two_scans_run_at_the_same_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tree(tmp_path, {guard.WHITELIST: TAGGED_WHITELIST})
    # Each scan waits for the other: one that only starts after the first has returned breaks
    # the barrier (the timeout only bounds the failing case, it is not a speed assertion).
    both_in_flight = threading.Barrier(2, timeout=20)

    def fake(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if args == ("--version",):
            return subprocess.CompletedProcess(args, 0, f"vulture {guard.PINNED_VULTURE}\n", "")
        both_in_flight.wait()
        stdout = (
            ""
            if guard.WHITELIST in args
            else ("backend/app/x.py:1: unused function '_unused_probe_function' (60% confidence)\n")
        )
        return subprocess.CompletedProcess(args, 0, stdout, "")

    monkeypatch.setattr(guard, "_vulture", fake)
    assert _run(root) == 0
