"""Escaping for Markdown exports: YAML scalars and inline / block-level Markdown (issue #564).

Two safety rules, shared by every Markdown writer. Every YAML scalar is written by
:func:`yaml_scalar`, so a title with a colon, quote, ``#``, leading dash or newline cannot break a
vault's front matter; and every piece of transcript or summary text is escaped so a line saying
``# not a heading`` or ``---`` cannot become Markdown structure.
"""

from __future__ import annotations

import json
import re

_INLINE_SPECIALS = re.compile(r"[\\*_`\[\]<>]")
_LEADING_MARKER = re.compile(r"^(\s*)([#\-+|=~])")
_LEADING_ORDINAL = re.compile(r"^(\s*\d+)([.)])")
#: Characters a YAML parser rejects or treats as a line break inside a double-quoted scalar.
_YAML_UNSAFE = re.compile("[\x7f-\x9f\u2028\u2029\ufeff\ufffe\uffff]")


def yaml_scalar(value: str) -> str:
    r"""A string as a double-quoted YAML scalar that parses back to exactly ``value``.

    JSON strings are valid YAML, so ``json.dumps`` does the quoting; it leaves a handful of
    characters raw that YAML refuses or folds (DEL, C1 controls, U+2028/2029, BOM), which are
    written as ``\uXXXX`` escapes instead.
    """
    quoted = json.dumps(value, ensure_ascii=False)
    return _YAML_UNSAFE.sub(lambda m: f"\\u{ord(m.group(0)):04x}", quoted)


def escape_inline(text: str) -> str:
    """Backslash-escape the characters that start inline Markdown constructs."""
    return _INLINE_SPECIALS.sub(lambda m: "\\" + m.group(0), text)


def escape_line(text: str) -> str:
    """:func:`escape_inline` plus the markers that make a LINE a block (heading, list, rule)."""
    text = escape_inline(text)
    text = _LEADING_MARKER.sub(lambda m: f"{m.group(1)}\\{m.group(2)}", text)
    return _LEADING_ORDINAL.sub(lambda m: f"{m.group(1)}\\{m.group(2)}", text)
