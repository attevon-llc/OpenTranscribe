"""Estimate the cost of recorded LLM usage.

Every number here is an **estimate shown to a human**, never an invoice. Rates
change, deployments negotiate their own, and a self-hoster on a local model pays
nothing at all — so the API and UI label these as estimates and fall back to
showing raw token counts whenever a model is unpriced.

Two rules this module exists to enforce:

* **Partner platforms are priced separately from first-party.** Amazon Bedrock is
  operated by AWS with its own rate card, so a Bedrock call must never be priced
  off Anthropic's published first-party rates. Rates are therefore keyed by
  ``(provider, model)``, not by model alone.
* **Cache tokens are not input tokens.** Cache *reads* bill far below the uncached
  input rate and cache *writes* above it. Folding either into the input count
  misprices every cache-enabled deployment, so they are priced on their own lines.

Unknown model → ``None``, not zero. A deployment running a model we have no rate
for should show "not priced", because a confident $0.00 is a worse answer than an
honest blank.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from dataclasses import replace
from decimal import Decimal

logger = logging.getLogger(__name__)

#: When the rates below were last checked against the vendors' published pricing.
#: Surfaced through the API so a stale table is visible rather than silently trusted.
RATES_VERIFIED_ON = "2026-11-29"


@dataclass(frozen=True)
class ModelRate:
    """Rates in USD per 1,000,000 tokens."""

    input_per_mtok: Decimal
    output_per_mtok: Decimal
    #: Cache read/write rates. Left None where a vendor does not publish them
    #: separately, in which case cache tokens are priced at the input rate.
    cache_read_per_mtok: Decimal | None = None
    cache_write_per_mtok: Decimal | None = None
    #: Rates for ONE request whose prompt (uncached input plus cache reads and writes) is
    #: over ``long_prompt_above`` tokens. None where the model has a single price.
    long_prompt: ModelRate | None = None
    long_prompt_above: int | None = None


def _r(inp: str, out: str, cr: str | None = None, cw: str | None = None) -> ModelRate:
    return ModelRate(
        input_per_mtok=Decimal(inp),
        output_per_mtok=Decimal(out),
        cache_read_per_mtok=Decimal(cr) if cr is not None else None,
        cache_write_per_mtok=Decimal(cw) if cw is not None else None,
    )


def _tiered(base: ModelRate, long_prompt: ModelRate, *, above: int) -> ModelRate:
    return replace(base, long_prompt=long_prompt, long_prompt_above=above)


#: Prompt length above which a tiered model (Claude Haiku 5.5) bills one request at its
#: long-prompt rates. Callers that sum requests group by it per request.
LONG_PROMPT_TOKENS = 100_000

#: First-party Anthropic API rates, from https://platform.claude.com/docs/en/about-claude/pricing
#: (base input, output, cache hit, 5-minute cache write). Cache hits are 0.1x input on most
#: models, 0.05x on Opus 5.5 and Sonnet 5.5, 0.025x on Fable 5.1 and 5.2.
_ANTHROPIC_RATES: dict[str, ModelRate] = {
    "claude-fable-5-2": _r("8", "40", "0.20", "10"),
    "claude-fable-5-1": _r("10", "50", "0.25", "12.50"),
    "claude-fable-5": _r("10", "50", "1", "12.50"),
    "claude-opus-5-5": _r("4", "20", "0.20", "5"),
    "claude-opus-5": _r("5", "25", "0.50", "6.25"),
    "claude-opus-4-8": _r("5", "25", "0.50", "6.25"),
    "claude-opus-4-7": _r("5", "25", "0.50", "6.25"),
    "claude-opus-4-6": _r("5", "25", "0.50", "6.25"),
    "claude-opus-4-5": _r("5", "25", "0.50", "6.25"),
    "claude-sonnet-5-5": _r("2", "10", "0.10", "2.50"),
    "claude-sonnet-5": _r("2", "10", "0.20", "2.50"),
    "claude-sonnet-4-6": _r("3", "15", "0.30", "3.75"),
    "claude-sonnet-4-5": _r("3", "15", "0.30", "3.75"),
    "claude-haiku-5-5": _tiered(
        _r("0.10", "0.50", "0.01", "0.125"),
        _r("0.50", "2.50", "0.05", "0.625"),
        above=LONG_PROMPT_TOKENS,
    ),
    "claude-haiku-4-5": _r("1", "5", "0.10", "1.25"),
}

#: ``GET /v1/models`` names dated snapshots (``claude-haiku-4-5-20251001``) while a
#: configuration usually holds the alias; both are the same model at the same price.
_SNAPSHOT_SUFFIX = re.compile(r"-\d{8}$")

#: Providers whose model IDs are the first-party Anthropic strings.
_ANTHROPIC_PROVIDERS = frozenset({"anthropic", "claude"})


def get_rate(provider: str, model: str, *, local: bool | None = None) -> ModelRate | None:
    """Look up the rate for a provider/model pair, or None when unpriced.

    A model on this deployment (``local`` True, recorded on the usage event from
    ``redaction.llm_guard.is_local_provider``) costs nothing per token: the operator already
    paid for the hardware, and saying "free" rather than "unpriced" is what lets the UI tell
    them apart. Locality is decided by where the endpoint is, never by the provider name: a
    ``vllm`` or ``ollama`` configuration pointed at a hosted service bills per token like any
    other API, so without a recorded ``local`` flag it is unpriced, not $0 (issue #790).
    """
    provider = (provider or "").lower()
    model = (model or "").strip()

    if local is True:
        return _r("0", "0")

    if provider in _ANTHROPIC_PROVIDERS:
        return _ANTHROPIC_RATES.get(model) or _ANTHROPIC_RATES.get(_SNAPSHOT_SUFFIX.sub("", model))

    if provider == "bedrock":
        # Bedrock is AWS-operated with its own rate card. We deliberately do NOT
        # reuse the first-party table: the numbers differ, and quietly pricing a
        # Bedrock call at Anthropic's rates would produce a confidently wrong
        # figure. Bedrock usage reports tokens only until a rate table is added
        # from AWS's published pricing (which also needs a model-ID normalizer,
        # since Bedrock IDs carry geo/vendor prefixes and a dated version suffix).
        return None

    return None


def estimate_cost_usd(
    *,
    provider: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    local: bool | None = None,
    long_prompt: bool | None = None,
) -> Decimal | None:
    """Estimate the USD cost of one exchange, or None when the model is unpriced.

    ``local`` is the event's recorded locality (see :func:`get_rate`).

    ``long_prompt`` picks a model's long-prompt tier. None (one exchange) decides it from
    this exchange's own prompt length; a caller that passes SUMMED counts must state it,
    because the tier is a property of each request and a sum of short ones is not long.

    ``prompt_tokens`` is treated as the *uncached* input count. Providers report
    cache reads and writes separately from it, so they are added on their own
    lines rather than assumed to be included.
    """
    rate = get_rate(provider, model, local=local)
    if rate is None:
        return None
    if rate.long_prompt is not None and rate.long_prompt_above is not None:
        if long_prompt is None:
            prompt_length = prompt_tokens + cache_read_tokens + cache_write_tokens
            long_prompt = prompt_length > rate.long_prompt_above
        if long_prompt:
            rate = rate.long_prompt

    million = Decimal(1_000_000)
    cost = (Decimal(prompt_tokens) * rate.input_per_mtok) / million
    cost += (Decimal(completion_tokens) * rate.output_per_mtok) / million

    read_rate = (
        rate.cache_read_per_mtok if rate.cache_read_per_mtok is not None else rate.input_per_mtok
    )
    write_rate = (
        rate.cache_write_per_mtok if rate.cache_write_per_mtok is not None else rate.input_per_mtok
    )
    cost += (Decimal(cache_read_tokens) * read_rate) / million
    cost += (Decimal(cache_write_tokens) * write_rate) / million

    return cost
