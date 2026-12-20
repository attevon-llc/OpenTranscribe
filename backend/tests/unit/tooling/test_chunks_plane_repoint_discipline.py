"""A test may move the chunk plane only through ``fixtures/chunks_plane.point_chunks_plane``.

Since #1232 the write name (``settings.OPENSEARCH_CHUNKS_INDEX``) and the read alias
(``chunk_index_topology.CHUNKS_ALIAS_NAME``) are separate. A test that moved one of them wrote
into its throwaway index and read the live stack's ``transcript_search``, so every search
surface came back empty: about 150 integration reds in v0.8.0's T1 run 2. The helper moves
both (and the rewrite alias) together; this guard fails on any other place that sets either.

Shapes caught: ``setattr``/``setenv``/``setitem``/``patch``/``patch.object`` calls naming
either attribute (as an argument or as the last segment of a dotted target), and assignments
to ``os.environ["OPENSEARCH_CHUNKS_INDEX"]``.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

from tests.fixtures.repo_scan import cached_scan

TESTS = Path(__file__).resolve().parents[2]
_NAMES = frozenset({"OPENSEARCH_CHUNKS_INDEX", "CHUNKS_ALIAS_NAME"})
_SETTERS = frozenset({"setattr", "setenv", "setitem", "patch", "object"})
_HELPER = "fixtures/chunks_plane.py"


def _names_a_plane_attribute(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.rsplit(".", 1)[-1] in _NAMES
    )


def repoint_sites(source: str) -> list[int]:
    """Line numbers in ``source`` that set the chunk write name or read alias directly."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in _SETTERS and any(_names_a_plane_attribute(a) for a in node.args):
                lines.append(node.lineno)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and _names_a_plane_attribute(target.slice):
                    lines.append(node.lineno)
    return sorted(lines)


@functools.cache
def _offenders() -> tuple[str, ...]:
    return tuple(cached_scan(f"{__name__}.offenders", _sweep_offenders))


def _sweep_offenders() -> list[str]:
    found: list[str] = []
    for path in sorted(TESTS.rglob("*.py")):
        rel = path.relative_to(TESTS).as_posix()
        if rel == _HELPER or path == Path(__file__).resolve():
            continue
        found += [f"{rel}:{line}" for line in repoint_sites(path.read_text(encoding="utf-8"))]
    return found


def test_no_test_moves_one_half_of_the_chunk_plane() -> None:
    assert _offenders() == (), (
        "These set the chunk write name or read alias directly; use "
        "tests/fixtures/chunks_plane.point_chunks_plane, which moves both:\n  "
        + "\n  ".join(_offenders())
    )


def test_the_detector_sees_every_shape_it_names() -> None:
    must_fire = """
monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", "x")
monkeypatch.setattr(topology, "CHUNKS_ALIAS_NAME", "x-read")
monkeypatch.setattr("app.core.config.settings.OPENSEARCH_CHUNKS_INDEX", "x")
monkeypatch.setenv("OPENSEARCH_CHUNKS_INDEX", "x")
patch.object(settings, "OPENSEARCH_CHUNKS_INDEX", "x")
os.environ["OPENSEARCH_CHUNKS_INDEX"] = "x"
"""
    stays_clean = """
monkeypatch.setattr(settings, "OPENSEARCH_TRANSCRIPT_INDEX", "x")
client.indices.refresh(index=settings.OPENSEARCH_CHUNKS_INDEX)
point_chunks_plane(monkeypatch, "x")
"""
    assert repoint_sites(must_fire) == [2, 3, 4, 5, 6, 7]
    assert repoint_sites(stays_clean) == []
