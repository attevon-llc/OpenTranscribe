"""`start` and `reset` parse their options with ONE function, `parse_stack_options`.

Each used to hand-declare its own `WITH_*_FLAG=""` block and its own `case "$1" in ...`
parser, and the two drifted: `./opentr.sh reset dev --with-mock-llm --with-llm-test` silently
started neither container (the old parser's catch-all dropped four flags), and an unset
`WITH_MOCK_LLM_FLAG` once crashed `reset` under `set -u`. A single parser removes the
possibility; these checks keep it single, and keep the one deliberate difference: `reset`
deletes data, so it refuses the options that address an isolated deployment.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.tooling._opentr_source import opentr_text

REPO_ROOT = Path(__file__).resolve().parents[4]
OPENTR_SH = REPO_ROOT / "opentr.sh"

#: Options only `start` accepts: `reset` would otherwise act on the REAL stack while the
#: caller believed it was resetting an isolated one.
REFUSED_BY_RESET = ("--fresh", "--port-offset", "--seed-benchmark")

_FUNCTION_RE = re.compile(r"^(\w+)\(\)\s*\{", re.MULTILINE)
_CASE_FLAG_RE = re.compile(r"^\s*(--[a-z][a-z0-9-]*)(?:\|(--[a-z][a-z0-9-]*))*\)\s*$", re.MULTILINE)


def _function_body(source: str, name: str) -> str:
    """One top-level `name() { ... }` body, found by counting braces from its own `{`."""
    for match in _FUNCTION_RE.finditer(source):
        if match.group(1) != name:
            continue
        start = match.end() - 1
        depth = 0
        for index in range(start, len(source)):
            char = source[index]
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return source[start : index + 1]
        raise AssertionError(f"unbalanced braces scanning {name}() in {OPENTR_SH}")
    raise AssertionError(f"{name}() not found in {OPENTR_SH}")


def _case_flags(function_body: str) -> set[str]:
    """Every `--flag)` / `--flag|--other)` case-branch pattern in a function body."""
    flags: set[str] = set()
    for match in _CASE_FLAG_RE.finditer(function_body):
        flags.update(group for group in match.groups() if group)
    return flags


def test_the_case_flag_extractor_can_actually_fail() -> None:
    """Guard on the guard: a regex matching everything is not a check."""
    assert "--not-a-real-flag" not in _case_flags(
        "      --with-mock-llm)\n        shift\n        ;;\n"
    )


def test_the_parser_names_the_flags_that_decide_the_compute_mode() -> None:
    flags = _case_flags(_function_body(opentr_text(), "parse_stack_options"))

    assert {"--cpu", "--lite", "--with-mock-llm", "--with-llm-test", "--fresh"} <= flags


def test_start_and_reset_delegate_parsing_and_keep_no_parser_of_their_own() -> None:
    source = opentr_text()

    for function, verb in (("start_app", "start"), ("reset_and_init", "reset")):
        body = _function_body(source, function)
        assert f'parse_stack_options {verb} "$@"' in body, f"{function}() does not use the parser"
        assert 'case "$1" in' not in body, f"{function}() grew a parser of its own"
        assert not _case_flags(body), f"{function}() names flags again: {_case_flags(body)}"


def test_reset_refuses_the_isolated_deployment_options_before_parsing_them() -> None:
    parser = _function_body(opentr_text(), "parse_stack_options")
    main_case = re.search(r'case "\$1" in\n\s+--build', parser)
    assert main_case, "the option parser's main case moved -- update this test"
    refusal = parser[: main_case.start()]

    assert 'if [ "$verb" = "reset" ]' in refusal
    for flag in REFUSED_BY_RESET:
        assert flag in refusal, f"reset no longer refuses {flag}"
