"""Tests for ``scripts/guards/check_naming_leaks.py``.

The plants are built at run time from the encoded identifier, so this file never spells it.
"""

from __future__ import annotations

import base64
import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_naming_leaks.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_naming_leaks_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None, f"cannot load {_SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()
_PRIVATE = base64.b64decode("c3VwZXJzdHVkaW8=").decode()
_VENDOR = "".join(["cler", "k"])


def _tree(tmp_path: Path, files: dict[str, str], allow: str = "") -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rel, text in files.items():
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    (tmp_path / "backend/app").mkdir(parents=True, exist_ok=True)
    allow_file = tmp_path / "allow.txt"
    allow_file.write_text(allow)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    return tmp_path


def _run(root: Path, *extra: str) -> int:
    code: int = guard.main(["--root", str(root), "--allowlist", str(root / "allow.txt"), *extra])
    return code


@pytest.mark.unit
def test_private_identifier_anywhere_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"docs/guide.md": f"ssh {_PRIVATE}:~/x\n"})
    assert _run(root) == 1


@pytest.mark.unit
def test_user_at_private_ip_fails_but_placeholder_passes(tmp_path: Path) -> None:
    ip = ".".join(["10", "1", "2", "3"])
    bad = _tree(tmp_path / "bad", {"a.md": f"ssh bob@{ip}\n"})
    assert _run(bad) == 1
    ok = _tree(tmp_path / "ok", {"a.md": "ssh bob@192.168.1.100\n"})
    assert _run(ok) == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        f"ssh {_PRIVATE}@{'.'.join(['192', '168', '30', '26'])} 'echo hi'\n",
        f"Host: {_PRIVATE.capitalize()} (Mac Studio)\n",
        f"rsynced to {_PRIVATE.upper()}:~/repos/x/\n",
    ],
)
def test_private_identifier_fails_with_any_case_and_surrounding_syntax(
    tmp_path: Path, text: str
) -> None:
    assert _run(_tree(tmp_path, {"notes.txt": text})) == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    "ip",
    [
        ".".join(["10", "0", "0", "5"]),
        ".".join(["172", "20", "1", "1"]),
        ".".join(["192", "168", "50", "7"]),
    ],
)
def test_user_at_private_ip_fails_in_every_rfc1918_range(tmp_path: Path, ip: str) -> None:
    assert _run(_tree(tmp_path, {"a.txt": f"ssh someone@{ip}\n"})) == 1


@pytest.mark.unit
def test_documented_placeholders_and_plain_prose_stay_clean(tmp_path: Path) -> None:
    clean = {
        "a.txt": "ssh user@mac-studio.local 'echo hi'\n",
        "b.txt": "ssh username@192.168.1.100 'echo hi'\n",
        "c.txt": "This file has nothing suspicious in it.\n",
    }
    assert _run(_tree(tmp_path, clean)) == 0


@pytest.mark.unit
def test_vendor_name_fails_in_app_passes_in_docs(tmp_path: Path) -> None:
    bad = _tree(tmp_path / "bad", {"backend/app/x.py": f"# {_VENDOR} auth\n"})
    assert _run(bad) == 1
    ok = _tree(tmp_path / "ok", {"docs/x.md": f"{_VENDOR} auth\n"})
    assert _run(ok) == 0


@pytest.mark.unit
def test_allowlisted_path_passes_and_stale_line_fails(tmp_path: Path) -> None:
    line = "docs/x.md::private-name\t1\textension-seam documented\n"
    root = _tree(tmp_path / "hit", {"docs/x.md": f"{_PRIVATE}\n"}, allow=line)
    assert _run(root) == 0
    assert _run(root, "--empty") == 1
    stale = _tree(tmp_path / "stale", {"docs/x.md": "clean\n"}, allow=line)
    assert _run(stale) == 1


@pytest.mark.unit
def test_unusable_root_exits_two(tmp_path: Path) -> None:
    assert _run(tmp_path / "missing") == 2


@pytest.mark.unit
def test_real_tree_is_clean() -> None:
    assert guard.main(["--root", str(_REPO), "--empty"]) == 0


@pytest.mark.unit
def test_given_files_are_checked_alone(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"docs/bad.md": f"ssh {_PRIVATE}:~/x\n", "docs/ok.md": "clean\n"})
    assert _run(root, "docs/bad.md") == 1
    assert _run(root, "docs/ok.md") == 0, "a leak in a file that was not given is the push stage's"
    assert _run(root) == 1


@pytest.mark.unit
def test_given_files_apply_the_vendor_rule_by_path(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {"backend/app/x.py": f"# {_VENDOR} auth\n", "docs/x.md": f"{_VENDOR} auth\n"},
    )
    assert _run(root, "backend/app/x.py") == 1
    assert _run(root, "docs/x.md") == 0


@pytest.mark.unit
def test_given_files_judge_an_allowlist_line_only_for_those_paths(tmp_path: Path) -> None:
    line = "docs/x.md::private-name\t1\textension-seam documented\n"
    root = _tree(tmp_path, {"docs/x.md": f"{_PRIVATE}\n", "docs/y.md": "clean\n"}, allow=line)
    assert _run(root, "docs/x.md") == 0
    assert _run(root, "docs/y.md") == 0, (
        "the line for docs/x.md is not stale for a run on docs/y.md"
    )
