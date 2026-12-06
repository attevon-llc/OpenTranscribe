"""The paper's model table, generated from ``engine/models/manifest.toml`` at the freeze (plan 2.4).

Never hand-typed: ``paper_benchmark.py manifest --engine-manifest <path>`` prints it as JSON and as
LaTeX rows. The manifest's own structure (``[sets.<name>]`` with ``repository``, ``revision``,
``license``, ``source`` and ``[[sets.<name>.files]]`` of ``name``, ``size``, ``sha256``) is read as
written; a set without a repository (a URL set) reports ``None`` there, never a guess, and a file
whose hash is not locked (``""``) is counted so the table shows an unpinned set.
"""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path
from typing import Any


def _files_digest(files: list[dict[str, Any]]) -> str:
    """sha256 over the sorted ``name sha256`` lines: one value that changes if any file does."""
    lines = sorted(f'{f.get("name", "")} {f.get("sha256", "")}' for f in files)
    return hashlib.sha256('\n'.join(lines).encode()).hexdigest()


def model_table(manifest_path: Path) -> list[dict[str, Any]]:
    """One row per set, in manifest order."""
    doc = tomllib.loads(manifest_path.read_text(encoding='utf-8'))
    rows = []
    for name, table in doc.get('sets', {}).items():
        files = [f for f in table.get('files', []) if isinstance(f, dict)]
        rows.append(
            {
                'set': name,
                'repository': table.get('repository'),
                'revision': table.get('revision'),
                'licence': table.get('license'),
                'source': table.get('source', 'hub'),
                'n_files': len(files),
                'n_unlocked': sum(1 for f in files if not f.get('sha256')),
                'files_sha256': _files_digest(files),
            }
        )
    return rows


def latex_rows(rows: list[dict[str, Any]]) -> str:
    r"""``set & repository & revision & licence \\`` rows for the paper's model table."""

    def cell(value: object) -> str:
        text = '' if value is None else str(value)
        return text.replace('\\', r'\textbackslash{}').replace('_', r'\_').replace('&', r'\&')

    return '\n'.join(
        f'{cell(r["set"])} & {cell(r["repository"])} & {cell((r["revision"] or "")[:12])} '
        f'& {cell(r["licence"])} \\\\'
        for r in rows
    )
