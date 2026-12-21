"""The per-file content-hash cache of the commit guards.

A cache may only save work, never change a verdict. Each case warms the cache with a passing run,
changes one of the things the verdict depends on (a file, another file, the guard, its config, the
baseline, the tool) and requires the new verdict; the rest require that CI and gate runs neither
read nor write it. The AST guards' shared ``cached_map`` is covered here and, guard by guard, in
``test_guard_parallel_scan.py``. The vulture cases run the real, pinned vulture; the markdown cases use a fake
``markdownlint-cli2`` that records which files it was asked to lint.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.tooling._guard_harness import GUARDS_DIR
from tests.unit.tooling._guard_harness import git_tree
from tests.unit.tooling._guard_harness import load_guard
from tests.unit.tooling._guard_harness import run_script
from tests.unit.tooling._guard_harness import target_tree
from tests.unit.tooling._pipeline_pkg import write_table

vulture_guard = load_guard("check_vulture.py")
markdown_guard = load_guard("check_markdown_lint.py")

UNUSED = "def _unused_probe_function():\n    pass\n"
KEY = "backend/app/_probe.py::function::_unused_probe_function"
REASON = "residual after the dead-code pass; delete or whitelist when touched"
VULTURE_CACHE = ".cache/ot-guards/vulture.json"
MARKDOWN_CACHE = ".cache/ot-guards/markdown.json"


@pytest.fixture(autouse=True)
def commit_hook_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a hook sees during ``git commit``; serial so a counting patch is in this process."""
    monkeypatch.setenv("PRE_COMMIT", "1")
    for name in ("CI", "OT_PRECOMMIT_ALL_FILES", "OT_GUARD_CACHE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OT_AUDIT_WORKERS", "1")


@pytest.fixture
def scanned(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every file the vulture cache had to scan (cache misses), by repo-relative path."""
    _vulture_facts = importlib.import_module("_vulture_facts")

    seen: list[str] = []
    real = _vulture_facts.scan_file

    def counting(job):
        seen.append(job[0])
        return real(job)

    monkeypatch.setattr(_vulture_facts, "scan_file", counting)
    return seen


def _vulture_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    return target_tree(tmp_path, vulture_guard.TARGETS, files)


def _run_vulture(root: Path, baseline: str = "", stale: str = "") -> int:
    (root / "baseline.txt").write_text(baseline, encoding="utf-8")
    (root / "stale.txt").write_text(stale, encoding="utf-8")
    code: int = vulture_guard.main(
        [
            "--root",
            str(root),
            "--baseline",
            str(root / "baseline.txt"),
            "--stale-baseline",
            str(root / "stale.txt"),
        ]
    )
    return code


USED = "def helper():\n    return 1\n"
CALLER = "from app.ok import helper\n\nVALUE = helper()\n"


def test_unchanged_files_are_not_scanned_again(tmp_path: Path, scanned: list[str]) -> None:
    root = _vulture_tree(tmp_path, {"backend/app/ok.py": USED, "backend/app/use.py": CALLER})
    assert _run_vulture(root) == 0
    assert sorted(scanned) == ["backend/app/ok.py", "backend/app/use.py"]
    assert (root / VULTURE_CACHE).is_file()
    scanned.clear()
    assert _run_vulture(root) == 0
    assert scanned == []


def test_dead_code_added_after_a_warm_pass_fails(tmp_path: Path, scanned: list[str]) -> None:
    root = _vulture_tree(tmp_path, {"backend/app/_probe.py": "X = 1\n"})
    assert _run_vulture(root) == 0
    (root / "backend/app/_probe.py").write_text(UNUSED, encoding="utf-8")
    scanned.clear()
    assert _run_vulture(root) == 1
    assert scanned == ["backend/app/_probe.py"]


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_losing_the_only_caller_in_another_file_fails(tmp_path: Path, change: str) -> None:
    """The cache holds per-file facts, never a per-file verdict: a name's use is cross-file."""
    root = _vulture_tree(tmp_path, {"backend/app/ok.py": USED, "backend/app/use.py": CALLER})
    assert _run_vulture(root) == 0
    if change == "edit":
        (root / "backend/app/use.py").write_text("VALUE = 1\n", encoding="utf-8")
    else:
        (root / "backend/app/use.py").unlink()
    assert _run_vulture(root) == 1


def test_a_failing_run_fails_again_from_a_warm_cache(tmp_path: Path) -> None:
    root = _vulture_tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    assert _run_vulture(root) == 1
    assert _run_vulture(root) == 1


def test_a_baseline_change_changes_the_verdict_of_a_warm_cache(tmp_path: Path) -> None:
    root = _vulture_tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    assert _run_vulture(root, f"{KEY}\t1\t{REASON}\n") == 0
    assert _run_vulture(root) == 1
    stale = f"{KEY}\t2\t{REASON}\n"
    assert _run_vulture(root, stale) == 1


def test_an_unparsable_file_is_an_error_every_time(tmp_path: Path) -> None:
    root = _vulture_tree(tmp_path, {"backend/app/bad.py": "def (:\n"})
    assert _run_vulture(root) == 2
    assert _run_vulture(root) == 2


@pytest.mark.parametrize("garbage", ["{", "[]", '{"stamp": 1}', ""])
def test_a_damaged_cache_file_is_ignored(tmp_path: Path, garbage: str) -> None:
    root = _vulture_tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    assert _run_vulture(root) == 1
    (root / VULTURE_CACHE).write_text(garbage, encoding="utf-8")
    assert _run_vulture(root) == 1


def test_a_damaged_entry_is_scanned_again(tmp_path: Path, scanned: list[str]) -> None:
    root = _vulture_tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    assert _run_vulture(root) == 1
    data = json.loads((root / VULTURE_CACHE).read_text(encoding="utf-8"))
    data["entries"]["backend/app/_probe.py"][1] = {"items": [["nonsense"]], "used": 3}
    (root / VULTURE_CACHE).write_text(json.dumps(data), encoding="utf-8")
    scanned.clear()
    assert _run_vulture(root) == 1
    assert scanned == ["backend/app/_probe.py"]


#: Files that exercise what vulture decides per file: test-file names, __init__ imports, noqa,
#: ignored decorators, an imported module vulture ships a whitelist for, and the guard's whitelist.
PARITY_TREE = {
    "backend/app/__init__.py": "import os\n",
    "backend/app/_probe.py": UNUSED + "\n\ndef _used_by_whitelist():\n    pass\n",
    "backend/app/test_probe.py": "class TestThing:\n    pass\n\n\ndef test_thing():\n    pass\n",
    "backend/app/routes.py": "@router.get('/x')\ndef handler():\n    return 1\n",
    "backend/app/quiet.py": "import sys  # noqa: F401\n\n\ndef _muted():  # noqa\n    pass\n",
    "backend/app/lib.py": (
        "import argparse\n\n\nclass Formatter(argparse.HelpFormatter):\n"
        "    def _fill_text(self, text, width, indent):\n        return text\n\n\nFormatter\n"
    ),
    "scripts/guards/vulture_whitelist.py": (
        "from types import SimpleNamespace\n_ = SimpleNamespace()\nW = (\n"
        "    # [test-observation] a unit test asserts the invariant through this helper\n"
        "    _._used_by_whitelist,\n    # [test-observation] kept to prove the stale check works\n"
        "    _.name_nobody_defines,\n)\n"
    ),
}


def test_a_second_whitelist_file_is_left_out_of_the_stale_scan_like_the_command_does(
    tmp_path: Path,
) -> None:
    """The command excludes a pattern, not one path, from its run without the whitelist."""
    _vulture_facts = importlib.import_module("_vulture_facts")

    files = dict(PARITY_TREE)
    files["backend/app/guards/vulture_whitelist.py"] = "_used_by_whitelist()\n"
    root = _vulture_tree(tmp_path, files)
    cached = _vulture_facts.cached_scan(root, vulture_guard.scan_scope())
    assert cached is not None
    stale = vulture_guard.stale_whitelist(root)
    assert vulture_guard.stale_whitelist(root, cached) == stale
    assert vulture_guard.findings(root, cached) == vulture_guard.findings(root)
    assert f"{vulture_guard.WHITELIST}::whitelist::_used_by_whitelist" not in stale


def test_cached_findings_equal_the_findings_of_the_vulture_command(tmp_path: Path) -> None:
    _vulture_facts = importlib.import_module("_vulture_facts")

    root = _vulture_tree(tmp_path, PARITY_TREE)
    for _cold_then_warm in range(2):
        cached = _vulture_facts.cached_scan(root, vulture_guard.scan_scope())
        assert cached is not None
        assert vulture_guard.findings(root, cached) == vulture_guard.findings(root)
        assert vulture_guard.stale_whitelist(root, cached) == vulture_guard.stale_whitelist(root)
    assert list(vulture_guard.findings(root)) == [KEY]
    assert f"{vulture_guard.WHITELIST}::whitelist::name_nobody_defines" in (
        vulture_guard.stale_whitelist(root)
    )


@pytest.mark.parametrize("name", ["CI", "OT_PRECOMMIT_ALL_FILES", "OT_GUARD_CACHE", "PRE_COMMIT"])
def test_ci_and_gate_runs_neither_read_nor_write_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scanned: list[str], name: str
) -> None:
    if name == "PRE_COMMIT":
        monkeypatch.delenv(name)  # run by hand or by scripts/dev/lane-check.sh
    else:
        monkeypatch.setenv(name, "0" if name == "OT_GUARD_CACHE" else "true")
    root = _vulture_tree(tmp_path, {"backend/app/_probe.py": UNUSED})
    assert _run_vulture(root) == 1
    assert not (root / VULTURE_CACHE).exists()
    assert scanned == []


@pytest.mark.parametrize("changed", ["check_vulture.py", "_vulture_facts.py", "_verdict_cache.py"])
def test_changing_the_guard_invalidates_the_cache(tmp_path: Path, changed: str) -> None:
    guards = tmp_path / "guards"
    shutil.copytree(GUARDS_DIR, guards, ignore=shutil.ignore_patterns("__pycache__"))
    root = _vulture_tree(tmp_path / "tree", {"backend/app/ok.py": "X = 1\n"})
    script = guards / "check_vulture.py"
    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    args = ("--baseline", str(empty), "--stale-baseline", str(empty))

    def stamp() -> str:
        result = run_script(script, root, *args)
        assert result.returncode == 0, result.stderr
        return str(json.loads((root / VULTURE_CACHE).read_text(encoding="utf-8"))["stamp"])

    before = stamp()
    assert stamp() == before
    with (guards / changed).open("a", encoding="utf-8") as handle:
        handle.write("# a change to the guard\n")
    assert stamp() != before


#: Imports the cache from a copy of the guards, edits one of them, then saves.
_SAVE_AFTER_EDIT = """
import pathlib, sys
guards, root = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
sys.path.insert(0, str(guards))
import _verdict_cache
stamp = _verdict_cache.LOADED_CODE
_verdict_cache.save(root, "before", stamp, {"a": 1})
with (guards / "check_raw_env.py").open("a", encoding="utf-8") as handle:
    handle.write("# edited while this process was running\\n")
_verdict_cache.save(root, "after", stamp, {"a": 1})
"""


def test_a_guard_edited_while_it_ran_saves_nothing(tmp_path: Path) -> None:
    """Its results came from the old code and may not be filed under the new code's stamp."""
    guards = tmp_path / "guards"
    shutil.copytree(GUARDS_DIR, guards, ignore=shutil.ignore_patterns("__pycache__"))
    subprocess.run([sys.executable, "-c", _SAVE_AFTER_EDIT, str(guards), str(tmp_path)], check=True)
    saved = sorted(path.name for path in (tmp_path / ".cache/ot-guards").iterdir())
    assert saved == ["before.json"]


def test_a_write_that_fails_leaves_no_temporary_file(tmp_path: Path) -> None:
    _verdict_cache = importlib.import_module("_verdict_cache")

    cache = tmp_path / ".cache/ot-guards"
    (cache / "blocked.json").mkdir(parents=True)  # a folder cannot be replaced by a file
    _verdict_cache.save(tmp_path, "blocked", _verdict_cache.LOADED_CODE, {"a": 1})
    assert sorted(path.name for path in cache.iterdir()) == ["blocked.json"]


# --- guard-markdown -------------------------------------------------------------------------

#: Fake markdownlint-cli2: reports MD040 for a file holding ``BAD``, logs the files it was given,
#: and prints the real 0.24.2 summary line. ``TOOL_GENERATION`` stands for a reinstalled tool.
FAKE_LINTER = """#!/bin/bash
if [[ "$1" == "--help" ]]; then echo "markdownlint-cli2 v{version} (markdownlint v1)"; exit 0; fi
# generation {generation}
shift
count=0
for file in "$@"; do
    echo "$file" >>"{log}"
    if grep -q BAD "$file"; then
        echo "$file:1 error MD040/fenced-code-language Fenced code blocks"
        count=$((count + 1))
    fi
done
echo "Summary: {summary} issues in $count files"
exit $((count > 0))
"""


class Linter:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.log = tmp_path / "linted.log"
        monkeypatch.setenv("PATH", f"{self.bin}:/usr/bin:/bin")
        self.install()

    def install(self, generation: int = 1, summary: str = "$count") -> None:
        script = self.bin / "markdownlint-cli2"
        script.write_text(
            FAKE_LINTER.format(
                version=markdown_guard.PINNED,
                generation=generation,
                log=self.log,
                summary=summary,
            ),
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def node(self, version: str) -> None:
        """A ``node`` on the hook's PATH, which the guard asks for its version."""
        script = self.bin / "node"
        script.write_text(f"#!/bin/bash\necho {version}\n", encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def install_as_package(self) -> Path:
        """Move the tool into a ``node_modules`` tree as npm lays it out; one dependency's manifest."""
        package = self.bin.parent / "lib/node_modules/markdownlint-cli2"
        dependency = package / "node_modules/markdownlint/package.json"
        dependency.parent.mkdir(parents=True)
        dependency.write_text('{"version": "1.0.0"}\n', encoding="utf-8")
        program = self.bin / "markdownlint-cli2"
        program.rename(package / "bin.sh")
        program.symlink_to(package / "bin.sh")
        return dependency

    def linted(self) -> list[str]:
        """Files linted since the last call."""
        if not self.log.exists():
            return []
        names = sorted(self.log.read_text(encoding="utf-8").split())
        self.log.unlink()
        return names


@pytest.fixture
def linter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Linter:
    return Linter(tmp_path, monkeypatch)


ALL = ["docs/a.md", "docs/b.md"]


def _markdown_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    return git_tree(
        repo, {"docs/a.md": "# A\n", "docs/b.md": "# B\n", ".markdownlint-cli2.jsonc": "{}\n"}
    )


def _run_markdown(root: Path, baseline: str = "") -> int:
    path = root / "b.txt"
    path.write_text(baseline, encoding="utf-8")
    code: int = markdown_guard.main(["--root", str(root), "--baseline", str(path)])
    return code


def test_only_changed_markdown_is_linted_again(tmp_path: Path, linter: Linter) -> None:
    root = _markdown_repo(tmp_path)
    assert _run_markdown(root) == 0
    assert linter.linted() == ALL
    assert _run_markdown(root) == 0
    assert linter.linted() == []
    (root / "docs/b.md").write_text("# B\n\nBAD\n", encoding="utf-8")
    assert _run_markdown(root) == 1
    assert linter.linted() == ["docs/b.md"]


def test_a_file_with_findings_is_never_cached(tmp_path: Path, linter: Linter) -> None:
    root = _markdown_repo(tmp_path)
    (root / "docs/b.md").write_text("BAD\n", encoding="utf-8")
    baseline = f"docs/b.md::MD040\t1\t{REASON}\n"
    assert _run_markdown(root, baseline) == 0
    linter.linted()
    assert _run_markdown(root, baseline) == 0
    assert linter.linted() == ["docs/b.md"]
    assert _run_markdown(root) == 1


def test_a_baseline_row_of_a_cached_clean_file_is_stale(tmp_path: Path, linter: Linter) -> None:
    root = _markdown_repo(tmp_path)
    assert _run_markdown(root) == 0
    assert _run_markdown(root, f"docs/a.md::MD040\t1\t{REASON}\n") == 1


@pytest.mark.parametrize(
    "change",
    ["root config", "folder config", "guard stamp", "tool", "package.json", "node", "library"],
)
def test_config_guard_and_tool_changes_lint_everything_again(
    tmp_path: Path, linter: Linter, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    root = _markdown_repo(tmp_path)
    linter.node(version="v1.0.0")
    library = linter.install_as_package()
    assert _run_markdown(root) == 0
    linter.linted()
    assert _run_markdown(root) == 0
    assert linter.linted() == []
    if change == "package.json":
        (root / "package.json").write_text('{"markdownlint-cli2": {}}\n', encoding="utf-8")
    elif change == "node":
        linter.node(version="v2.0.0")
    elif change == "library":
        library.write_text('{"version": "9.9.9"}\n', encoding="utf-8")
    elif change == "root config":
        (root / ".markdownlint-cli2.jsonc").write_text('{"config": {}}\n', encoding="utf-8")
    elif change == "folder config":
        (root / "docs/.markdownlint.json").write_text("{}\n", encoding="utf-8")
    elif change == "guard stamp":
        _verdict_cache = importlib.import_module("_verdict_cache")

        monkeypatch.setattr(_verdict_cache, "LOADED_CODE", "another guard")
    else:
        linter.install(generation=2)
    assert _run_markdown(root) == 0
    assert linter.linted() == ALL


def test_a_config_that_loads_code_turns_the_cache_off(tmp_path: Path, linter: Linter) -> None:
    root = _markdown_repo(tmp_path)
    (root / ".markdownlint-cli2.jsonc").write_text('{"customRules": []}\n', encoding="utf-8")
    for _ in range(2):
        assert _run_markdown(root) == 0
        assert linter.linted() == ALL


def test_output_that_does_not_add_up_caches_nothing(tmp_path: Path, linter: Linter) -> None:
    """A finding line the guard cannot read must not mark its file clean."""
    linter.install(summary="7")
    root = _markdown_repo(tmp_path)
    for _ in range(2):
        _run_markdown(root)
        assert linter.linted() == ALL


@pytest.mark.parametrize("name", ["CI", "OT_PRECOMMIT_ALL_FILES"])
def test_markdown_gate_runs_lint_every_file(
    tmp_path: Path, linter: Linter, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root = _markdown_repo(tmp_path)
    assert _run_markdown(root) == 0
    linter.linted()
    monkeypatch.setenv(name, "true")
    assert _run_markdown(root) == 0
    assert linter.linted() == ALL


def test_a_release_run_turns_the_cache_off_for_everything_it_starts() -> None:
    release = (GUARDS_DIR.parent / "release" / "release.sh").read_text(encoding="utf-8")
    assert "\nexport OT_GUARD_CACHE=0\n" in release


def _real_markdownlint() -> Path | None:
    """The folder holding the pinned tool: on PATH, else in pre-commit's hook environments."""
    found = [Path(hit) for hit in [shutil.which("markdownlint-cli2")] if hit]
    found += sorted(Path.home().glob(".cache/pre-commit/*/node_env-*/bin/markdownlint-cli2"))
    for program in found:
        banner = subprocess.run(
            [str(program), "--help"],
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": f"{program.parent}:/usr/bin:/bin"},
        ).stdout
        if f"markdownlint-cli2 v{markdown_guard.PINNED} " in banner:
            return program.parent
    return None


#: A finding of each kind the config turns on that can be planted in a line or two, and a clean
#: file, an ignored file and a folder with its own config.
REAL_TREE = {
    "docs/clean.md": "# Clean\n\n[here](#clean)\n",
    "docs/fence.md": "# A\n\n```\nx\n```\n",
    "docs/two.md": "# A\n\n# B\n\n[x](#nowhere) and [y]()\n",
    "docs/table.md": "# A\n\n| a | b |\n|---|---|\n| 1 |\n",
    "docs/quiet/.markdownlint.json": '{"default": false}\n',
    "docs/quiet/off.md": "# A\n\n```\nx\n```\n",
    "security/reports/ignored.md": "```\nx\n```\n",
}


@pytest.mark.host_venv_only
def test_cached_markdown_findings_equal_a_full_run_of_the_pinned_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool_dir = _real_markdownlint()
    if tool_dir is None:
        pytest.skip("the pinned markdownlint-cli2 is not installed on this host")
    monkeypatch.setenv("PATH", f"{tool_dir}:/usr/bin:/bin")
    config = (GUARDS_DIR.parents[1] / ".markdownlint-cli2.jsonc").read_text(encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    root = git_tree(repo, {**REAL_TREE, ".markdownlint-cli2.jsonc": config})

    full = markdown_guard.scan(root)
    assert {"docs/fence.md::MD040", "docs/two.md::MD025", "docs/table.md::MD056"} <= set(full)
    assert markdown_guard.scan(root, cache=True) == full  # cold
    assert markdown_guard.scan(root, cache=True) == full  # warm
    kept = json.loads((root / MARKDOWN_CACHE).read_text(encoding="utf-8"))["entries"]
    assert "docs/clean.md" in kept
    assert "docs/fence.md" not in kept

    (root / "docs/clean.md").write_text(REAL_TREE["docs/fence.md"], encoding="utf-8")
    changed = markdown_guard.scan(root)
    assert "docs/clean.md::MD040" in changed
    assert markdown_guard.scan(root, cache=True) == changed


def test_every_leg_of_the_test_pipeline_runs_with_the_cache_off(tmp_path: Path) -> None:
    seen = tmp_path / "seen"
    table = write_table(
        tmp_path / "legs.toml",
        '[[leg]]\nid = "probe"\n'
        f'command = "printenv OT_GUARD_CACHE > {seen}"\n'
        'modes = ["check"]\nexpected_s = 1\ntimeout_s = 30\n',
    )
    repo = GUARDS_DIR.parents[1]
    env = {k: v for k, v in os.environ.items() if k != "OT_GUARD_CACHE"}
    env |= {"OT_HOST_COORD_DIR": str(tmp_path / "coord"), "OT_PIPELINE_LOAD_INTERVAL_S": "0.2"}
    (tmp_path / "coord").mkdir()
    done = subprocess.run(
        [sys.executable, "-I", str(repo / "scripts/pipeline/ot-pipeline"), "check"]
        + ["--legs", str(table), "--out", str(tmp_path / "out")],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert seen.read_text(encoding="utf-8").strip() == "0"


def test_the_cache_lives_in_an_ignored_directory() -> None:
    repo = GUARDS_DIR.parents[1]
    for relative in (VULTURE_CACHE, MARKDOWN_CACHE):
        ignored = subprocess.run(
            ["git", "-C", str(repo), "check-ignore", "-q", relative], check=False
        )
        assert ignored.returncode == 0, relative
