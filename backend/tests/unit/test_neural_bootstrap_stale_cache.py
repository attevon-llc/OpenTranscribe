"""A model cache holding the zip but not its config.json is repaired, not counted as ready.

Before #638 the downloader saved only the zip. The bootstrap called the downloader (which now
fetches the missing config.json beside a cached zip) only when NO local model existed, so an
older cache counted as "found locally", offline registration then failed for the missing
config, and every fresh OpenSearch on that cache stayed keyword-only. Found seeding the demo
from this host's long-lived model cache.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from app.core.config import settings
from app.services.search import neural_bootstrap as nb


class _CacheService:
    """The ML service surface ``_bootstrap_local_mode`` touches, over a fake cache."""

    def __init__(self, *, registrable: bool) -> None:
        self.registrable = registrable
        self.active_model_id: str | None = None

    def configure_ml_settings(self) -> bool:
        return True

    def get_available_local_models(self) -> list[dict[str, object]]:
        return [{"short_name": "all-MiniLM-L6-v2"}]  # the zip IS there either way

    def can_register_offline(self, _model_name: str) -> bool:
        return self.registrable

    def get_active_model_id(self) -> str | None:
        return self.active_model_id

    def get_local_model_path(self, _model_name: str) -> str:
        return "/ml-models/all-MiniLM-L6-v2/model.zip"

    def ensure_model_deployed(self, _model_name: str) -> str | None:
        return "model-1" if self.registrable else None

    def set_active_model_id(self, model_id: str) -> None:
        self.active_model_id = model_id


def _run(service: _CacheService, downloaded: list[str]) -> nb.BootstrapResult:
    def _download(model_name: str) -> str:
        downloaded.append(model_name)
        service.registrable = True  # what fetching the config.json achieves
        return "/ml-models/all-MiniLM-L6-v2/model.zip"

    with (
        patch(
            "app.services.search.model_downloader.check_internet_connectivity", return_value=True
        ),
        patch(
            "app.services.search.model_downloader.ensure_model_downloaded", side_effect=_download
        ),
        patch("app.services.search.pipelines.ensure_neural_ingest_pipeline", return_value=True),
    ):
        return nb._bootstrap_local_mode(service)


def test_a_zip_without_its_config_is_sent_to_the_downloader():
    """Must fire: the cached zip alone used to skip the repair and leave search degraded."""
    downloaded: list[str] = []

    result = _run(_CacheService(registrable=False), downloaded)

    assert downloaded == [settings.OPENSEARCH_NEURAL_MODEL]
    assert result.state == "ok"


def test_a_complete_cache_is_not_downloaded_again():
    """Must stay clean: a registrable cache never reaches the downloader."""
    downloaded: list[str] = []

    result = _run(_CacheService(registrable=True), downloaded)

    assert downloaded == []
    assert result.state == "ok"


@pytest.mark.parametrize("config", [None, {"model_config": {"model_type": "bert"}}])
def test_can_register_offline_requires_the_config(tmp_path, config):
    import json

    from app.services.search.ml_model_service import OpenSearchMLModelService

    zip_path = tmp_path / "model.zip"
    zip_path.write_bytes(b"zip")
    if config is not None:
        (tmp_path / "config.json").write_text(json.dumps(config))
    service = OpenSearchMLModelService.__new__(OpenSearchMLModelService)
    with patch.object(OpenSearchMLModelService, "get_local_model_path", return_value=zip_path):
        assert service.can_register_offline("any/model") is (config is not None)
