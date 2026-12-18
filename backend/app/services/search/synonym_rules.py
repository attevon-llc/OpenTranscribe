"""Validation and rendering of the admin's synonym rules (#1076 SQ-L).

Pure functions, no I/O. The rules use the Solr format that OpenSearch's ``synonym_graph``
filter reads by default (``format: solr``): ``a, b, c`` makes the terms equivalent and
``a, b => c`` rewrites the left terms to the right ones
(https://docs.opensearch.org/latest/analyzers/token-filters/synonym-graph/).

Every bound here is the ceiling on what an admin can put into a file that every search
analyzer reads, so each is a coded constant (``core/constants.py``), not a setting.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.core.constants.search import SEARCH_SYNONYMS_MAX_RULE_CHARS
from app.core.constants.search import SEARCH_SYNONYMS_MAX_RULES
from app.core.constants.search import SEARCH_SYNONYMS_MAX_TERMS_PER_RULE

KEY_TOO_MANY_RULES = "search.synonyms.too_many_rules"
KEY_EMPTY = "search.synonyms.rule_empty"
KEY_TOO_LONG = "search.synonyms.rule_too_long"
KEY_CHARACTERS = "search.synonyms.rule_characters"
KEY_NEEDS_TERMS = "search.synonyms.rule_needs_terms"
KEY_ARROW = "search.synonyms.rule_arrow"
KEY_TOO_MANY_TERMS = "search.synonyms.rule_too_many_terms"
KEY_DUPLICATE = "search.synonyms.rule_duplicate"

#: Never matches a real query term. The file may not be empty (OpenSearch does not build a
#: filter from a file with no rules), so an off or empty set still renders this one rule.
PLACEHOLDER_RULE = "ot_synonym_placeholder => ot_synonym_placeholder"

# Control characters (a newline would smuggle in a second rule), the Solr escape character,
# and a leading '#' (a comment line in the file).
_FORBIDDEN = re.compile(r"[\x00-\x08\x0a-\x1f\x7f\\]")


class SynonymRuleError(ValueError):
    """A rule the filter would misread, or a set larger than the bounds.

    Attributes:
        code: A translation key (``search.synonyms.*``) the UI renders.
        line: The 1-based rule number, or ``None`` for a whole-set error.
    """

    def __init__(self, code: str, line: int | None = None) -> None:
        """Carry the stable ``code`` and, when known, the rule's ``line`` number."""
        super().__init__(code if line is None else f"{code} (rule {line})")
        self.code = code
        self.line = line


def _terms(side: str) -> list[str]:
    return [t.strip() for t in side.split(",")]


def _normalise_rule(raw: str, line: int) -> str:
    text = " ".join(raw.split())
    if not text:
        raise SynonymRuleError(KEY_EMPTY, line)
    if len(text) > SEARCH_SYNONYMS_MAX_RULE_CHARS:
        raise SynonymRuleError(KEY_TOO_LONG, line)
    if _FORBIDDEN.search(raw) or text.startswith("#"):
        raise SynonymRuleError(KEY_CHARACTERS, line)
    sides = text.split("=>")
    if len(sides) > 2:
        raise SynonymRuleError(KEY_ARROW, line)
    groups = [_terms(side) for side in sides]
    if any(not term for group in groups for term in group):
        raise SynonymRuleError(KEY_NEEDS_TERMS, line)
    total = sum(len(group) for group in groups)
    if len(groups) == 1 and total < 2:
        raise SynonymRuleError(KEY_NEEDS_TERMS, line)
    if total > SEARCH_SYNONYMS_MAX_TERMS_PER_RULE:
        raise SynonymRuleError(KEY_TOO_MANY_TERMS, line)
    return " => ".join(", ".join(group) for group in groups)


def validate_rules(rules: Sequence[str]) -> list[str]:
    """The normalised rules, or the first rule the filter would misread.

    Raises:
        SynonymRuleError: too many rules, or a rule that is empty, too long, holds a control
            character, a backslash or a leading ``#``, has no terms on a side, has more than
            one ``=>``, has too many terms, or repeats an earlier rule (case-insensitively).
    """
    if len(rules) > SEARCH_SYNONYMS_MAX_RULES:
        raise SynonymRuleError(KEY_TOO_MANY_RULES)
    normalised: list[str] = []
    seen: set[str] = set()
    for number, raw in enumerate(rules, start=1):
        rule = _normalise_rule(raw, number)
        key = rule.casefold()
        if key in seen:
            raise SynonymRuleError(KEY_DUPLICATE, number)
        seen.add(key)
        normalised.append(rule)
    return normalised


def render_rule_file(*, enabled: bool, rules: Sequence[str]) -> str:
    """The text OpenSearch loads: the placeholder, then the rules when synonyms are on."""
    lines = [PLACEHOLDER_RULE, *(rules if enabled else ())]
    return "\n".join(lines) + "\n"
