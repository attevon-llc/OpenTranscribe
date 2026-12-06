"""Every deployment path creates the synonym directory before compose binds it (#1076 SQ-L).

``docker-compose.yml`` binds ``${MODEL_CACHE_DIR}/opensearch-synonyms`` into the backend
(read-write, it writes ``ot_synonyms.txt``) and into OpenSearch (``config/analysis``). A bind
source that does not exist is created by dockerd owned by root, and the backend (appuser) then
cannot write the rule file: OpenSearch refuses every chunk-index create that names it, and the
index falls back to no synonyms at all. The default stack's directory comes from the scripts
below; a ``--fresh`` stack's from ``scripts/lib/fresh-synonyms.sh``
(``test_fresh_synonyms_dir_isolation.py``).

Each script here lays out the model-cache directories a deployment mounts. The check is that
the synonyms directory is created on the same ``mkdir`` path as ``sentence-transformers``, its
sibling bind source, so a new installer that copies one list cannot silently drop the other.
"""

from __future__ import annotations

import re

import pytest

from tests.unit._shell_extract import REPO_ROOT

# Every script that creates the deployment's model-cache layout (installers, the managers'
# permission repair, the offline and Windows packages).
PROVISIONING_SCRIPTS = (
    "scripts/common.sh",
    "opentranscribe.sh",
    "setup-opentranscribe.sh",
    "scripts/build-offline-package.sh",
    "scripts/build-windows-installer.sh",
)


def _mkdir_text(path: str) -> str:
    """Every ``mkdir`` command in the script, continuation lines joined."""
    source = (REPO_ROOT / path).read_text().replace("\\\n", " ")
    return "\n".join(line for line in source.splitlines() if re.search(r"\bmkdir\b", line))


@pytest.mark.parametrize("path", PROVISIONING_SCRIPTS)
def test_the_synonyms_bind_source_is_created_beside_the_model_cache(path: str):
    mkdirs = _mkdir_text(path)
    assert "sentence-transformers" in mkdirs, (
        f"{path} no longer lays out the model cache; update this list"
    )
    assert "opensearch-synonyms" in mkdirs, f"{path} never creates models/opensearch-synonyms"


def test_setup_checks_the_synonyms_directory_is_writable():
    source = (REPO_ROOT / "setup-opentranscribe.sh").read_text()
    check = next(line for line in source.splitlines() if "-w models/sentence-transformers" in line)
    assert "-w models/opensearch-synonyms" in check
