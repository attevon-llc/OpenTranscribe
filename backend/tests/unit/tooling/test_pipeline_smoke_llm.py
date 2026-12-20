"""``tests/e2e/pipeline_llm.py``: which model the full-pipeline smoke talks to, and how it is registered.

Leg ``llm-real`` runs the smoke against Anthropic through the product's own provider settings;
the opt-in ``llm-local`` mode keeps the vLLM of ``--with-llm-test``. The helper is pure, so these
tests drive it with a FAKE key: they check the plumbing (provider, model, where the key goes, that
it is never echoed), never a call to the real API. The live proof is the ``llm-real`` leg.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

FAKE_KEY = "sk-ant-fake-0123456789-not-a-real-key"


def _e2e_module(name: str) -> ModuleType:
    """An ``e2e/`` helper under the bare name the e2e suite imports it by."""
    e2e = str(Path(__file__).resolve().parents[2] / "e2e")
    if e2e not in sys.path:
        sys.path.insert(0, e2e)
    return importlib.import_module(name)


llm = _e2e_module("pipeline_llm")


def test_the_default_is_the_local_model_and_the_selector_picks_anthropic() -> None:
    assert llm.llm_kind({}) == llm.LOCAL
    assert llm.llm_kind({"PIPELINE_SMOKE_LLM": "anthropic"}) == llm.ANTHROPIC
    assert llm.llm_kind({"PIPELINE_SMOKE_LLM": "local"}) == llm.LOCAL


def test_an_unknown_selector_is_an_error_not_a_silent_local_run() -> None:
    with pytest.raises(ValueError, match="PIPELINE_SMOKE_LLM"):
        llm.llm_kind({"PIPELINE_SMOKE_LLM": "anthropik"})


def test_the_anthropic_model_is_the_products_catalog_default() -> None:
    from app.core.enums import LLMProvider
    from app.core.llm_providers import spec

    catalog = spec(LLMProvider.ANTHROPIC).catalog
    assert catalog is not None
    assert llm.model_name(llm.ANTHROPIC) == catalog.default_model


def test_the_anthropic_body_uses_the_anthropic_provider_and_the_key_from_the_environment() -> None:
    body = llm.config_body(
        llm.ANTHROPIC, "Pipeline smoke Anthropic ab12", {"ANTHROPIC_API_KEY": FAKE_KEY}
    )
    assert body["provider"] == "anthropic"
    assert body["api_key"] == FAKE_KEY
    assert body["model_name"] == llm.model_name(llm.ANTHROPIC)
    # Anthropic has a fixed endpoint (supports_custom_url is False): no base_url is sent.
    assert not body.get("base_url")


def test_the_local_body_is_the_vllm_overlay_and_carries_no_real_key() -> None:
    body = llm.config_body(llm.LOCAL, "Pipeline smoke vLLM ab12", {"ANTHROPIC_API_KEY": FAKE_KEY})
    assert body["provider"] == "custom"
    assert body["base_url"] == "http://llm-test-vllm:8000/v1"
    assert FAKE_KEY not in repr(body)


def test_no_key_for_the_anthropic_body_is_an_error() -> None:
    with pytest.raises(LookupError, match="ANTHROPIC_API_KEY"):
        llm.config_body(llm.ANTHROPIC, "n", {})
    with pytest.raises(LookupError, match="ANTHROPIC_API_KEY"):
        llm.config_body(llm.ANTHROPIC, "n", {"ANTHROPIC_API_KEY": "  "})


def test_redact_removes_the_key_from_a_message_and_keeps_the_rest() -> None:
    text = f'422 {{"detail": [{{"input": {{"api_key": "{FAKE_KEY}"}}}}]}}'
    cleaned = llm.redact(text, FAKE_KEY)
    assert FAKE_KEY not in cleaned
    assert "422" in cleaned and "api_key" in cleaned


def test_redact_with_no_key_returns_the_text_unchanged() -> None:
    assert llm.redact("abc", "") == "abc"
    assert llm.redact("abc", None) == "abc"


def test_the_error_message_of_a_failed_create_never_holds_the_key() -> None:
    message = llm.create_failure("Could not create LLM config", 422, f"echo {FAKE_KEY}", FAKE_KEY)
    assert FAKE_KEY not in message
    assert "Could not create LLM config" in message and "422" in message
