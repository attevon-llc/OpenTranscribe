"""Tests for ``scripts/guards/check_shell_dead_code.py`` (the shell dead-code ratchet)."""

from __future__ import annotations

import json

from _guard_harness import RatchetSuite
from _guard_harness import load_guard

guard = load_guard("check_shell_dead_code.py")

A = {"file": "s/a.sh", "code": 2329}
B = {"file": "s/a.sh", "code": 2317}


class TestShellDeadCode(RatchetSuite):
    guard = guard
    tool = "shellcheck"
    version_flag = "--version"
    version_line = "version: {version}"
    reason = "the shell dead-code ratchet written before it was linted"
    files = {"s/a.sh": "x\n", "scripts/guards/check_shell_dead_code.py": "\n"}
    first_key = "s/a.sh::SC2329"
    FIRST = A
    SECOND = B

    def render(self, findings):
        return json.dumps({"comments": findings})

    def test_parse_counts_findings_per_file_and_rule(self) -> None:
        assert guard.parse(self.render([A, A, B])) == {"s/a.sh::SC2329": 2, "s/a.sh::SC2317": 1}


def test_parallel_batches_count_the_same_findings_as_one_process(tmp_path, monkeypatch) -> None:
    """Splitting the tree into batches neither drops nor repeats a file's findings."""
    import stat
    import subprocess

    root = tmp_path / "repo"
    names = [f"s/f{i}.sh" for i in range(7)]
    for i, name in enumerate(names):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x\n" * (i + 1), encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "shellcheck"
    # One SC2329 per file argument, plus an SC2317 for f3: output depends on the batch it gets.
    fake.write_text(
        "#!/bin/bash\n"
        f'if [[ "$1" == "--version" ]]; then echo "version: {guard.PINNED}"; exit 0; fi\n'
        "out=''\n"
        'for a in "$@"; do case "$a" in -*) ;; *)\n'
        '  out+="{\\"file\\":\\"$a\\",\\"code\\":2329},"\n'
        '  [[ "$a" == *f3.sh ]] && out+="{\\"file\\":\\"$a\\",\\"code\\":2317},"\n'
        "esac; done\n"
        'echo "{\\"comments\\":[${out%,}]}"\n',
        encoding="utf-8",
    )
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    expected = {f"{n}::SC2329": 1 for n in names} | {"s/f3.sh::SC2317": 1}
    assert guard.scan(root, jobs=1) == expected
    assert guard.scan(root, jobs=3) == expected
    assert guard.scan(root, jobs=50) == expected
