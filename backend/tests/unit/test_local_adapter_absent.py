"""D21: no torch or sentence-transformers path in the embedding layer (#978 SM-A).

PyTorch is not in the images. Text embeddings are served by TEI or the engine through the
``remote`` provider, and ML Commons inside OpenSearch through ``opensearch``. A module under
``app/services/embeddings/`` (or the search/ingest code that wires it) importing either library
would put an in-process model back, and the factory would offer a provider that cannot run.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.core.config import Settings

pytestmark = pytest.mark.unit

APP = Path(__file__).resolve().parents[2] / "app"
SCANNED = (APP / "services" / "embeddings", APP / "services" / "search")
FORBIDDEN = {"torch", "sentence_transformers", "transformers"}


def _forbidden_imports(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
        else:
            continue
        found += [n for n in names if n.split(".")[0] in FORBIDDEN]
    return found


def test_the_scanner_sees_every_import_form():
    """Red check of the guard itself: a detector that matches nothing is a clean suite."""
    assert _forbidden_imports("import torch") == ["torch"]
    assert _forbidden_imports("import sentence_transformers.util as u") == [
        "sentence_transformers.util"
    ]
    assert _forbidden_imports(
        "def f():\n    from sentence_transformers import SentenceTransformer"
    ) == ["sentence_transformers"]
    assert _forbidden_imports("from transformers.models import bert") == ["transformers.models"]
    assert _forbidden_imports("import requests\nfrom tokenizers import Tokenizer") == []


def test_no_embedding_or_search_module_imports_torch_or_sentence_transformers():
    files = [p for root in SCANNED for p in sorted(root.rglob("*.py"))]
    assert len(files) > 20, "the scan found no modules: the path is wrong"
    offenders = {
        str(p.relative_to(APP)): hits for p in files if (hits := _forbidden_imports(p.read_text()))
    }
    assert offenders == {}


def test_there_is_no_local_adapter_module_and_local_is_refused():
    assert not list((APP / "services" / "embeddings").glob("*local*"))
    with pytest.raises(ValueError, match="not a valid provider"):
        Settings(SEARCH_EMBEDDING_PROVIDER="local")
