"""`download-models.py --only <group>` asks for a Hugging Face token only for groups that need one.

NLTK corpora come from NLTK's own CDN, so the airgap prefetch of that group must work on an
install with no token. A Hugging Face group (pyannote) still refuses to run without one. The
OpenSearch neural-model group is gone (v0.8.0, FD-7): the engine embeds search text.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

DOWNLOADER_PY = Path(__file__).resolve().parents[3] / "scripts" / "download-models.py"

pytestmark = pytest.mark.skipif(
    not DOWNLOADER_PY.exists(), reason="scripts/download-models.py not present in this checkout"
)


@pytest.fixture(autouse=True)
def _restore_torch_patches():
    """Put back what importing the downloader patches process-wide.

    Loading ``download-models.py`` replaces ``torch.load`` and, on a host without MPS,
    ``torch.mps.empty_cache``. Left in place, ``test_download_models_cpu_only`` later captures the
    already-guarded function as "the real one" and cannot see the original error.
    """
    torch = pytest.importorskip("torch")
    saved_load = torch.load
    saved_empty_cache = torch.mps.empty_cache
    try:
        yield
    finally:
        torch.load = saved_load
        torch.mps.empty_cache = saved_empty_cache


def _load():
    spec = importlib.util.spec_from_file_location("download_models_under_test", DOWNLOADER_PY)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("group", "needs_token"), [("nltk", False), ("pyannote", True)])
def test_token_requirement_per_group(monkeypatch, tmp_path, group, needs_token):
    mod = _load()
    calls: list[str] = []

    def fake_download() -> dict[str, object]:
        calls.append(group)
        return {}

    monkeypatch.setitem(mod.DOWNLOAD_GROUPS, group, fake_download)
    monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["download-models.py", "--only", group])
    exit_code = 0
    try:
        mod.main()
    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else 1
    if needs_token:
        assert calls == [] and exit_code == 1, "a Hugging Face group ran without a token"
    else:
        assert calls == [group], (
            f"--only {group} was refused for a missing HF token (exit {exit_code})"
        )


def test_there_is_no_opensearch_download_group():
    mod = _load()
    assert "opensearch" not in mod.DOWNLOAD_GROUPS
    assert "opensearch" not in mod.GROUPS_WITHOUT_HF_TOKEN
