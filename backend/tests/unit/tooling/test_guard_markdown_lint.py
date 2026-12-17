"""Tests for ``scripts/guards/check_markdown_lint.py`` (the markdownlint ratchet)."""

from __future__ import annotations

from _guard_harness import RatchetSuite
from _guard_harness import load_guard

guard = load_guard("check_markdown_lint.py")

FENCE = 'docs/a.md:3 error MD040/fenced-code-language Fenced code blocks should have a language [Context: "```"]'
TABLE = "docs/a.md:9:1 error MD056/table-column-count Table column count [Expected: 2; Actual: 3]"


class TestMarkdownLint(RatchetSuite):
    guard = guard
    tool = "markdownlint-cli2"
    version_flag = "--help"
    version_line = "markdownlint-cli2 v{version} (markdownlint v1)"
    reason = "markdown written before it was linted"
    files = {"docs/a.md": "# A\n", ".markdownlint-cli2.jsonc": "{}\n"}
    first_key = "docs/a.md::MD040"
    FIRST = FENCE
    SECOND = TABLE

    def render(self, findings):
        return "\n".join(findings)

    def test_parse_counts_findings_per_file_and_rule(self) -> None:
        assert guard.parse("\n".join([FENCE, FENCE, TABLE, "Summary: 3 error(s)"])) == {
            "docs/a.md::MD040": 2,
            "docs/a.md::MD056": 1,
        }

    def test_failure_with_unreadable_output_is_an_error(self, tmp_path, monkeypatch):
        root = self.repo(tmp_path, ["something went wrong"])
        assert self.run(root, monkeypatch, tmp_path) == 2
