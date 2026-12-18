"""Synonym rule validation and rendering (#1076 SQ-L): bounds, shape, and what reaches the file."""

import pytest

import app.core.constants.search as search_constants
from app.services.search import synonym_rules as rules_mod
from app.services.search.synonym_rules import SynonymRuleError
from app.services.search.synonym_rules import render_rule_file
from app.services.search.synonym_rules import validate_rules


def test_equivalence_and_mapping_rules_are_accepted_and_normalised():
    assert validate_rules(["  Car ,  auto  ", "tv=>television, telly"]) == [
        "Car, auto",
        "tv => television, telly",
    ]


@pytest.mark.parametrize(
    ("rule", "code"),
    [
        ("", rules_mod.KEY_EMPTY),
        ("   ", rules_mod.KEY_EMPTY),
        ("lonely", rules_mod.KEY_NEEDS_TERMS),
        ("a,", rules_mod.KEY_NEEDS_TERMS),
        ("a => ", rules_mod.KEY_NEEDS_TERMS),
        (" => b", rules_mod.KEY_NEEDS_TERMS),
        ("a => b => c", rules_mod.KEY_ARROW),
        ("a\nb, c", rules_mod.KEY_CHARACTERS),
        ("a, b\x00", rules_mod.KEY_CHARACTERS),
        ("a\\, b", rules_mod.KEY_CHARACTERS),
        ("# a, b", rules_mod.KEY_CHARACTERS),
        (
            "x" * (search_constants.SEARCH_SYNONYMS_MAX_RULE_CHARS + 1) + ", y",
            rules_mod.KEY_TOO_LONG,
        ),
        (
            ", ".join(
                f"t{i}" for i in range(search_constants.SEARCH_SYNONYMS_MAX_TERMS_PER_RULE + 1)
            ),
            rules_mod.KEY_TOO_MANY_TERMS,
        ),
    ],
)
def test_a_malformed_rule_is_refused_with_its_code_and_line(rule, code):
    with pytest.raises(SynonymRuleError) as err:
        validate_rules(["ok, fine", rule])
    assert err.value.code == code
    assert err.value.line == 2


def test_the_rule_count_is_bounded():
    many = [f"a{i}, b{i}" for i in range(search_constants.SEARCH_SYNONYMS_MAX_RULES + 1)]
    with pytest.raises(SynonymRuleError) as err:
        validate_rules(many)
    assert err.value.code == rules_mod.KEY_TOO_MANY_RULES
    assert validate_rules(many[:-1])


def test_a_duplicate_rule_is_refused_case_insensitively():
    with pytest.raises(SynonymRuleError) as err:
        validate_rules(["Car, auto", "car,  AUTO"])
    assert (err.value.code, err.value.line) == (rules_mod.KEY_DUPLICATE, 2)


def test_an_empty_or_disabled_set_renders_only_the_placeholder_rule():
    # OpenSearch refuses to load a synonym file with no rules, so the file is never empty.
    placeholder = render_rule_file(enabled=True, rules=[])
    assert placeholder == render_rule_file(enabled=False, rules=["a, b"])
    assert "a, b" not in placeholder
    assert placeholder.strip().count("\n") == 0


def test_an_enabled_set_renders_the_placeholder_then_every_rule():
    text = render_rule_file(enabled=True, rules=["a, b", "c => d"])
    lines = text.strip().splitlines()
    assert lines[1:] == ["a, b", "c => d"]
