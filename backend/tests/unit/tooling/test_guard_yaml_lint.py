"""Tests for ``scripts/guards/check_yaml_lint.py`` (the yamllint ratchet)."""

from __future__ import annotations

from _guard_harness import RatchetSuite
from _guard_harness import load_guard

guard = load_guard("check_yaml_lint.py")

A = 'ci/a.yml:1:1: [warning] missing document start "---" (document-start)'
B = "ci/a.yml:4:3: [error] too many spaces after colon (colons)"


class TestYamlLint(RatchetSuite):
    guard = guard
    tool = "yamllint"
    version_flag = "--version"
    version_line = "yamllint {version}"
    reason = "the yamllint ratchet written before it was linted"
    files = {"ci/a.yml": "x\n", "scripts/guards/config/yamllint.yaml": "\n"}
    first_key = "ci/a.yml::document-start"
    FIRST = A
    SECOND = B

    def render(self, findings):
        return "\n".join(findings)

    def test_parse_counts_findings_per_file_and_rule(self) -> None:
        assert guard.parse(self.render([A, A, B])) == {
            "ci/a.yml::document-start": 2,
            "ci/a.yml::colons": 1,
        }
