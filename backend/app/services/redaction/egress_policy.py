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
