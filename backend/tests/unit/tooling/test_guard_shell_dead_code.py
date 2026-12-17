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
