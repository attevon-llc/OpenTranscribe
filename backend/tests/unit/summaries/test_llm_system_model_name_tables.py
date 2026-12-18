"""Both "which model is the system LLM" tables read the registry's env prefix.

``api/endpoints/summaries/summarization.py`` and ``services/system/stats_helpers.py`` each kept a private
provider-name dict. The first mapped ``openrouter`` to ``OPENAI_MODEL_NAME`` (it answered
the wrong model), and both silently knew only five providers, so every provider added
since showed ``default`` / ``User-configured``. They now read
``ProviderSpec.env_prefix`` (the v0.10.0 design notes, L-REG notes).
"""

from types import SimpleNamespace
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.core.enums import LLMProvider
from app.core.llm_providers import PROVIDERS
from app.schemas.summary import SummaryTaskRequest
from app.services.system.stats_helpers import get_models_info

#: Every provider with a ``<PREFIX>_MODEL_NAME`` environment fallback.
ENV_PROVIDERS = sorted(
    (p for p, s in PROVIDERS.items() if s.env_prefix is not None), key=lambda p: p.value
)


def _isolate(monkeypatch: pytest.MonkeyPatch, provider: LLMProvider) -> str:
    """Give every env-fallback provider a distinct model; return the chosen one's."""
    for other in ENV_PROVIDERS:
        prefix = PROVIDERS[other].env_prefix
        monkeypatch.setattr(settings, f"{prefix}_MODEL_NAME", f"m-{prefix}")
    monkeypatch.setattr(settings, "LLM_PROVIDER", provider.value)
    monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", False)
    return f"m-{PROVIDERS[provider].env_prefix}"


def _started_model() -> str:
    from app.api.endpoints.summaries.summarization import _start_summarization

    db = MagicMock()
    db.get.return_value = None
    request = SummaryTaskRequest(force_regenerate=False)
    with (
        patch("app.api.endpoints.summaries.summarization.summarize_transcript_task") as task,
        patch("app.tasks.summaries.summarization.send_summary_notification"),
        patch(
            "app.api.endpoints.summaries.summarization._queue_topic_companion",
            return_value="skipped",
        ),
    ):
        task.delay.return_value = SimpleNamespace(id="t-1")
        result = _start_summarization(db, "f-uuid", 1, "f-uuid", request, 1)
    return str(result["model"])


@pytest.mark.parametrize("provider", ENV_PROVIDERS)
def test_summarization_reports_the_providers_own_model(
    provider: LLMProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _isolate(monkeypatch, provider)
    assert _started_model() == expected


@pytest.mark.parametrize("provider", ENV_PROVIDERS)
def test_stats_report_the_providers_own_model(
    provider: LLMProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _isolate(monkeypatch, provider)
    assert get_models_info(MagicMock())["llm"]["name"] == expected


def test_a_provider_without_an_env_fallback_reports_the_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate(monkeypatch, LLMProvider.OPENAI)
    monkeypatch.setattr(settings, "LLM_PROVIDER", "custom")
    assert _started_model() == "default"
    assert get_models_info(MagicMock())["llm"]["name"] == "User-configured"
