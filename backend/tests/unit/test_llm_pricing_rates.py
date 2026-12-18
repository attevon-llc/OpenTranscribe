"""First-party Anthropic rates match the published price list, per request.

Source: https://platform.claude.com/docs/en/about-claude/pricing (read 2026-11-29). The
table had no rate for any current model, so Settings > AI usage reported "some models
have no known price" for a deployment on Claude Haiku 5.5, and it still priced Claude
Sonnet 5 at the $3/$15 that Anthropic cancelled ($2/$10 is now standard).

Claude Haiku 5.5 is priced by prompt length: a request whose prompt (uncached input plus
cache reads and writes) is over 100,000 tokens pays the higher rates. That is a property of
ONE request, so a monthly sum of many short requests must never be priced as long.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services.chat.pricing import estimate_cost_usd
from app.services.chat.pricing import get_rate

MILLION = 1_000_000


@pytest.mark.parametrize(
    ("model", "inp", "out", "cache_read", "cache_write"),
    [
        ("claude-fable-5-2", "8", "40", "0.20", "10"),
        ("claude-fable-5-1", "10", "50", "0.25", "12.50"),
        ("claude-fable-5", "10", "50", "1", "12.50"),
        ("claude-opus-5-5", "4", "20", "0.20", "5"),
        ("claude-opus-5", "5", "25", "0.50", "6.25"),
        ("claude-opus-4-8", "5", "25", "0.50", "6.25"),
        ("claude-opus-4-7", "5", "25", "0.50", "6.25"),
        ("claude-opus-4-6", "5", "25", "0.50", "6.25"),
        ("claude-sonnet-5-5", "2", "10", "0.10", "2.50"),
        ("claude-sonnet-5", "2", "10", "0.20", "2.50"),
        ("claude-sonnet-4-6", "3", "15", "0.30", "3.75"),
        ("claude-haiku-5-5", "0.10", "0.50", "0.01", "0.125"),
        ("claude-haiku-4-5", "1", "5", "0.10", "1.25"),
    ],
)
def test_published_first_party_rates(model, inp, out, cache_read, cache_write):
    rate = get_rate("anthropic", model)

    assert rate is not None, f"{model} is unpriced"
    assert rate.input_per_mtok == Decimal(inp)
    assert rate.output_per_mtok == Decimal(out)
    assert rate.cache_read_per_mtok == Decimal(cache_read)
    assert rate.cache_write_per_mtok == Decimal(cache_write)


def test_a_dated_snapshot_id_is_priced_like_its_alias():
    """``GET /v1/models`` names snapshots (``claude-haiku-4-5-20251001``); either id may be stored."""
    assert get_rate("anthropic", "claude-haiku-4-5-20251001") == get_rate(
        "anthropic", "claude-haiku-4-5"
    )
    assert get_rate("anthropic", "claude-opus-4-5-20251101") is not None


def test_haiku_5_5_at_the_threshold_pays_the_base_rate():
    cost = estimate_cost_usd(
        provider="anthropic",
        model="claude-haiku-5-5",
        prompt_tokens=60_000,
        completion_tokens=MILLION,
        cache_read_tokens=40_000,
    )

    # 60k x 0.10 + 1M x 0.50 + 40k x 0.01, per million
    assert cost == Decimal("0.006") + Decimal("0.50") + Decimal("0.0004")


def test_haiku_5_5_over_the_threshold_pays_the_long_prompt_rate():
    cost = estimate_cost_usd(
        provider="anthropic",
        model="claude-haiku-5-5",
        prompt_tokens=60_000,
        completion_tokens=MILLION,
        cache_read_tokens=40_001,
    )

    # Cache reads count toward the prompt length: 100,001 tokens is a long prompt.
    # 60k x 0.50 + 1M x 2.50 + 40,001 x 0.05, per million
    assert cost == Decimal("0.03") + Decimal("2.50") + Decimal("0.00200005")


def test_an_aggregate_of_short_requests_is_not_priced_as_one_long_prompt():
    """A caller that sums many requests states the tier instead of letting the sum decide."""
    cost = estimate_cost_usd(
        provider="anthropic",
        model="claude-haiku-5-5",
        prompt_tokens=500_000,
        completion_tokens=0,
        long_prompt=False,
    )

    assert cost == Decimal("0.05")


def test_the_catalog_prefills_current_priced_claude_models():
    """The Create configuration form pre-fills these; a retired id there fails on first use.

    The OpenRouter slug spells the version with a dot (``anthropic/claude-haiku-4.5``) where
    the first-party id uses a dash, so it is compared in first-party form.
    """
    from app.api.endpoints.llm.llm_provider_catalog import _get_provider_defaults

    defaults = {str(d.provider.value): d.default_model for d in _get_provider_defaults()}

    assert get_rate("anthropic", defaults["anthropic"]) is not None
    openrouter = defaults["openrouter"]
    assert openrouter.startswith("anthropic/")
    first_party = openrouter.removeprefix("anthropic/").replace(".", "-")
    assert get_rate("anthropic", first_party) is not None
