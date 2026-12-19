"""Load ``scripts/pipeline`` for its tests the way ``ot-pipeline`` does: by path, as ``ot_pipeline``.

Putting ``scripts/`` on ``sys.path`` instead would let ``scripts/test`` shadow the standard
library's ``test`` package in the same worker, so the package is imported by file location.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import textwrap
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[4]
PIPELINE = ROOT / "scripts" / "pipeline"
CLI = PIPELINE / "ot-pipeline"


def load(module: str) -> ModuleType:
    """``ot_pipeline.<module>``, importing the package first when needed."""
    if "ot_pipeline" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "ot_pipeline", PIPELINE / "__init__.py", submodule_search_locations=[str(PIPELINE)]
        )
        assert spec and spec.loader
        package = importlib.util.module_from_spec(spec)
        sys.modules["ot_pipeline"] = package
        spec.loader.exec_module(package)
    return importlib.import_module(f"ot_pipeline.{module}")


TRACKS = """
[tracks]
A = { cores = "0-3", pin = false }
"""


def write_table(path: Path, legs: str, tracks: str = TRACKS) -> Path:
    """A planted ``legs.toml`` of fake legs (``sleep`` and ``exit`` commands)."""
    path.write_text(textwrap.dedent(tracks) + textwrap.dedent(legs), encoding="utf-8")
    return path
