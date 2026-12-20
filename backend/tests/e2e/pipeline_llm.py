"""Which language model the full-pipeline smoke talks to, and the body that registers it.

``llm`` (leg ``llm-real``) registers Anthropic through the product's own LLM settings API; the key
comes from ``ANTHROPIC_API_KEY`` in this process's environment, which
``scripts/test/smoke-on-built.sh`` sets for this one process (never argv, never a file). ``local``
(``smoke-on-built.sh llm-local``, ``run-dev-tests.sh --with-pipeline-smoke``) keeps the vLLM of
``--with-llm-test``. Nothing here reads a ``.env`` file, and no message built here carries the key.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

ANTHROPIC = "anthropic"
LOCAL = "local"
SELECTOR_ENV = "PIPELINE_SMOKE_LLM"
KEY_ENV = "ANTHROPIC_API_KEY"

#: vLLM ``--served-model-name`` of deploy/compose/dev/docker-compose.llm-test.yml, NOT the HF repo id:
#: vLLM's /v1/chat/completions only recognizes the served name.
LOCAL_SERVED_MODEL_NAME = "gemma-4-e4b"
LOCAL_URL_FOR_BACKEND = "http://llm-test-vllm:8000/v1"


def llm_kind(environ: Mapping[str, str] = os.environ) -> str:
    """``ANTHROPIC`` or ``LOCAL`` (the default) from ``PIPELINE_SMOKE_LLM``; anything else is an error."""
    value = environ.get(SELECTOR_ENV, LOCAL).strip().lower() or LOCAL
    if value not in (ANTHROPIC, LOCAL):
        raise ValueError(f"{SELECTOR_ENV} must be '{ANTHROPIC}' or '{LOCAL}', not {value!r}")
    return value


def anthropic_key(environ: Mapping[str, str] = os.environ) -> str:
    """The key in the environment, or ``""`` when there is none."""
    return environ.get(KEY_ENV, "").strip()


def model_name(kind: str, environ: Mapping[str, str] = os.environ) -> str:
    """The model the smoke registers: the catalog's default for Anthropic, the served name locally."""
    if kind == ANTHROPIC:
        from app.core.enums import LLMProvider
        from app.core.llm_providers import spec

        catalog = spec(LLMProvider.ANTHROPIC).catalog
        assert catalog is not None, "the Anthropic provider has no catalog entry"
        return catalog.default_model
    return environ.get("LLM_TEST_SERVED_MODEL_NAME", LOCAL_SERVED_MODEL_NAME)


def config_body(kind: str, name: str, environ: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The ``POST /api/llm-settings`` body for ``kind``; no key for Anthropic is a ``LookupError``."""
    if kind == ANTHROPIC:
        key = anthropic_key(environ)
        if not key:
            raise LookupError(f"{KEY_ENV} is not set in the environment of the smoke")
        # supports_custom_url is False for Anthropic: the endpoint is fixed, so no base_url.
        return {
            "name": name,
            "provider": ANTHROPIC,
            "model_name": model_name(kind, environ),
            "api_key": key,
        }
    return {
        "name": name,
        "provider": "custom",
        "model_name": model_name(kind, environ),
        "base_url": LOCAL_URL_FOR_BACKEND,
        "api_key": "not-needed-local",
    }


def redact(text: str, key: str | None) -> str:
    """``text`` with every occurrence of ``key`` replaced (an API error may echo the request body)."""
    return text.replace(key, "***") if key else text


def create_failure(what: str, status: int, body: str, key: str | None) -> str:
    """An assertion message for a failed create that cannot carry ``key``."""
    return redact(f"{what}: {status} {body}", key)
