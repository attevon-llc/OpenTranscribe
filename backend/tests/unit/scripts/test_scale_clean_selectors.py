"""``clean`` selects a dataset's organizations by their exact slug, not by a prefix."""

from __future__ import annotations

import re

from sqlalchemy.dialects import postgresql

from app.scripts.scale_dataset import clean_queries
from app.scripts.scale_dataset.ids import org_slug_regex


def test_a_dataset_does_not_claim_the_orgs_of_a_dataset_named_after_its_prefix() -> None:
    pattern = org_slug_regex("a")
    assert re.match(pattern, "a-org-1") and re.match(pattern, "a-org-12")
    assert not re.match(pattern, "a-org-1-org-1")  # dataset "a-org-1"'s first org
    assert not re.match(pattern, "a-org-mine")  # a hand-made org that merely starts like one
    assert not re.match(pattern, "b-org-1")


def test_the_dataset_id_is_escaped() -> None:
    assert not re.match(org_slug_regex("a-b"), "aXb-org-1")


def test_the_organization_predicate_is_a_regex_match_on_the_exact_pattern() -> None:
    sql = str(
        clean_queries._orgs("a").compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "~" in sql and "LIKE" not in sql.upper()
    assert org_slug_regex("a") in sql
