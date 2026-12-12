"""The search-space statement that reads ``media_file`` plans soundly on a library-sized world.

``test_space_query_plans.py`` proves (forced mode) that every ``space_queries`` and
``space_overview_queries`` statement CAN be served by an index; their tables hold one row per
tenant or per embedding space, so a natural plan of them proves nothing more. The one that reads
a big table is ``language_mix``, the per-language file count of a whole tenant the model picker
shows: here it runs over ``plan_worlds.LIBRARY_SEED`` (50,000 files) as the request role. Needs
Postgres.

A tenant-wide aggregate reads every file of the tenant by definition, and on a single-
organization deployment (most of them) that is every file, so a sequential scan is the right
plan and is not refused. What is asserted: the counts are the tenant's and only the tenant's,
the plan neither spills nor JIT-compiles (``app_plan`` refuses both), and the sort over the
groups stays in memory. The search ACL's SQL (``org_readable_collection_ids``, which
``search/access_filter`` asks per request) is in ``test_permission_query_plans.py``;
``plane_queries``, ``access_filter`` and ``tenant_scope`` build OpenSearch clauses, not SQL.
"""

from __future__ import annotations

from typing import Any

import pytest
from app_plan import explain_last
from app_plan import nodes
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.services.search import space_queries

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED


_PERSONAL_FILES = text("SELECT count(*) FROM media_file WHERE organization_id IS NULL")
_ORG_FILES = text("SELECT count(*) FROM media_file WHERE organization_id = :o")


def _tenant_files(db, organization_id: int | None) -> int:
    if organization_id is None:
        return int(db.execute(_PERSONAL_FILES).scalar_one())
    return int(db.execute(_ORG_FILES, {"o": organization_id}).scalar_one())


@pytest.mark.parametrize("tenant", ["org_a", "personal"])
def test_the_language_mix_counts_one_tenant_without_spilling(seed_session, seed_handle, tenant):
    db = seed_session
    organization_id = None if tenant == "personal" else seed_handle[tenant]

    mix = space_queries.language_mix(db, organization_id)
    assert sum(files for _language, files in mix) == _tenant_files(db, organization_id)
    assert {language for language, _files in mix} == {"en", "es", "de", "fr", "ja"}
    assert [files for _l, files in mix] == sorted((files for _l, files in mix), reverse=True)
    plan: dict[str, Any] = explain_last(
        db, lambda: space_queries.language_mix(db, organization_id), analyze=True
    )
    assert {n["Relation Name"] for n in nodes(plan) if "Relation Name" in n} == {"media_file"}
