"""No compose file mounts ``/ml-models`` or enables URL / local-file model registration (FD-7).

The app never registers an ML Commons model from an artifact any more, so the mount that fed
``file://`` registration and the two ``plugins.ml_commons.allow_registering_model_via_*``
settings (both default to false in OpenSearch,
https://docs.opensearch.org/latest/ml-commons-plugin/cluster-settings/) have no reason to exist.
"""

from __future__ import annotations

import re
from pathlib import Path

from tests.fixtures.compose_tree import compose_files

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_no_compose_file_mounts_ml_models_or_enables_url_registration():
    composes = compose_files(REPO_ROOT)
    assert composes, "no compose files found: the check below would be vacuous"
    for compose in composes:
        text = compose.read_text(encoding="utf-8")
        assert "/ml-models" not in text, compose.name
        assert not re.search(r"allow_registering_model_via_\w+=true", text), compose.name
