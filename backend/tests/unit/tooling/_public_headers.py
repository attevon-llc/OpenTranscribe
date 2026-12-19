"""Load ``scripts/security/check-public-headers.py`` as a module."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "security" / "check-public-headers.py"


def load_check_public_headers() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_public_headers", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod
