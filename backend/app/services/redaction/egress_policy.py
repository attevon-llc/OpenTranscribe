"""The redaction policy for text that is about to leave the deployment for an LLM provider.

A resolved :class:`~app.core.redaction_config.EffectiveRedactionConfig` describes what a
person wants to SEE. Text bound for a provider is a different surface, and the transforms
here turn the first into the second. Both egress planes call them: the batch tasks through
``llm_guard.resolve_llm_masking`` and chat through ``chat/redactor``. One implementation, so
the two planes cannot disagree about what "masked for a provider" means.
"""

from __future__ import annotations

import copy
import dataclasses
from typing import Any
from typing import cast

from app.core import redaction_defaults


def egress_style[Cfg](cfg: Cfg) -> Cfg:
    """Force a non-revealing masking style for provider-bound text.

    Called where masked text is actually produced for a provider (``chat/redactor``'s
    ``_mask_inline`` and ``_mask_from_spans``) and on the config ``resolve_llm_masking``
    hands the batch transcript builders, never sprinkled at each caller, so a new masking
    path inherits it instead of reintroducing the bug this function fixes.

    ``blur`` is the confirmed leak: ``spans.py::placeholder`` embeds the ORIGINAL text
    inside the emitted ``<span>`` markup so the UI can blur it via CSS and reveal it on
    hover for an authorized viewer. Sent to an LLM provider, that markup is not blurred at
    all: it is the plaintext, with tags around it.

    ``first_letter`` is forced too, deliberately, even though it is a smaller leak: it
    exists to let a *display* reader recognize which entity was there (``J*** ****``)
    without full disclosure, which is a display-only justification that does not apply to
    a provider. A short secret (a 4-digit PIN, a short name) can be fully identified from
    one revealed character plus context.

    ``asterisks`` reveals no original characters, only a span's length, so it is arguably
    already egress-safe. It is forced to ``label`` anyway, for consistency with
    ``redaction/summary_redaction.py::resolve_summary_leaf_policy``, which forces every
    non-``label`` style for a rendered-prose egress-adjacent surface without carving out an
    exception for it either. A reviewer checking one call site never has to re-derive
    which styles are safe.

    Fails closed by construction: the style is forced HERE rather than trusted from
    ``cfg``, because ``cfg.style`` flows in from a user's own stored preference,
    unvalidated.

    Args:
        cfg: The resolved policy (a dataclass, or a duck-typed test double).

    Returns:
        ``cfg`` itself when its style is already ``label``, otherwise a copy with
        ``style="label"``. The caller's object is never mutated.
    """
    if getattr(cfg, "style", "label") == "label":
        return cfg
    if dataclasses.is_dataclass(cfg) and not isinstance(cfg, type):
        return dataclasses.replace(cfg, style="label")
    # A duck-typed config (a test double) that is not a dataclass instance: copy, then
    # override, so the caller's object keeps its own style.
    clone: Any = copy.copy(cfg)
    clone.style = "label"
    return cast("Cfg", clone)


def for_remote_llm[Cfg](cfg: Cfg) -> Cfg:
    """The policy for text bound for a REMOTE LLM provider: ``cfg`` with the PII floor applied.

    Owner decision D1 (v0.10.0 plan §6.3, option b). Masking used to need the owner's own
    ``enabled and redact_before_llm``, so a user who turned redaction off sent their
    transcripts to OpenAI, Gemini or any other third party verbatim. With the admin setting
    ``redaction.mask_pii_for_remote_llm`` on (the coded default), a remote call is masked as
    if the policy were ``enabled=True, redact_before_llm=True`` with ``pii`` among its
    categories and detectors and at least the default PII entities. Everything the policy
    already masked stays masked: the floor only adds.

    Only the provider-bound copy changes. What a person sees, and the stored preference, are
    untouched, and a LOCAL provider never reaches this function: the caller decides locality
    with ``llm_guard.is_local_provider``, which fails closed (unknown reads remote).

    Args:
        cfg: The resolved policy (a dataclass, or a duck-typed test double).

    Returns:
        ``cfg`` itself when the admin switched the floor off, otherwise a copy with the floor
        applied. A config that does not say reads as floor ON. The caller's object is never
        mutated.
    """
    if not getattr(cfg, "mask_pii_for_remote_llm", True):
        return cfg
    floored = {
        "enabled": True,
        "redact_before_llm": True,
        "enabled_categories": set(getattr(cfg, "enabled_categories", None) or set()) | {"pii"},
        "detectors": set(getattr(cfg, "detectors", None) or set()) | {"pii"},
        "pii_entities": set(getattr(cfg, "pii_entities", None) or set())
        | set(redaction_defaults.DEFAULT_REDACTION_PII_ENTITIES),
    }
    if dataclasses.is_dataclass(cfg) and not isinstance(cfg, type):
        return dataclasses.replace(cfg, **floored)
    clone = copy.copy(cfg)
    for name, value in floored.items():
        setattr(clone, name, value)
    return clone
