"""The backend writes the synonym rule file at startup, before anything can create an index.

The chunk index's ``synonym_graph`` filter names ``config/analysis/ot_synonyms.txt``; OpenSearch
refuses to create the index while that file is unreadable. Only the backend mounts the shared
directory (``docker-compose.yml``: ``/search-synonyms``), and the file used to be written only by
``create_versioned_index``. On a fresh install the first index is created by a Celery worker
indexing the first transcript, which has no mount, so the file was never written and every create
failed (wave-2 gate, ``otfresh-v080w2``: 263 ``Failed to build analyzers: [syn_search]``).

Writing it in the lifespan covers every compose path (dev, ``--fresh``, prod, the published image),
because each runs the backend with the mount before any upload can be processed.
"""

from __future__ import annotations

import ast
import inspect
import textwrap


def _called_names(func) -> list[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    calls.sort(key=lambda node: (node.lineno, node.col_offset))
    return [
        node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        for node in calls
    ]


def test_the_lifespan_writes_the_rule_file_before_ensuring_any_index():
    from app.main import _lifespan_body

    names = _called_names(inspect.unwrap(_lifespan_body))
    assert "ensure_synonym_file" in names
    assert names.index("ensure_synonym_file") < names.index("ensure_indices_exist")
