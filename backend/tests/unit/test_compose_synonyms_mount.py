"""The synonym rule file reaches OpenSearch (#1076 SQ-L): one host directory, two mounts.

The backend writes ``SEARCH_SYNONYMS_DIR`` and OpenSearch reads ``config/<synonyms_path dir>``.
If either mount, or the host source they share, drifts, the index names a file OpenSearch
cannot read and creating the chunk index fails, so the three facts are checked together.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import yaml

from app.core.constants import SEARCH_SYNONYMS_DIR
from app.services.search.synonym_analysis import SYNONYMS_ANALYSIS_PATH
from tests.unit.test_compose_speaker_attribute_model_mounts import BASE
from tests.unit.test_compose_speaker_attribute_model_mounts import REPO_ROOT

OPENSEARCH_CONFIG = PurePosixPath("/usr/share/opensearch/config")


def _mounts(service: str) -> dict[str, tuple[str, bool]]:
    """``{target: (source, read_only)}``. The source holds ``:-`` defaults, so split from the right."""
    compose = yaml.safe_load((REPO_ROOT / BASE).read_text())
    mounts: dict[str, tuple[str, bool]] = {}
    for volume in compose["services"][service]["volumes"]:
        if not isinstance(volume, str):
            continue
        read_only = volume.endswith(":ro")
        spec = volume.removesuffix(":ro")
        source, target = spec.rsplit(":", 1)
        mounts[target] = (source, read_only)
    return mounts


def test_opensearch_sees_the_directory_the_backend_writes_and_cannot_write_it():
    opensearch_target = str(OPENSEARCH_CONFIG / PurePosixPath(SYNONYMS_ANALYSIS_PATH).parent)
    reader_source, reader_ro = _mounts("opensearch")[opensearch_target]
    writer_source, writer_ro = _mounts("backend")[SEARCH_SYNONYMS_DIR]
    assert reader_source == writer_source
    assert reader_ro
    assert not writer_ro


def test_the_shared_host_directory_is_the_one_a_fresh_stack_can_redirect():
    source, _ = _mounts("backend")[SEARCH_SYNONYMS_DIR]
    assert source.startswith("${SEARCH_SYNONYMS_HOST_DIR:-")
