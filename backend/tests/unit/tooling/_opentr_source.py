"""The source text of ``opentr.sh`` and the ``scripts/cli/opentr-*.sh`` modules it sources.

CLI-1 split ``opentr.sh`` into a dispatcher of under 300 lines and one module per command group.
A test that reads the script's text to check a function, a flag arm or a default reads it here,
so it keeps finding the code whichever module now holds it.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
OPENTR = REPO_ROOT / "opentr.sh"
CLI_DIR = REPO_ROOT / "scripts" / "cli"


def opentr_files(root: Path = REPO_ROOT) -> list[Path]:
    """``opentr.sh`` first, then every ``scripts/cli/opentr-*.sh`` module, sorted."""
    return [root / "opentr.sh", *sorted((root / "scripts" / "cli").glob("opentr-*.sh"))]


@functools.cache
def opentr_text() -> str:
    """The dispatcher and all its modules, joined with a blank line between files."""
    return "\n".join(path.read_text(encoding="utf-8") for path in opentr_files())


def opentr_module_for(function: str) -> Path:
    """The file that defines ``function()``, so a test can point at the module itself."""
    for path in opentr_files():
        if f"\n{function}() {{" in "\n" + path.read_text(encoding="utf-8"):
            return path
    raise LookupError(f"no opentr file defines {function}()")


DISPATCH = CLI_DIR / "opentr-dispatch.sh"


def dispatch_arm(command: str) -> str:
    """The body of ``command``'s arm in the command table, up to its ``;;``.

    The table is a ``case`` inside ``opentr_dispatch``, formatted by shfmt, so the arm's depth
    is read from its own line rather than assumed.
    """
    text = DISPATCH.read_text(encoding="utf-8")
    alt = r"[\w-]+"
    pattern = (
        rf"^(?P<indent>[ \t]+)(?:{alt}\s*\|\s*)*{re.escape(command)}(?:\s*\|\s*{alt})*\)\n"
        r"(?P<body>.*?)^(?P=indent)[ \t]+;;$"
    )
    match = re.search(pattern, text, re.M | re.S)
    if match is None:
        raise LookupError(f"no {command}) arm in {DISPATCH.name}")
    return match.group("body")


def function_body(text: str, name: str) -> str:
    """Source of ``name() { ... }`` up to the first line that is a lone ``}``."""
    start = text.index(f"\n{name}() {{")
    end = text.index("\n}\n", start)
    return text[start : end + len("\n}\n")]


def braced_function_body(text: str, name: str) -> str:
    """Source of one top-level ``name() { ... }`` block, from its own ``{`` to its closing ``}``.

    Brace-counted from the function's own opening ``{`` rather than matched to the next
    top-level ``^}``, which a nested ``case``/``if`` block containing its own brace group would
    fool.
    """
    match = re.search(rf"^{re.escape(name)}\(\)\s*\{{", text, re.MULTILINE)
    assert match, f"{name}() not found"
    start = match.end() - 1
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise AssertionError(f"unbalanced braces scanning {name}()")
