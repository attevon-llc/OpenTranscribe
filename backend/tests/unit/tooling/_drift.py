"""Load ``scripts/guards/drift/`` (the readers of the XL-4 fact-drift tests) as module ``drift``."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

_PACKAGE = Path(__file__).resolve().parents[4] / "scripts" / "guards" / "drift"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "_xl4_drift", _PACKAGE / "__init__.py", submodule_search_locations=[str(_PACKAGE)]
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


drift = _load()
