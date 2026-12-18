"""No LLM provider is special-cased outside the provider registry (v0.10.0 exit criterion 1).

Every provider fact lives on its :class:`~app.core.llm_providers.ProviderSpec`; seams read the
spec instead of asking ``if provider == LLMProvider.X`` (the v0.10.0 design notes).
This AST guard keeps it that way across ``backend/app``. It flags:

1. any ``LLMProvider.<MEMBER>`` reference (a branch, a member set, a member-keyed table);
2. in LLM-plane modules (``llm`` in the path, the chat packages, or a module that names
   ``LLMProvider``): a comparison of a provider expression against a provider string literal
   (``str(row.provider) == "bedrock"``), and a ``*PROVIDER*`` name bound to a collection of
   provider string literals (``_ANTHROPIC_PROVIDERS = frozenset({"anthropic", "claude"})``).

``ALLOWED`` lists the modules whose provider-keyed code is deliberately not a registry fact,
each with its reason. An entry with no finding left fails the run, so the list only shrinks.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

from app.core.enums import LLMProvider

APP = Path(__file__).resolve().parents[2] / "app"
#: Where the provider vocabulary itself is defined.
REGISTRY = frozenset({"core/enums.py", "core/llm_providers.py"})
MEMBERS = frozenset(p.name for p in LLMProvider)
VALUES = frozenset(p.value for p in LLMProvider)

ALLOWED: dict[str, str] = {
    "services/redaction/llm_guard.py": (
        "is_local_provider is the ONE locality authority; plan §4.2 rule 1 keeps locality out "
        "of the registry and this module unedited"
    ),
    "services/llm/llm_reasoning.py": (
        "PROBEABLE_PROVIDERS is earned by a live measurement, a different kind of fact from a "
        "static spec (plan §4.2 rule 3)"
    ),
    "services/llm/llm_context_window.py": (
        "DISCOVERABLE_PROVIDERS and the per-server probe it selects are earned by measurement "
        "(plan §4.2 rule 3)"
    ),
    "api/endpoints/llm/llm_local_endpoints.py": (
        "the fixed table of local servers names the provider each discovered row is saved as; "
        "data about those servers, not a branch on a configuration"
    ),
}


def _is_llm_plane(rel: str, source: str) -> bool:
    return (
        "llm" in rel
        or rel.startswith(("services/chat/", "api/endpoints/chat/"))
        or "LLMProvider" in source
    )


def _provider_literals(node: ast.AST) -> list[str]:
    """Provider string literals in ``node`` (a constant or a literal collection of them)."""
    return [
        sub.value
        for sub in ast.walk(node)
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value in VALUES
    ]


def _names_enum(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id.endswith("LLMProvider")
    if isinstance(node, ast.Attribute):
        return node.attr.endswith("LLMProvider")
    return False


def findings_in_source(source: str, rel: str) -> list[str]:
    """Every provider special case in ``source`` (module path ``rel`` under ``app/``)."""
    tree = ast.parse(source)
    llm_plane = _is_llm_plane(rel, source)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in MEMBERS and _names_enum(node.value):
            found.append(f"{rel}:{node.lineno}: LLMProvider.{node.attr}")
        if not llm_plane:
            continue
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            literals = [lit for op in operands for lit in _provider_literals(op)]
            if literals and "provider" in ast.unparse(node).lower():
                found.append(f"{rel}:{node.lineno}: compares a provider with {literals}")
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            named = [t.id for t in targets if isinstance(t, ast.Name)]
            literals = _provider_literals(node.value)
            if literals and any("PROVIDER" in name.upper() for name in named):
                found.append(f"{rel}:{node.lineno}: {named[0]} lists providers {literals}")
    return found


@functools.cache
def _app_findings() -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for path in sorted(APP.rglob("*.py")):
        rel = path.relative_to(APP).as_posix()
        if rel in REGISTRY:
            continue
        hits = findings_in_source(path.read_text(encoding="utf-8"), rel)
        if hits:
            out[rel] = tuple(hits)
    return out


def test_no_provider_special_case_outside_the_registry() -> None:
    offenders = [hit for rel, hits in _app_findings().items() if rel not in ALLOWED for hit in hits]
    assert offenders == [], (
        "Provider special-casing outside app/core/llm_providers.py. Put the fact on the "
        "provider's ProviderSpec and read it from there:\n" + "\n".join(offenders)
    )


def test_every_allowlist_entry_still_has_a_finding_and_a_reason() -> None:
    findings = _app_findings()
    assert findings, "the scan found nothing at all: it is not reading app/"
    stale = [rel for rel in ALLOWED if rel not in findings]
    assert stale == [], f"allowlisted but clean now, delete the entry: {stale}"
    assert all(len(reason) > 40 for reason in ALLOWED.values())


def test_the_chat_service_is_never_allowlisted() -> None:
    """Exit criterion 1 verbatim: no provider-special-cased code in the chat service."""
    assert not [rel for rel in ALLOWED if rel.startswith(("services/chat/", "api/endpoints/chat/"))]


def test_detector_fires_on_each_shape() -> None:
    enum_branch = "if cfg.provider == LLMProvider.OPENAI:\n    pass\n"
    aliased = "if p in (schemas.LLMProvider.CLAUDE,):\n    pass\n"
    string_branch = 'if str(row.provider) != "bedrock":\n    pass\n'
    reversed_in = 'ok = "bedrock" in (new_provider, old_provider)\n'
    member_set = '_ANTHROPIC_PROVIDERS = frozenset({"anthropic", "claude"})\n'
    assert findings_in_source(enum_branch, "services/anything.py")
    assert findings_in_source(aliased, "services/anything.py")
    assert findings_in_source(string_branch, "services/llm_x.py")
    assert findings_in_source(reversed_in, "api/endpoints/llm_x.py")
    assert findings_in_source(member_set, "services/chat/pricing.py")


def test_detector_stays_quiet_on_lookalikes() -> None:
    spec_read = "if spec(cfg.provider).requires_api_key:\n    pass\n"
    category = 'if category == "custom":\n    pass\n'
    other_domain = 'if provider == "openai":\n    pass\n'
    assert findings_in_source(spec_read, "services/llm_x.py") == []
    assert findings_in_source(category, "services/llm_x.py") == []
    # An ASR module's own "openai" provider is not an LLM provider.
    assert findings_in_source(other_domain, "services/asr/factory.py") == []
