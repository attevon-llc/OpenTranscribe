"""``scripts/lib/log.sh`` is the one home for dev-script colours, ``print_*`` and ``die``.

Eleven dev scripts used to carry byte-identical copies. These tests run the real library in a
real ``bash`` (no mocks) and pin the exact output the scripts always produced, then check that
the converted scripts source it and no longer redefine the helpers.
"""

from __future__ import annotations

import posixpath
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
LOG_SH = REPO / "scripts" / "lib" / "log.sh"
CONVERTED = [
    "scripts/build/build-all.sh",
    "scripts/build/docker-build-push.sh",
    "scripts/build/setup-remote-builder.sh",
    "scripts/security/security-scan.sh",
    "scripts/security/push-security-reports.sh",
]


def _bash(snippet: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f'source "{LOG_SH}"; {snippet}'],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("func", "code", "label"),
    [
        ("print_info", "0;34", "INFO"),
        ("print_success", "0;32", "SUCCESS"),
        ("print_warning", "1;33", "WARNING"),
    ],
)
def test_print_helpers_emit_coloured_level_prefix_on_stdout(
    func: str, code: str, label: str
) -> None:
    result = _bash(f"{func} 'hello world'")
    assert result.returncode == 0
    assert result.stdout == f"\033[{code}m[{label}]\033[0m hello world\n"
    assert result.stderr == ""


def test_print_error_writes_to_stderr_and_leaves_stdout_clean() -> None:
    """An error must not land in a value a caller captures with `$(...)`."""
    result = _bash("print_error 'hello world'")
    assert result.returncode == 0
    assert result.stderr == "\033[0;31m[ERROR]\033[0m hello world\n"
    assert result.stdout == ""


def test_print_header_frames_the_title() -> None:
    result = _bash("print_header 'My Title'")
    lines = result.stdout.splitlines()
    assert len(lines) == 5
    assert lines[0] == lines[4] == ""
    assert "My Title" in lines[2]
    assert lines[1] == lines[3]
    assert "=" * 64 in lines[1]


def test_log_tag_relabels_print_helpers_and_die() -> None:
    result = _bash("OT_LOG_TAG=mytool; print_info hi; print_error bad; OT_DIE_EXIT=2 die 'boom'")
    assert result.returncode == 2
    assert result.stdout == "\033[0;34m[mytool]\033[0m hi\n"
    assert result.stderr == "\033[0;31m[mytool]\033[0m bad\nmytool: boom\n"


def test_die_prints_error_and_exits_with_given_code() -> None:
    result = _bash("die 'boom' 7; echo unreachable")
    assert result.returncode == 7
    assert "[ERROR]" in result.stderr
    assert "boom" in result.stderr
    assert result.stdout == ""


def test_die_defaults_to_exit_1() -> None:
    assert _bash("die 'boom'").returncode == 1


def test_sourcing_twice_is_harmless_and_keeps_colours() -> None:
    result = _bash(f'source "{LOG_SH}"; printf "%s" "$RED$NC"')
    assert result.returncode == 0
    # The vars hold the literal backslash sequences; `echo -e` expands them later.
    assert result.stdout == r"\033[0;31m\033[0m"


@pytest.mark.parametrize("script", CONVERTED)
def test_converted_scripts_source_the_lib_and_drop_their_copies(script: str) -> None:
    text = (REPO / script).read_text()
    lib = posixpath.relpath("scripts/lib/log.sh", posixpath.dirname(script))
    assert f'source "$(dirname "${{BASH_SOURCE[0]}}")/{lib}"' in text
    for func in ("print_info", "print_success", "print_error", "print_warning"):
        assert not re.search(rf"^{func}\(\)", text, re.M), f"{script} still defines {func}"
    assert not re.search(r"^RED='", text, re.M), f"{script} still defines RED"
