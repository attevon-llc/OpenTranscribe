"""The provider registry must not depend on which module a process imports first.

A plugin used to import the provider protocol from the registry while the registry imported
every plugin at module level. Importing a plugin first therefore ran the registry load against
the half-initialised plugin, which contributed nothing, and the registry stayed empty for the
rest of the process. Each case runs in a fresh interpreter so pytest's own import order cannot
hide the fault.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]

_PLUGIN_FIRST = """
from app.services.media_sources.protected_media_plugins import mediacms
from app.services.media_sources import protected_media_providers as pmp
print([type(p).__name__ for p in pmp.registry.providers()])
"""

_REGISTRY_FIRST = """
from app.services.media_sources import protected_media_providers as pmp
from app.services.media_sources.protected_media_plugins import mediacms
print([type(p).__name__ for p in pmp.registry.providers()])
"""

_PROTOCOL_ONLY = """
import sys
from app.services.media_sources import protected_media_protocol
assert "app.services.media_sources.protected_media_providers" not in sys.modules
assert "app.services.media_sources.protected_media_plugins.mediacms" not in sys.modules
print("leaf")
"""


def _run(code: str) -> str:
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_BACKEND,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_registry_lists_mediacms_when_the_plugin_is_imported_first():
    assert _run(_PLUGIN_FIRST) == "['MediacmsProvider']"


def test_registry_lists_mediacms_when_the_registry_is_imported_first():
    assert _run(_REGISTRY_FIRST) == "['MediacmsProvider']"


def test_the_protocol_module_is_a_leaf_that_loads_no_registry_or_plugin():
    assert _run(_PROTOCOL_ONLY) == "leaf"
