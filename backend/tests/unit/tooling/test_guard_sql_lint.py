"""Tests for ``scripts/guards/check_sql_lint.py`` (the sqlfluff ratchet)."""

from __future__ import annotations

import json

from _guard_harness import RatchetSuite
from _guard_harness import load_guard

guard = load_guard("check_sql_lint.py")

A = {"code": "LT14", "description": "x"}
B = {"code": "AL01", "description": "y"}


class TestSqlLint(RatchetSuite):
    guard = guard
    tool = "sqlfluff"
    version_flag = "--version"
    version_line = "sqlfluff, version {version}"
    reason = "the sqlfluff ratchet written before it was linted"
    files = {"q/a.sql": "x\n", "scripts/guards/config/sqlfluff.cfg": "\n"}
    first_key = "q/a.sql::LT14"
    FIRST = A
    SECOND = B

    def render(self, findings):
        return json.dumps([{"filepath": "q/a.sql", "violations": findings}])

    def test_parse_counts_findings_per_file_and_rule(self) -> None:
        assert guard.parse(self.render([A, A, B])) == {"q/a.sql::LT14": 2, "q/a.sql::AL01": 1}
